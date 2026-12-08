"""Plane Cycles (sprint): read-only data layer.

What the Plane API docs say (https://developers.plane.so/api-reference/cycle/overview) and what we do about it:
  * List cycles   GET  .../projects/{pid}/cycles/            (start_date, end_date, status, timezone)
  * Cycle detail  GET  .../projects/{pid}/cycles/{id}/       (total_issues, completed_issues, ... counts)
  * Cycle items   the official "add" page says .../cycles/{id}/cycle-issues/, a third-party mirror says
                  .../cycles/{id}/work-items/. The docs disagree, so we try both and remember the one that works.
  * A work item has no `cycle` field, so ticket -> cycle comes from listing each cycle's items.
  * The list of status values is not documented, so a cycle's status is computed from its dates.
MR Pilot never writes to Plane here.
"""
import logging
import re
import time
from datetime import datetime, timezone

from .tracker import TrackerError, _get, _ts

try:
    from zoneinfo import ZoneInfo
except ImportError:          # pragma: no cover
    ZoneInfo = None

log = logging.getLogger("mr_pilot.cycles")

COUNT_KEYS = {"total": "total_issues", "done": "completed_issues", "cancelled": "cancelled_issues",
              "started": "started_issues", "unstarted": "unstarted_issues", "backlog": "backlog_issues"}


def counts_from(row):
    """The per-state ticket counts Plane puts on a cycle, or None when the row does not carry them."""
    if not isinstance(row, dict) or row.get("total_issues") is None:
        return None
    out = {}
    for k, src in COUNT_KEYS.items():
        try:
            out[k] = int(row.get(src) or 0)
        except (TypeError, ValueError):
            out[k] = 0
    return out


def _tz(name):
    if name and ZoneInfo:
        try:
            return ZoneInfo(str(name))
        except Exception:
            return None
    return None


def day_of(value, tzname=""):
    """'2026-12-07' or '2026-12-06T17:00:00Z' -> calendar day in the cycle's own timezone."""
    s = str(value or "").strip()
    if not s:
        return ""
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return s
    ts = _ts(s)
    if ts is None:
        return s[:10] if re.match(r"\d{4}-\d{2}-\d{2}", s) else ""
    return datetime.fromtimestamp(ts, _tz(tzname) or timezone.utc).strftime("%Y-%m-%d")


def cycle_status(start, end, today):
    """draft | upcoming | current | completed, from ISO day strings (both ends are inclusive)."""
    if not start or not end:
        return "draft"
    if today < start:
        return "upcoming"
    if today > end:
        return "completed"
    return "current"


def is_forbidden(ex):
    """Plane menjawab 403: akun/API key ini bukan anggota project itu (project lain di workspace yang sama)."""
    return "HTTP 403" in str(ex)


def _is_404(ex):
    return "404" in str(ex) or "tidak ditemukan" in str(ex)


class PlaneCycles:
    ITEM_PATHS = ("cycle-issues", "work-items")

    def __init__(self, plane, history=5, view="", today=None):
        self.p, self.history, self.view, self._today = plane, int(history or 5), view or "", today
        self.path = None            # item path that worked
        self.info = {}              # cycle id -> what the last item listing looked like (for doctor)
        self._projects, self._index_cache = {}, {}

    # ------------------------------------------------------------ cycles
    def today_for(self, tzname=""):
        if self._today:
            return self._today
        tz = _tz(tzname)
        return (datetime.now(tz) if tz else datetime.now()).strftime("%Y-%m-%d")

    def _base(self, pid):
        return f"{self.p._base()}/projects/{pid}"

    def _cycle(self, row, project):
        tzn = row.get("timezone") or ""
        start, end = day_of(row.get("start_date"), tzn), day_of(row.get("end_date"), tzn)
        self._projects[str(project.get("id"))] = project
        return {"id": str(row.get("id") or ""), "project_id": str(project.get("id")),
                "project": project.get("name") or project.get("identifier") or "",
                "identifier": project.get("identifier") or "", "name": row.get("name") or "",
                "start": start, "end": end, "timezone": tzn, "api_status": str(row.get("status") or "").lower(),
                "status": cycle_status(start, end, self.today_for(tzn)), "counts": counts_from(row)}

    def list(self, project, view=None):
        params = {"per_page": 100}
        v = self.view if view is None else view
        if v:
            params["cycle_view"] = v
        rows = self.p._paged(f"{self._base(project['id'])}/cycles/", params)
        out = [self._cycle(r, project) for r in rows if isinstance(r, dict) and r.get("id")]
        return sorted(out, key=lambda c: (c["start"] or "9999-99-99", c["name"]))

    def detail(self, c):
        data = _get(self.p.s, f"{self._base(c['project_id'])}/cycles/{c['id']}/", self.p._h(), None,
                    self.p.verify, "Plane")
        return counts_from(data)

    # ------------------------------------------------------------ tickets of a cycle
    def _rows(self, c):
        """Raw rows of a cycle's tickets. Paths are tried in order (remembered one first); a path that answers 404
        is skipped, a parameter set that answers 400 (e.g. `expand` not supported here) is retried without it."""
        paths = ([self.path] if self.path else []) + [n for n in self.ITEM_PATHS if n != self.path]
        base, last = self._base(c["project_id"]), None
        for name in paths:
            for params in ({"expand": "assignees,state", "per_page": 100}, {"per_page": 100}):
                try:
                    rows = self.p._paged(f"{base}/cycles/{c['id']}/{name}/", params)
                except TrackerError as ex:
                    last = ex
                    if _is_404(ex):
                        break
                    if "HTTP 400" in str(ex) and "expand" in params:
                        continue
                    raise
                self.path = name
                return rows
        raise last or TrackerError("Plane: daftar tiket cycle tidak bisa dibaca")

    def _index(self, pid):
        """id -> raw work item for a project; only used when the cycle list returns bare ids."""
        if pid not in self._index_cache:
            rows = self.p._paged(f"{self._base(pid)}/work-items/", {"per_page": 100}, max_pages=10)
            self._index_cache[pid] = {str(w.get("id")): w for w in rows if w.get("id")}
        return self._index_cache[pid]

    def items(self, c):
        """(normalised tickets, info). Accepts plain work items, wrappers holding the work item, or bare ids."""
        project = self._projects.get(c["project_id"]) or {"id": c["project_id"], "name": c["project"],
                                                          "identifier": c["identifier"]}
        rows = self._rows(c)
        out, shapes, unresolved, est = [], set(), 0, []
        for r in rows:
            if not isinstance(r, dict):
                continue
            w = next((r[k] for k in ("issue_detail", "issue", "work_item") if isinstance(r.get(k), dict)), None)
            if w is not None:
                shapes.add("pembungkus")
            elif "sequence_id" in r or "name" in r:
                w = r
                shapes.add("work item")
            elif isinstance(r.get("issue"), str):
                w = self._index(c["project_id"]).get(r["issue"])
                shapes.add("id saja")
                if w is None:
                    unresolved += 1
                    continue
            else:
                unresolved += 1
                continue
            it = self.p.item_from_row(w, project)
            if it:
                out.append(it)
            if w.get("estimate_point") is not None and len(est) < 5:
                est.append(w.get("estimate_point"))
        info = {"path": self.path, "shapes": sorted(shapes), "rows": len(rows), "unresolved": unresolved,
                "estimate_samples": est}
        self.info[c["id"]] = info
        return out, info

    # ------------------------------------------------------------ overview + snapshot
    def overview(self, store=None):
        """{projects: [{project, cycles, current, upcoming, recent}], errors: [str]}.

        Current cycles get counts + tickets; recent finished cycles get counts once (kept as 'final' in the store)."""
        res = {"projects": [], "errors": [], "skipped": []}
        for p in self.p.projects():
            pname = p.get("name") or p.get("identifier") or ""
            try:
                cycles = self.list(p)
            except TrackerError as ex:
                if is_forbidden(ex):         # bukan anggota project ini: dilewati, bukan error
                    res["skipped"].append(pname)
                else:
                    res["errors"].append(f"{pname}: {ex}")
                continue
            cur = [c for c in cycles if c["status"] == "current"]
            up = [c for c in cycles if c["status"] == "upcoming"][:2]
            recent = [c for c in cycles if c["status"] == "completed"][-self.history:]
            for c in cur:
                try:
                    if c["counts"] is None:
                        c["counts"] = self.detail(c)
                    c["items"], _ = self.items(c)
                except TrackerError as ex:
                    res["errors"].append(f"{pname} / {c['name']}: {ex}")
                    c.setdefault("items", [])
            for c in recent:
                if c["counts"] is None and not (store and store.cycle_final_exists(c["id"])):
                    try:
                        c["counts"] = self.detail(c)
                    except TrackerError as ex:
                        res["errors"].append(f"{pname} / {c['name']}: {ex}")
            res["projects"].append({"project": p, "cycles": cycles, "current": cur, "upcoming": up, "recent": recent})
        return res

    def snapshot(self, store):
        """Daily job: today's picture of every running cycle (+ one final picture of recently finished ones)."""
        ov = self.overview(store)
        day, n = time.strftime("%Y-%m-%d"), 0
        for e in ov["projects"]:
            for c in e["current"]:
                if c.get("counts") is None and not c.get("items"):
                    continue
                members = [{"key": i["key"], "group": i["group"], "estimate": i.get("estimate")}
                           for i in c.get("items") or []]
                store.save_cycle_snapshot(day, c, members)
                n += 1
            for c in e["recent"]:
                if c.get("counts") and not store.cycle_final_exists(c["id"]):
                    store.save_cycle_snapshot(day, {**c, "final": True})
                    n += 1
        for msg in ov["errors"]:
            log.warning("Plane cycles: %s", msg)
        return n

    # ------------------------------------------------------------ doctor
    def probe(self):
        """[(level, name, info)] with level ok | warn | bad: a real-data check of everything the docs left open."""
        res = []
        try:
            projects = self.p.projects()
        except TrackerError as ex:
            return [("bad", "Plane project", str(ex))]
        if not projects:
            return [("bad", "Plane project", "tidak ada project (cek plane.projects)")]
        for pr in projects[:3]:
            label = f"Plane {pr.get('identifier') or pr.get('name')}"
            try:
                cycles = self.list(pr)
            except TrackerError as ex:
                if is_forbidden(ex):
                    res.append(("warn", label, "akunmu bukan anggota project ini (HTTP 403); dilewati. "
                                               "Batasi dengan tracker.plane.projects bila tidak perlu."))
                else:
                    res.append(("bad", label, f"cycles tidak terbaca: {ex} (apakah fitur Cycles aktif di project ini?)"))
                continue
            by, api = {}, {}
            for c in cycles:
                by[c["status"]] = by.get(c["status"], 0) + 1
                api[c["api_status"] or "-"] = api.get(c["api_status"] or "-", 0) + 1
            res.append(("ok" if cycles else "warn", label,
                        f"{len(cycles)} cycle; dari tanggal: {_fmt(by)}; status dari Plane: {_fmt(api)}"))
            if cycles and not self.view:
                try:
                    allv = self.list(pr, view="all")
                    if len(allv) != len(cycles):
                        res.append(("warn", label, f"cycle_view=all memberi {len(allv)} cycle, tanpa filter {len(cycles)}: "
                                                   "isi tracker.plane.cycles.view: all di config"))
                except TrackerError:
                    pass
            cur = [c for c in cycles if c["status"] == "current"]
            if not cur:
                res.append(("warn", label, "tidak ada cycle yang berjalan hari ini"))
                continue
            for c in cur:
                nm = f"{label} / {c['name']}"
                res.append(("ok", nm, f"{c['start']} s/d {c['end']}"))
                try:
                    counts = c["counts"] or self.detail(c)
                    res.append(("ok" if counts else "warn", nm, f"hitungan dari Plane: {_fmt(counts)}" if counts
                                else "detail cycle tidak membawa total_issues"))
                    items, info = self.items(c)
                    res.append(("ok", nm, f"{len(items)} tiket lewat path '{info['path']}', bentuk: "
                                          f"{', '.join(info['shapes']) or '-'}"))
                    if counts and counts["total"] != len(items):
                        res.append(("warn", nm, f"detail bilang {counts['total']} tiket, daftar memberi {len(items)}"))
                    if info["unresolved"]:
                        res.append(("warn", nm, f"{info['unresolved']} baris tidak bisa dibaca sebagai tiket"))
                    res.append(("ok", nm, "estimate_point mentah: " + (", ".join(repr(v) for v in info["estimate_samples"])
                                                                         or "kosong di semua tiket")))
                except TrackerError as ex:
                    res.append(("bad", nm, f"tiket cycle tidak terbaca: {ex}"))
        try:
            r = self.p.s.get(f"{self._base(projects[0]['id'])}/cycles/", headers=self.p._h(), params={"per_page": 1},
                             timeout=(10, 40), verify=self.p.verify)
            rem = r.headers.get("X-RateLimit-Remaining")
            if rem is not None:
                res.append(("ok", "Plane rate limit", f"sisa {rem} request di jendela ini (batas dokumentasi: 60 per menit)"))
        except Exception:
            pass
        return res


def _fmt(d):
    return ", ".join(f"{k} {v}" for k, v in d.items()) if d else "-"
