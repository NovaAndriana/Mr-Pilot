"""Task tracker (Jira or Plane): read the team's work items so the daily review can start from them.

One setting picks the active tracker (`tracker.provider`, switchable from the Daily page). Both providers
return the same normalised item:
  {key, title, state, group, people:[{id, username, name, email}], url, updated, due, project}
`group` is one of todo | doing | review | qa | done | cancelled.
Read-only: MR Pilot never changes anything in Jira or Plane.
"""
import json
import logging
import re
import threading
import time
from datetime import datetime

import requests

from .util import short_error

log = logging.getLogger("mr_pilot.tracker")

PROVIDERS = {"jira": "Jira", "plane": "Plane", "none": "Tidak dipakai"}
GROUPS = ("todo", "doing", "review", "qa", "done", "cancelled")


class TrackerError(Exception):
    pass


def state_group(name, category=""):
    """Normalise a workflow state into one of GROUPS (the state name wins for review/QA)."""
    n = (name or "").lower()
    c = (category or "").lower()
    if c in ("cancelled", "canceled") or re.search(r"\b(cancel|cancelled|canceled|won'?t|rejected|dibatalkan)\b", n):
        return "cancelled"
    if c in ("done", "completed") or re.search(r"\b(done|closed|resolved|released|selesai|deployed)\b", n):
        return "done"
    if re.search(r"\b(qa|test(ing)?|sit|uat)\b", n):
        return "qa"
    if re.search(r"review", n):
        return "review"
    if c in ("indeterminate", "started", "in_progress") or re.search(r"progress|doing|develop|sedang", n):
        return "doing"
    return "todo"


EXTRA_FIELDS = {"priority": "", "created": None, "done_at": None, "labels": [], "estimate": None, "parent": ""}


def with_extras(item, **extra):
    """Every normalised item carries the optional fields, so the dashboard never needs .get() guards."""
    out = dict(item)
    for k, default in EXTRA_FIELDS.items():
        out[k] = extra.get(k, out.get(k, default))
        if isinstance(default, list):
            out[k] = list(out[k] or [])
    return out


def _ts(s):
    """ISO time -> epoch. Jira sends '+0000' (no colon) which Python 3.10 cannot parse."""
    try:
        t = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", str(s).replace("Z", "+00:00"))
        return datetime.fromisoformat(t).timestamp()
    except Exception:
        return None


def _name_key(s):
    s = re.sub(r"[^a-z0-9 ]+", " ", (s or "").lower())
    parts = [p for p in s.split() if p not in ("mas", "mbak", "pak", "bu", "bapak", "ibu", "kak")]
    return " ".join(parts)


def person_keys(p):
    """Every way a tracker person can be recognised (lower-case)."""
    keys = set()
    for k in ("id", "username", "email"):
        v = str(p.get(k) or "").strip().lower()
        if v:
            keys.add(v)
    em = str(p.get("email") or "").strip().lower()
    if "@" in em:
        keys.add(em.split("@")[0])
    nm = _name_key(p.get("name"))
    if nm:
        keys.add(nm)
    return keys


def member_keys(m):
    keys = {str(m.get("username") or "").strip().lower()}
    for v in re.split(r"[,;]", str(m.get("tracker") or "")):
        v = v.strip().lower()
        if v:
            keys.add(v)
            if "@" in v:
                keys.add(v.split("@")[0])
            keys.add(_name_key(v))
    keys.add(_name_key(m.get("name")))
    keys.discard("")
    return keys


def match_members(item, members):
    """Team members an item is assigned to."""
    out = []
    for m in members:
        mk = member_keys(m)
        if any(mk & person_keys(p) for p in item.get("people") or []):
            out.append(m)
    return out


def _retry_wait(headers):
    """Seconds to wait after HTTP 429: Retry-After, else X-RateLimit-Reset (UTC epoch seconds, as Plane sends), max 20."""
    try:
        if headers.get("Retry-After") not in (None, ""):
            return max(0.0, min(float(headers["Retry-After"]), 20.0))
        if headers.get("X-RateLimit-Reset") not in (None, ""):
            return max(1.0, min(float(headers["X-RateLimit-Reset"]) - time.time(), 20.0))
    except (TypeError, ValueError):
        pass
    return 3.0


def _get(session, url, headers, params=None, verify=True, what="tracker"):
    for attempt in (1, 2):
        try:
            r = session.get(url, headers=headers, params=params, timeout=(10, 40), verify=verify)
        except requests.exceptions.SSLError:
            raise TrackerError(f"Sertifikat {what} tidak dipercaya (taruh file .pem di data/certs atau matikan verify_ssl)") from None
        except requests.exceptions.RequestException as ex:
            raise TrackerError(f"Tidak bisa terhubung ke {what}: {short_error(ex)}") from None
        if r.status_code == 429 and attempt == 1:
            time.sleep(_retry_wait(r.headers))
            continue
        break
    if r.status_code in (401, 403):
        raise TrackerError(f"{what} menolak kunci/token (HTTP {r.status_code}). Cek API key dan izin aksesnya.")
    if r.status_code == 404:
        raise TrackerError(f"{what}: alamat tidak ditemukan (HTTP 404). Cek url / workspace / project.")
    if r.status_code == 429:
        raise TrackerError(f"{what}: terlalu banyak request (rate limit). Coba lagi sebentar lagi.")
    if r.status_code >= 400:
        raise TrackerError(f"{what} membalas HTTP {r.status_code}")
    try:
        return r.json()
    except ValueError:
        raise TrackerError(f"{what} membalas bukan JSON; cek apakah alamatnya API, bukan halaman web.") from None


# ------------------------------------------------------------------ Jira
class Jira:
    label = "Jira"

    def __init__(self, cfg, session):
        self.c, self.s = cfg or {}, session
        self.url = str(self.c.get("url") or "").rstrip("/")
        self.verify = self.c.get("verify_ssl", True) is not False

    def configured(self):
        return bool(self.url and self.c.get("token"))

    def missing(self):
        return [k for k, v in (("jira.url", self.url), ("jira.token", self.c.get("token"))) if not v]

    def _flavor(self):
        f = str(self.c.get("flavor") or "auto").lower()
        if f == "auto":
            return "cloud" if "atlassian.net" in self.url else "server"
        return f

    def _headers(self):
        auth = str(self.c.get("auth") or "auto").lower()
        if auth == "auto":
            auth = "basic" if self.c.get("email") else "bearer"
        if auth == "basic":
            import base64
            raw = f"{self.c.get('email') or ''}:{self.c.get('token') or ''}".encode()
            return {"Authorization": "Basic " + base64.b64encode(raw).decode(), "Accept": "application/json"}
        return {"Authorization": f"Bearer {self.c.get('token')}", "Accept": "application/json"}

    def jql(self, lookback_days):
        if self.c.get("jql"):
            return str(self.c["jql"])
        projects = [str(p).strip() for p in (self.c.get("projects") or []) if str(p).strip()]
        where = [f"project in ({','.join(projects)})"] if projects else []
        where.append(f"(statusCategory != Done OR resolutiondate >= -{int(lookback_days)}d)")
        return " AND ".join(where) + " ORDER BY updated DESC"

    def fetch(self, lookback_days=7, max_items=2000):
        flavor, headers = self._flavor(), self._headers()
        fields = "summary,status,assignee,updated,duedate,project,priority,labels,created,resolutiondate,timeoriginalestimate,parent"
        out, start, token = [], 0, None
        while len(out) < max_items:
            if flavor == "cloud":
                params = {"jql": self.jql(lookback_days), "fields": fields, "maxResults": 100}
                if token:
                    params["nextPageToken"] = token
                data = _get(self.s, f"{self.url}/rest/api/3/search/jql", headers, params, self.verify, "Jira")
            else:
                params = {"jql": self.jql(lookback_days), "fields": fields, "maxResults": 100, "startAt": start}
                data = _get(self.s, f"{self.url}/rest/api/2/search", headers, params, self.verify, "Jira")
            issues = data.get("issues") or []
            for i in issues:
                out.append(self._item(i))
            if flavor == "cloud":
                token = data.get("nextPageToken")
                if not issues or data.get("isLast", True) or not token:
                    break
            else:
                start += len(issues)
                if not issues or start >= int(data.get("total") or 0):
                    break
        return out

    def _item(self, i):
        f = i.get("fields") or {}
        st = f.get("status") or {}
        cat = (st.get("statusCategory") or {}).get("key") or ""
        a = f.get("assignee") or {}
        people = []
        if a:
            people.append({"id": a.get("accountId") or a.get("key") or "", "username": a.get("name") or "",
                           "name": a.get("displayName") or "", "email": a.get("emailAddress") or ""})
        est = f.get("timeoriginalestimate")
        return with_extras(
            {"key": i.get("key"), "title": f.get("summary") or "", "state": st.get("name") or "",
             "group": state_group(st.get("name"), {"new": "", "indeterminate": "started", "done": "done"}.get(cat, "")),
             "people": people, "url": f"{self.url}/browse/{i.get('key')}", "updated": _ts(f.get("updated")),
             "due": f.get("duedate") or "", "project": (f.get("project") or {}).get("name") or ""},
            priority=(f.get("priority") or {}).get("name") or "", created=_ts(f.get("created")),
            done_at=_ts(f.get("resolutiondate")), labels=[str(x) for x in (f.get("labels") or [])],
            estimate=round(est / 3600, 1) if isinstance(est, (int, float)) else None,
            parent=(f.get("parent") or {}).get("key") or "")

    def ping(self):
        data = _get(self.s, f"{self.url}/rest/api/{'3' if self._flavor() == 'cloud' else '2'}/myself",
                    self._headers(), None, self.verify, "Jira")
        return data.get("displayName") or data.get("name") or "ok"


# ------------------------------------------------------------------ Plane
class Plane:
    label = "Plane"

    def __init__(self, cfg, session, store=None):
        self.c, self.s, self.store = cfg or {}, session, store
        self.url = str(self.c.get("url") or "").rstrip("/")
        self.web = str(self.c.get("web_url") or "").rstrip("/") or self.url
        self.ws = str(self.c.get("workspace") or "").strip().strip("/")
        self.verify = self.c.get("verify_ssl", True) is not False
        self._members = None
        self._states = {}

    def configured(self):
        return bool(self.url and self.ws and self.c.get("api_key"))

    def missing(self):
        return [k for k, v in (("plane.url", self.url), ("plane.workspace", self.ws),
                               ("plane.api_key", self.c.get("api_key"))) if not v]

    def _h(self):
        return {"X-API-Key": str(self.c.get("api_key")), "Accept": "application/json"}

    def _base(self):
        return f"{self.url}/api/v1/workspaces/{self.ws}"

    @staticmethod
    def _results(data):
        return data if isinstance(data, list) else (data.get("results") or [])

    def _pages(self, url, params=None, max_pages=40):
        """Satu halaman hasil per iterasi, supaya pembaca bisa berhenti lebih awal."""
        params, cursor = dict(params or {}), None
        for _ in range(max_pages):
            if cursor:
                params["cursor"] = cursor
            data = _get(self.s, url, self._h(), params, self.verify, "Plane")
            yield self._results(data)
            if isinstance(data, list) or not data.get("next_page_results") or not data.get("next_cursor"):
                return
            cursor = data["next_cursor"]

    def _paged(self, url, params=None, max_pages=40):
        out = []
        for page in self._pages(url, params, max_pages):
            out += page
        return out

    def projects(self):
        wanted = {str(p).strip().lower() for p in (self.c.get("projects") or []) if str(p).strip()}
        allp = self._paged(f"{self._base()}/projects/", {"per_page": 100})
        if not wanted:
            return allp
        return [p for p in allp if wanted & {str(p.get("id") or "").lower(), str(p.get("identifier") or "").lower(),
                                             str(p.get("name") or "").lower()}]

    def members(self):
        if self._members is None:
            self._members = {}
            try:
                for m in self._paged(f"{self._base()}/members/", {"per_page": 100}):
                    m = m.get("member") or m
                    if m.get("id"):
                        self._members[str(m["id"])] = m
            except TrackerError as ex:
                log.info("Plane: daftar member tidak terbaca (%s); memakai data assignee dari work item", ex)
        return self._members

    def _person(self, a):
        if isinstance(a, str):
            a = self.members().get(a) or {"id": a}
        name = a.get("display_name") or " ".join(x for x in (a.get("first_name"), a.get("last_name")) if x)
        return {"id": str(a.get("id") or ""), "username": a.get("display_name") or "", "name": name,
                "email": a.get("email") or ""}

    def states(self, pid):
        """{state id: state} of a project, loaded once per Plane object."""
        if pid not in self._states:
            self._states[pid] = {str(s.get("id")): s for s in self._paged(
                f"{self._base()}/projects/{pid}/states/", {"per_page": 100})}
        return self._states[pid]

    def item_from_row(self, w, p, cutoff=None):
        """Plane work item -> normalised item (None for old finished ones when `cutoff` is given)."""
        pid, ident = p.get("id"), p.get("identifier") or ""
        st = w.get("state")
        if isinstance(st, str):
            st = self.states(pid).get(st) or {}
        st = st or {}
        group = state_group(st.get("name"), st.get("group"))
        upd = _ts(w.get("updated_at")) or _ts(w.get("created_at"))
        if cutoff and group in ("done", "cancelled") and upd and upd < cutoff:
            return None
        key = f"{ident}-{w.get('sequence_id')}"
        est = w.get("estimate_point")
        it = with_extras(
            {"key": key, "title": w.get("name") or "", "state": st.get("name") or "", "group": group,
             "people": [self._person(a) for a in (w.get("assignees") or w.get("assignee_ids") or [])],
             "url": f"{self.web}/{self.ws}/browse/{key}/", "updated": upd,
             "due": w.get("target_date") or "", "project": p.get("name") or ident},
            priority="" if w.get("priority") in (None, "none") else str(w.get("priority")),
            created=_ts(w.get("created_at")), done_at=_ts(w.get("completed_at")),
            estimate=float(est) if isinstance(est, (int, float)) and not isinstance(est, bool) else None)
        it["uid"] = str(w.get("id") or "")
        return it

    FULL_EVERY = 86400        # bacaan penuh ulang tiap 24 jam (menangkap tiket yang dihapus)
    OVERLAP = 300             # bacaan bertahap mundur 5 menit dari sinkronisasi terakhir (tanpa celah)
    MAX_PAGES = 80            # 8000 tiket per project

    def _work_pages(self, pid, params):
        """Halaman work item satu project; jatuh ke path lama /issues/ pada Plane versi lama."""
        for name in ("work-items", "issues"):
            gen = self._pages(f"{self._base()}/projects/{pid}/{name}/", params, self.MAX_PAGES)
            try:
                first = next(gen, None)
            except TrackerError as ex:
                if name == "work-items" and ("404" in str(ex) or "tidak ditemukan" in str(ex)):
                    continue
                raise
            if first is not None:
                yield first
                yield from gen
            return

    def _project_items(self, p):
        """Semua tiket satu project dari salinan lokal. Pertama kali (dan tiap 24 jam) dibaca penuh; selebihnya hanya
        tiket yang berubah sejak sinkronisasi terakhir (urutan -updated_at, berhenti saat melewati batas)."""
        pid, now = str(p.get("id")), time.time()
        st = self.store.mirror_state(pid)
        params = {"expand": "assignees,state", "per_page": 100, "order_by": "-updated_at"}
        full = (not st.get("sync") or now - st.get("full", 0) > self.FULL_EVERY or not self.store.mirror_load(pid))
        got, rows, edge, ordered, prev = [], 0, (st.get("sync") or 0) - self.OVERLAP, True, None
        for page in self._work_pages(pid, params):
            rows += len(page)
            stop = False
            for w in page:
                it = self.item_from_row(w, p)
                got.append(it)
                u = it.get("updated")
                if u and prev and u > prev + 1:
                    ordered = False             # urutan tidak dihormati Plane ini: jangan berhenti lebih awal
                prev = u or prev
                if u and u < edge:
                    stop = True
            if stop and not full and ordered:
                break
        if not ordered and not full:
            full = True                         # simpan sebagai bacaan penuh, apa adanya
            self.store.mirror_save(pid, got, replace=True)
        else:
            self.store.mirror_save(pid, got, replace=full)
        self.store.mirror_set_state(pid, {"full": now if full else st.get("full", now), "sync": now})
        log.info("Plane %s: %s, %d baris dibaca, %d tiket tersalin", p.get("identifier") or p.get("name"),
                 "penuh" if full else "bertahap", rows, len(got))
        return self.store.mirror_load(pid)

    def fetch(self, lookback_days=7, max_items=3000):
        if self.store is not None:
            return self._fetch_mirrored(lookback_days, max_items)
        out, cutoff = [], time.time() - lookback_days * 86400
        for p in self.projects():
            pid = p.get("id")
            t0, before = time.time(), len(out)
            params = {"expand": "assignees,state", "per_page": 100, "order_by": "-updated_at"}
            try:
                rows = self._paged(f"{self._base()}/projects/{pid}/work-items/", params)
            except TrackerError as ex:
                if "404" not in str(ex) and "tidak ditemukan" not in str(ex):
                    raise
                rows = self._paged(f"{self._base()}/projects/{pid}/issues/", params)  # older Plane versions
            for w in rows:
                it = self.item_from_row(w, p, cutoff)
                if it is not None:
                    out.append(it)
                if len(out) >= max_items:
                    return out
            log.info("Plane %s: %d tiket dari %d baris dibaca dalam %.1f detik", p.get("identifier") or p.get("name"),
                     len(out) - before, len(rows), time.time() - t0)
        return out

    def _fetch_mirrored(self, lookback_days, max_items):
        out, cutoff = [], time.time() - lookback_days * 86400
        for p in self.projects():
            t0 = time.time()
            try:
                items = self._project_items(p)
            except TrackerError as ex:
                if "HTTP 403" in str(ex):        # bukan anggota project ini: lewati, jangan gagalkan yang lain
                    log.info("Plane %s dilewati: tidak ada akses (HTTP 403)", p.get("identifier") or p.get("name"))
                    continue
                raise
            for it in items:
                if cutoff and it["group"] in ("done", "cancelled") and it.get("updated") and it["updated"] < cutoff:
                    continue
                out.append(it)
                if len(out) >= max_items:
                    return out
            log.debug("Plane %s selesai dalam %.1f detik", p.get("identifier"), time.time() - t0)
        return out

    def ping(self):
        n = len(self._paged(f"{self._base()}/projects/", {"per_page": 100}, max_pages=1))
        return f"{n} project"


# ------------------------------------------------------------------ facade
class Tracker:
    def __init__(self, cfg, store, session=None):
        self.cfg = cfg.get("tracker") or {}
        self.store = store
        self.session = session or requests.Session()
        self._cache = {}
        self._fetch_lock = threading.Lock()   # satu pembacaan pada satu waktu; yang lain menunggu dan memakai hasilnya

    def provider(self):
        v = (self.store.kv_get("tracker_provider") or self.cfg.get("provider") or "jira").lower()
        return v if v in PROVIDERS else "jira"

    def set_provider(self, v):
        v = str(v or "").lower()
        if v not in PROVIDERS:
            raise ValueError("tracker harus jira | plane | none")
        self.store.kv_set("tracker_provider", v)
        self._cache.clear()

    def _impl(self, name=None):
        name = name or self.provider()
        if name == "jira":
            return Jira(self.cfg.get("jira"), self.session)
        if name == "plane":
            return Plane(self.cfg.get("plane"), self.session, self.store)
        return None

    def label(self):
        return PROVIDERS[self.provider()]

    def status(self):
        out = []
        for k in ("jira", "plane"):
            impl = self._impl(k)
            out.append({"id": k, "label": PROVIDERS[k], "configured": impl.configured(), "missing": impl.missing()})
        out.append({"id": "none", "label": PROVIDERS["none"], "configured": True, "missing": []})
        cur = self.provider()
        return {"provider": cur, "label": PROVIDERS[cur], "providers": out,
                "enabled": cur != "none" and next(p["configured"] for p in out if p["id"] == cur)}

    def test(self):
        cur = self.provider()
        impl = self._impl(cur)
        if impl is None:
            return {"ok": False, "provider": cur, "message": "Tracker dimatikan (provider: none)."}
        if not impl.configured():
            return {"ok": False, "provider": cur,
                    "message": f"{impl.label} belum lengkap: isi {', '.join(impl.missing())} di config / .env."}
        try:
            who = impl.ping()
        except TrackerError as ex:
            return {"ok": False, "provider": cur, "message": str(ex)}
        except Exception as ex:
            return {"ok": False, "provider": cur, "message": f"Gagal: {short_error(ex)}"}
        return {"ok": True, "provider": cur, "message": f"Tersambung ke {impl.label} ({who})."}

    def items(self, force=False, lookback=None):
        """`lookback` = how many days of finished tickets to include (default tracker.lookback_days)."""
        cur = self.provider()
        impl = self._impl(cur)
        if impl is None or not impl.configured():
            return []
        ttl = float(self.cfg.get("cache_minutes") or 5) * 60
        days = max(int(lookback or 0), int(self.cfg.get("lookback_days") or 7))
        hit = self._cache.get((cur, days))
        if hit and not force and time.time() - hit[0] < ttl:
            return [dict(i) for i in hit[1]]
        started = time.time()
        with self._fetch_lock:
            hit = self._cache.get((cur, days))
            if hit and hit[0] >= started:                # pembacaan lain selesai saat kita menunggu: pakai itu
                return [dict(i) for i in hit[1]]
            items = impl.fetch(days)
            self._cache[(cur, days)] = (time.time(), items)
        self.record(cur, items)
        return [dict(i) for i in items]

    def record(self, provider, items):
        """Keep one row per ticket per day, so the team board can tell how long a ticket sat in a status."""
        try:
            self.store.save_tracker_snapshot(time.strftime("%Y-%m-%d"), provider, items)
        except Exception:
            log.exception("snapshot tracker gagal")

    def snapshot_today(self):
        """Daily job (main loop): make sure today has a snapshot even if nobody opened the dashboard."""
        cur = self.provider()
        if cur == "none" or self.store.tracker_snapshot_exists(time.strftime("%Y-%m-%d"), cur):
            return 0
        return len(self.items(force=True))

    def cycles(self, today=None):
        """Plane Cycles (sprint) reader, or None when Plane is not configured or the feature is switched off."""
        impl = self._impl("plane")
        pc = (self.cfg.get("plane") or {}).get("cycles") or {}
        if impl is None or not impl.configured() or pc.get("enabled") is False:
            return None
        from .cycles import PlaneCycles
        return PlaneCycles(impl, history=pc.get("history") or 5, view=pc.get("view") or "", today=today)

    def write_enabled(self):
        """Tulis ke Plane hanya bila Plane lengkap, Cycles menyala, dan tracker.plane.write: true."""
        impl = self._impl("plane")
        pc = (self.cfg.get("plane") or {})
        return bool(impl is not None and impl.configured() and pc.get("write") is True
                    and (pc.get("cycles") or {}).get("enabled") is not False)

    def forget(self):
        """Buang cache daftar tiket (dipakai setelah MR Pilot menulis ke Plane)."""
        self._cache.clear()

    def extras(self, today=None):
        """Modules dan Intake Plane (hanya membaca); None bila bukan Plane atau Cycles dimatikan."""
        impl = self._impl("plane")
        pc = (self.cfg.get("plane") or {}).get("cycles") or {}
        if impl is None or not impl.configured() or pc.get("enabled") is False:
            return None
        from .extras import PlaneExtras
        return PlaneExtras(impl, today=today)

    def snapshot_cycles(self):
        """Daily job: today's picture of the running sprint(s). 0 when the tracker is not Plane."""
        cy = self.cycles() if self.provider() == "plane" else None
        return cy.snapshot(self.store) if cy else 0

    def team_items(self, members, force=False, lookback=None):
        """[(item, [members])] for items assigned to someone on the team."""
        out = []
        for it in self.items(force, lookback):
            who = match_members(it, members)
            if who:
                out.append((it, who))
        return out

    def snapshot(self, item):
        """Small record kept per ticket so the Daily page can compare it with what the PIC reported."""
        return json.dumps({"provider": self.provider(), "state": item.get("state"), "group": item.get("group"),
                           "people": [p.get("name") or p.get("username") for p in item.get("people") or []],
                           "url": item.get("url"), "updated": item.get("updated"), "at": time.time()},
                          ensure_ascii=False)
