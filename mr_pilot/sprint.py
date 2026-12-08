"""Halaman Sprint: sprint (Plane Cycles) yang berjalan, berikutnya, dan yang baru selesai. Hanya membaca.

Logika murni di atas `PlaneCycles.overview` dan tabel snapshot, supaya mudah diuji dengan data tiruan.
Hasilnya di-cache beberapa menit supaya satu halaman yang dibuka banyak orang tidak menghabiskan jatah 60 request per menit Plane.
"""
import html
import logging
import threading
import time
from datetime import date, timedelta

from .cycles import is_forbidden
from .tracker import TrackerError

log = logging.getLogger("mr_pilot.sprint")

GROUPS = ("todo", "doing", "review", "qa", "done")
TTL = 300             # detik data sprint disimpan di memori
MIN_REFRESH = 30      # tombol "Muat ulang" tidak boleh memaksa baca ulang lebih sering dari ini
BEHIND_MILD = 10      # selisih (poin persen) di bawah rencana yang masih dianggap wajar
BEHIND_BAD = 25       # selisih yang dianggap tertinggal jauh


def _d(s):
    try:
        return date.fromisoformat(str(s)[:10])
    except (TypeError, ValueError):
        return None


def workdays(a, b):
    """Jumlah hari Senin sampai Jumat dari a sampai b, keduanya ikut dihitung (0 bila b sebelum a)."""
    if not a or not b or b < a:
        return 0
    return sum(1 for i in range((b - a).days + 1) if (a + timedelta(days=i)).weekday() < 5)


def timeline(start, end, today):
    """Posisi hari ini di dalam sprint. Semua hitungan hari kerja (Sen-Jum); hari libur nasional tidak dikenali."""
    s, e, t = _d(start), _d(end), _d(today)
    if not (s and e and t):
        return {"days": 0, "work_days": 0, "work_elapsed": 0, "work_left": 0, "expected_pct": 0, "day_no": 0}
    total = workdays(s, e)
    elapsed = workdays(s, min(t, e)) if t >= s else 0
    return {"days": (e - s).days + 1, "work_days": total, "work_elapsed": elapsed,
            "work_left": max(0, total - elapsed), "day_no": max(0, min((t - s).days + 1, (e - s).days + 1)),
            "expected_pct": round(elapsed / total * 100) if total else 0}


def pace(done_pct, expected_pct, status):
    """sesuai | agak tertinggal | tertinggal (hanya untuk sprint yang berjalan)."""
    if status != "current":
        return ""
    gap = expected_pct - done_pct
    if gap <= BEHIND_MILD:
        return "sesuai"
    return "agak tertinggal" if gap <= BEHIND_BAD else "tertinggal"


def burndown(c, history, live_remaining, today):
    """[{date, ideal, remaining}] per hari kalender dari awal sampai akhir sprint.

    `remaining` hanya ada untuk hari yang punya snapshot (dan hari ini, dari data langsung); hari lain dikosongkan,
    tidak ditebak. `ideal` turun lurus menurut hari kerja (nilai akhir hari) dari jumlah tiket di snapshot pertama."""
    s, e, t = _d(c["start"]), _d(c["end"]), _d(today)
    if not (s and e) or e < s:
        return []
    by_day = {h["day"]: max(0, h["total"] - h["cancelled"] - h["done"]) for h in history}
    scope0 = next((h["total"] - h["cancelled"] for h in history), None)
    if scope0 is None:
        scope0 = live_remaining
    total_w = workdays(s, e)
    rows = []
    for i in range((e - s).days + 1):
        d = s + timedelta(days=i)
        ideal = None
        if scope0 is not None and total_w:
            ideal = round(scope0 * (1 - workdays(s, d) / total_w), 1)
        iso = d.isoformat()
        rem = by_day.get(iso)
        if t and d == t and live_remaining is not None:
            rem = live_remaining
        rows.append({"date": iso, "ideal": ideal, "remaining": rem})
    return rows


def _who(a):
    """Assignee Plane (dict dari tracker) atau teks biasa -> nama yang ditampilkan."""
    if isinstance(a, dict):
        return a.get("name") or a.get("username") or a.get("email") or ""
    return str(a or "")


def _flags(it, c, today, tl):
    out = []
    if it["group"] in ("done", "cancelled"):
        return out
    due = str(it.get("due") or "")[:10]
    if due and due < today:
        out.append("terlambat")
    elif due and c["end"] and due > c["end"]:
        out.append("jatuh tempo setelah sprint")
    if not it.get("people"):
        out.append("tanpa assignee")
    if it["group"] == "todo" and tl["expected_pct"] >= 50 and c["status"] == "current":
        out.append("belum dimulai")
    return out


SEVERITY = {"terlambat": 0, "belum dimulai": 1, "tanpa assignee": 2, "jatuh tempo setelah sprint": 3}


def sprint_view(c, items, history, members, today, weights):
    """Satu sprint berjalan -> angka, orang, tiket, risiko, burndown."""
    tl = timeline(c["start"], c["end"], today)
    items = [{**it, "people": [_who(a) for a in it.get("people") or [] if _who(a)]} for it in items]
    counts = {g: 0 for g in GROUPS + ("cancelled",)}
    for it in items:
        counts[it["group"] if it["group"] in counts else "todo"] += 1
    scope = sum(counts[g] for g in GROUPS)
    wsum = sum(counts[g] * float(weights.get(g, 0)) for g in GROUPS)
    progress = round(wsum / scope * 100) if scope else 0
    simple = round(counts["done"] / scope * 100) if scope else 0
    people = {}
    for it in items:
        if it["group"] == "cancelled":
            continue
        for name in (it.get("people") or ["Tanpa assignee"]):
            p = people.setdefault(name, {"name": name, "counts": {g: 0 for g in GROUPS}, "total": 0, "overdue": 0,
                                         "estimate": 0.0})
            p["counts"][it["group"]] += 1
            p["total"] += 1
            if it.get("estimate"):
                p["estimate"] += it["estimate"]
            if "terlambat" in _flags(it, c, today, tl):
                p["overdue"] += 1
    rows = []
    for it in items:
        fl = _flags(it, c, today, tl)
        rows.append({**{k: it.get(k) for k in ("key", "title", "state", "group", "people", "url", "due", "priority",
                                                "estimate", "updated", "done_at", "project")}, "flags": fl})
    attention = sorted((r for r in rows if r["flags"]), key=lambda r: (min(SEVERITY[f] for f in r["flags"]), r["key"]))
    est = [it["estimate"] for it in items if it.get("estimate") is not None and it["group"] != "cancelled"]
    est_done = sum(it["estimate"] for it in items if it.get("estimate") is not None and it["group"] == "done")
    added = None
    if members:
        first_day = min(members)
        added = {"since": first_day, "count": len({it["key"] for it in items} - set(members[first_day]))}
    live_remaining = scope - counts["done"] if items else None
    api = c.get("counts") or {}
    notes = []
    if api and api.get("total") is not None and api["total"] != len(items):
        notes.append(f"Plane menghitung {api['total']} tiket, daftar yang terbaca {len(items)}.")
    return {"id": c["id"], "name": c["name"], "project": c["project"], "identifier": c["identifier"],
            "start": c["start"], "end": c["end"], "status": c["status"], "timeline": tl,
            "counts": counts, "scope": scope, "progress": progress, "progress_simple": simple,
            "pace": pace(simple, tl["expected_pct"], c["status"]), "gap": tl["expected_pct"] - simple,
            "estimate": {"items": len(est), "total": round(sum(est), 2), "done": round(est_done, 2)},
            "people": sorted(people.values(), key=lambda p: (-p["total"], p["name"])),
            "items": rows, "attention": attention, "burndown": burndown(c, history, live_remaining, today),
            "snapshots": len(history), "added": added, "notes": notes}


def brief(c, history):
    """Sprint yang belum berjalan atau sudah selesai: cukup nama, tanggal, dan hitungannya."""
    cnt = c.get("counts")
    if cnt is None and history:
        h = history[-1]
        cnt = {k: h[k] for k in ("total", "done", "cancelled", "started", "unstarted", "backlog")}
    scope = (cnt["total"] - cnt["cancelled"]) if cnt else None
    return {"id": c["id"], "name": c["name"], "project": c["project"], "start": c["start"], "end": c["end"],
            "status": c["status"], "counts": cnt, "scope": scope,
            "done_pct": round(cnt["done"] / scope * 100) if cnt and scope else None}


BULAN = ("Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des")
PACE_TEXT = {"sesuai": "sesuai rencana", "agak tertinggal": "agak tertinggal", "tertinggal": "tertinggal"}


def _short(iso):
    d = _d(iso)
    return f"{d.day} {BULAN[d.month - 1]}" if d else "?"


def sprint_text(data, url="", top=5):
    """Ringkasan sprint untuk Telegram (HTML). Angkanya dari data yang sama dengan halaman Sprint."""
    e = html.escape
    if data.get("error"):
        return "🏃 <b>Sprint</b>\n" + e(data["error"])
    lines, n = [], 0
    for p in data["projects"]:
        for s in p["current"]:
            n += 1
            tl, c = s["timeline"], s["counts"]
            if lines:
                lines.append("")
            lines.append(f"🏃 <b>{e(s['name'])}</b> · {e(s['project'])}")
            lines.append(f"{_short(s['start'])} s/d {_short(s['end'])} · hari kerja {tl['work_elapsed']} dari {tl['work_days']} "
                         f"(rencana {tl['expected_pct']}%)")
            lines.append(f"Selesai {c['done']} dari {s['scope']} ({s['progress_simple']}%) · Doing {c['doing']} · "
                         f"Review {c['review']} · QA {c['qa']} · To Do {c['todo']}")
            if s["pace"]:
                lines.append(f"Status: <b>{e(PACE_TEXT.get(s['pace'], s['pace']))}</b>")
            att = s["attention"]
            if att:
                late = sum(1 for a in att if "terlambat" in a["flags"])
                lines.append(f"Perlu perhatian: {len(att)} tiket" + (f", {late} terlambat" if late else ""))
                for a in att[:top]:
                    lines.append(f"• {e(a['key'])} {e(a['title'][:60])} ({e(', '.join(a['flags']))})")
                if len(att) > top:
                    lines.append(f"• dan {len(att) - top} lainnya")
            for note in s["notes"]:
                lines.append("⚠️ " + e(note))
        for u in p["upcoming"][:1]:
            lines.append(f"Berikutnya: {e(u['name'])} ({_short(u['start'])} s/d {_short(u['end'])})")
    if not n:
        lines.insert(0, "Tidak ada sprint yang berjalan hari ini di Plane.")
    for note in data.get("notes") or []:
        lines.append("⚠️ " + e(note))
    if url:
        lines += ["", f"Detail: {e(url)}"]
    return "🗓 <b>Sprint</b>\n" + "\n".join(lines)


class SprintBoard:
    def __init__(self, cfg, store, tracker):
        self.cfg, self.store, self.tracker = cfg, store, tracker
        self._lock = threading.Lock()
        self._cache = None        # (waktu, data)
        self.raw = None           # hasil overview terakhir (cycle lengkap), dipakai halaman Planning
        self._ex_cache = None     # (waktu, data) untuk Module dan Intake

    def weights(self):
        w = dict((self.cfg.get("teamboard") or {}).get("weights") or {})
        return {g: w.get(g, 0) for g in GROUPS}

    def build(self, now=None, force=False):
        now = now or time.time()
        with self._lock:
            c = self._cache
            if c and now - c[0] < (MIN_REFRESH if force else TTL):
                return c[1]
            data = self._build(now)
            if not data.get("error"):
                self._cache = (now, data)
            return data

    def _build(self, now):
        st = self.tracker.status()
        res = {"provider": st["provider"], "label": st["label"], "generated_at": now, "error": "", "notes": [],
               "projects": [], "weights": self.weights()}
        if st["provider"] != "plane":
            res["error"] = "Halaman Sprint memakai Cycles Plane. Pilih Plane sebagai tracker di config (tracker.provider: plane)."
            return res
        if not st["enabled"]:
            res["error"] = "Plane belum lengkap: isi url, workspace, dan api_key di config / .env."
            return res
        cy = self.tracker.cycles(today=time.strftime("%Y-%m-%d", time.localtime(now)))
        if cy is None:
            res["error"] = "Sprint dimatikan di config (tracker.plane.cycles.enabled: false)."
            return res
        try:
            ov = cy.overview(self.store)
        except TrackerError as ex:
            res["error"] = str(ex)
            return res
        self.raw = ov
        today = cy.today_for("")
        res["today"] = today
        for msg in ov["errors"]:
            res["notes"].append(msg)
        if ov.get("skipped"):
            res["skipped"] = ov["skipped"]
            res["notes"].append(f"{len(ov['skipped'])} project dilewati karena akunmu tidak punya akses ke Cycles-nya "
                                f"({', '.join(ov['skipped'])}). Batasi dengan tracker.plane.projects bila tidak perlu.")
        for e in ov["projects"]:
            cur = []
            for c in e["current"]:
                hist = self._hist(c["id"])
                mem = self._members(c["id"])
                cur.append(sprint_view(c, c.get("items") or [], hist, mem, cy.today_for(c.get("timezone") or ""),
                                       res["weights"]))
            res["projects"].append({
                "project": {k: e["project"].get(k) for k in ("id", "name", "identifier")},
                "current": cur,
                "upcoming": [brief(c, []) for c in e["upcoming"]],
                "recent": [brief(c, self._hist(c["id"])) for c in reversed(e["recent"])]})
        if not res["projects"] and not res["notes"]:
            res["error"] = "Tidak ada project Plane yang terbaca (cek plane.projects)."
        return res

    def extras(self, now=None, force=False):
        """Progres Module dan isi Intake, dibaca terpisah dari sprint (gagal di sini tidak mengganggu halaman sprint)."""
        now = now or time.time()
        with self._lock:
            c = self._ex_cache
            if c and now - c[0] < (MIN_REFRESH if force else TTL):
                return c[1]
            data = self._extras(now)
            if not data.get("error"):
                self._ex_cache = (now, data)
            return data

    def _extras(self, now):
        st = self.tracker.status()
        res = {"provider": st["provider"], "generated_at": now, "error": "", "notes": [], "projects": []}
        if st["provider"] != "plane":
            res["error"] = "Module dan Intake hanya tersedia untuk Plane."
            return res
        if not st["enabled"]:
            res["error"] = "Plane belum lengkap: isi url, workspace, dan api_key di config / .env."
            return res
        ex = self.tracker.extras(today=time.strftime("%Y-%m-%d", time.localtime(now)))
        if ex is None:
            res["error"] = "Dimatikan di config (tracker.plane.cycles.enabled: false)."
            return res
        try:
            projects = ex.p.projects()
        except TrackerError as err:
            res["error"] = str(err)
            return res
        from .extras import MAX_DETAILS
        forb = []
        for p in projects:
            name = p.get("name") or p.get("identifier") or ""
            e = {"project": {k: p.get(k) for k in ("id", "name", "identifier")}, "modules": [], "modules_closed": 0,
                 "modules_total": 0, "modules_unread": 0, "intake": None, "errors": []}
            try:
                mods, closed, total = ex.modules(p)
                e.update(modules=mods, modules_closed=closed, modules_total=total,
                         modules_unread=sum(1 for m in mods if m["counts"] is None))
            except TrackerError as err:
                if not is_forbidden(err):
                    e["errors"].append(f"Module {name}: {err}")
                else:
                    forb.append(name)
                    continue                 # bukan anggota project ini: lewati seluruhnya
            try:
                e["intake"] = ex.intake(p)
            except TrackerError as err:
                if not is_forbidden(err):
                    e["errors"].append(f"Intake {name}: {err}")
            res["projects"].append(e)
        if forb:
            res["notes"].append(f"{len(forb)} project dilewati karena akunmu tidak punya akses ({', '.join(forb)}).")
        res["max_details"] = MAX_DETAILS
        return res

    def sprint_map(self, now=None):
        """Peta tiket -> sprint untuk halaman lain (Pantau Tim, Daily, Delivery). Tidak pernah melempar error.

        Sprint berjalan dibaca langsung (dari cache 5 menit); sprint yang baru selesai dari snapshot terakhir
        di database, jadi tidak menambah request ke Plane. Tiket yang pindah sprint memakai sprint terbaru."""
        out = {"enabled": False, "error": "", "current": [], "map": {}}
        try:
            d = self.build(now)
        except Exception as ex:                      # halaman lain tetap jalan walau Plane bermasalah
            log.warning("Peta sprint gagal: %s", ex)
            out["error"] = "Gagal membaca sprint: " + str(ex)
            return out
        if d.get("error"):
            out["error"] = d["error"]
            return out
        out["enabled"] = True
        for p in d["projects"]:
            for c in p["recent"]:
                mem = self._members(c["id"])
                if mem:
                    for key in mem[max(mem)]:
                        out["map"].setdefault(key, {"s": c["name"], "st": "completed"})
        for p in d["projects"]:
            for c in p["current"]:
                out["current"].append({"name": c["name"], "start": c["start"], "end": c["end"], "project": c["project"]})
                for it in c["items"]:
                    out["map"][it["key"]] = {"s": c["name"], "st": "current"}
        return out

    def _hist(self, cid):
        try:
            return self.store.cycle_history(cid) if self.store else []
        except Exception:
            return []

    def _members(self, cid):
        try:
            return self.store.cycle_members(cid) if self.store else {}
        except Exception:
            return {}
