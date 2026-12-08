"""Sprint planning (hanya membaca): kandidat dari backlog, sisa sprint berjalan, kapasitas per orang, dan peringatan tiket.

Tidak ada yang ditulis ke Plane. Susunan usulan sprint hanya hitungan di layar (dipilih di browser).
Satuan beban adalah jumlah tiket: estimasi di Plane belum dipakai untuk menghitung kapasitas, karena bentuk
`estimate_point` tipe time belum dipastikan. Jumlah estimasi tetap ditampilkan kalau ada.
"""
import logging
import threading
import time
from datetime import timedelta

from .sprint import MIN_REFRESH, TTL, _d, _who, workdays
from .tracker import TrackerError

log = logging.getLogger("mr_pilot.planning")

PRIO = {"urgent": 0, "high": 1, "medium": 2, "low": 3}
VELOCITY_CYCLES = 3        # rata-rata tiket selesai per orang dari sekian sprint terakhir
MAX_CANDIDATES = 300


def prio_rank(p):
    return PRIO.get(str(p or "").lower(), 4)


def candidate_key(it):
    """Prioritas dulu, lalu jatuh tempo terdekat (kosong paling akhir), lalu yang paling lama tidak disentuh."""
    return (prio_rank(it.get("priority")), str(it.get("due") or "9999")[:10], it.get("updated") or 0, it.get("key") or "")


def next_window(cur, up):
    """Jendela sprint yang direncanakan: cycle upcoming kalau sudah ada, kalau belum perkiraan dari sprint berjalan."""
    if up:
        s, e = _d(up["start"]), _d(up["end"])
        return {"id": up["id"], "name": up["name"], "start": up["start"], "end": up["end"], "exists": True,
                "estimated": False, "work_days": workdays(s, e)}
    if cur:
        cs, ce = _d(cur["start"]), _d(cur["end"])
        if cs and ce:
            s = ce + timedelta(days=1)
            while s.weekday() >= 5:
                s += timedelta(days=1)
            e = s + timedelta(days=(ce - cs).days)
            return {"id": "", "name": "Sprint berikutnya (belum dibuat di Plane)", "start": s.isoformat(),
                    "end": e.isoformat(), "exists": False, "estimated": True, "work_days": workdays(s, e)}
    return None


def row(it, window, max_estimate, origin=""):
    """Tiket untuk papan: field tampilan + peringatan (yang bisa dipastikan dari data)."""
    people = [n for n in (_who(a) for a in it.get("people") or []) if n]
    w = []
    if not people:
        w.append("tanpa PIC")
    est = it.get("estimate")
    if est is None:
        w.append("tanpa estimasi")
    elif max_estimate and est > max_estimate:
        w.append("terlalu besar")
    due = str(it.get("due") or "")[:10]
    if due and window and due < window["start"]:
        w.append("jatuh tempo sebelum sprint")
    return {"key": it.get("key"), "title": it.get("title"), "url": it.get("url"), "priority": it.get("priority") or "",
            "due": due, "estimate": est, "people": people, "group": it.get("group"), "state": it.get("state"),
            "origin": origin, "warnings": w}


def capacity(names, velocity, n_cycles, manual, days_off, work_days):
    """Kapasitas per orang untuk sprint yang direncanakan, dalam tiket.

    Dasar: angka manual dari config kalau ada, kalau tidak rata-rata tiket selesai di sprint terakhir.
    Dikurangi hari libur (config) secara proporsional terhadap hari kerja sprint. Tanpa dasar: None (tidak ditebak)."""
    out = []
    low_manual = {str(k).strip().lower(): v for k, v in (manual or {}).items()}
    low_off = {str(k).strip().lower(): v for k, v in (days_off or {}).items()}
    for name in sorted(names, key=str.lower):
        # Nol tiket selesai di semua sprint = orang baru atau datanya tidak ada: tidak dianggap kapasitas nol
        vel = round(velocity[name] / n_cycles, 1) if n_cycles and velocity.get(name) else None
        man = low_manual.get(name.lower())
        base = man if man is not None else vel
        off = low_off.get(name.lower()) or 0
        cap = None
        if base is not None:
            cap = round(base * max(0, work_days - off) / work_days, 1) if work_days else base
        out.append({"name": name, "velocity": vel, "manual": man, "days_off": off, "capacity": cap,
                    "source": "config" if man is not None else ("riwayat" if vel is not None else "")})
    return out


class Planner:
    def __init__(self, cfg, store, tracker, sprints):
        self.cfg, self.store, self.tracker, self.sprints = cfg, store, tracker, sprints
        self._lock = threading.Lock()
        self._cache = None
        self._done = {}       # cycle id -> {nama: tiket selesai}; sprint yang sudah selesai tidak berubah

    def settings(self):
        pc = ((self.cfg.get("tracker") or {}).get("plane") or {}).get("cycles") or {}
        return {"capacity": pc.get("capacity") or {}, "days_off": pc.get("days_off") or {},
                "max_estimate": float(pc.get("max_estimate") or 0)}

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
        base = self.sprints.build(now)
        res = {"provider": base.get("provider"), "label": base.get("label"), "generated_at": now, "error": base.get("error", ""),
               "notes": list(base.get("notes") or []), "projects": [], "unit": "tiket",
               "write": bool(self.tracker.write_enabled())}
        if res["error"]:
            return res
        raw = self.sprints.raw
        st = self.settings()
        try:
            backlog = self.tracker.items()
        except Exception as ex:
            res["error"] = f"Gagal membaca {base.get('label') or 'tracker'}: {ex}"
            return res
        cy = self.tracker.cycles(today=base.get("today"))
        for e in (raw or {}).get("projects", []):
            try:
                res["projects"].append(self._project(e, backlog, cy, st))
            except TrackerError as ex:
                res["notes"].append(f"{e['project'].get('name')}: {ex}")
        if not res["projects"] and not res["notes"]:
            res["error"] = "Tidak ada project Plane yang terbaca (cek plane.projects)."
        return res

    def _velocity(self, cy, recent):
        """({nama: total tiket selesai}, jumlah sprint yang terbaca) dari sprint selesai paling akhir."""
        total, used = {}, 0
        for c in recent[-VELOCITY_CYCLES:]:
            if c["id"] not in self._done:
                items, _ = cy.items(c)
                done = {}
                for it in items:
                    if it["group"] == "done":
                        for n in (_who(a) for a in it.get("people") or []):
                            if n:
                                done[n] = done.get(n, 0) + 1
                self._done[c["id"]] = done
            used += 1
            for n, k in self._done[c["id"]].items():
                total[n] = total.get(n, 0) + k
        return total, used

    def _project(self, e, backlog, cy, st):
        p = e["project"]
        cur = e["current"][0] if e["current"] else None
        up = e["upcoming"][0] if e["upcoming"] else None
        out = {"project": {k: p.get(k) for k in ("id", "name", "identifier")}, "message": "", "notes": [],
               "current": {k: cur[k] for k in ("id", "name", "start", "end")} if cur else None,
               "window": next_window(cur, up), "carry": [], "planned": [], "candidates": [],
               "capacity": [], "velocity_cycles": 0, "settings": {"max_estimate": st["max_estimate"]}}
        if len(e["current"]) > 1:
            out["notes"].append(f"Ada {len(e['current'])} sprint berjalan; yang dipakai: {cur['name']}.")
        win = out["window"]
        if not win:
            out["message"] = "Belum ada sprint berjalan maupun sprint berikutnya di Plane untuk project ini."
            return out
        cur_keys = {i["key"] for i in (cur or {}).get("items", [])}
        up_items = []
        if up:
            up_items, _ = cy.items(up)
        up_keys = {i["key"] for i in up_items}
        mo = self._recent_origin(e["recent"])
        out["carry"] = [row(i, win, st["max_estimate"], cur["name"]) for i in (cur or {}).get("items", [])
                        if i["group"] not in ("done", "cancelled") and i["key"] not in up_keys]
        out["planned"] = [row(i, win, st["max_estimate"], up["name"]) for i in up_items if i["group"] != "cancelled"]
        cands = sorted((i for i in backlog if i.get("project") == (p.get("name") or p.get("identifier"))
                        and i["group"] not in ("done", "cancelled") and i["key"] not in cur_keys | up_keys), key=candidate_key)
        out["candidates_total"] = len(cands)
        out["candidates"] = [row(i, win, st["max_estimate"], mo.get(i["key"], "")) for i in cands[:MAX_CANDIDATES]]
        vel, used = self._velocity(cy, e["recent"]) if e["recent"] else ({}, 0)
        out["velocity_cycles"] = used
        names = {n for r in out["carry"] + out["planned"] + out["candidates"] for n in r["people"]}
        names |= set(vel) | {k for k in st["capacity"]}
        out["capacity"] = capacity(names, vel, used, st["capacity"], st["days_off"], win["work_days"])
        return out

    def _recent_origin(self, recent):
        """tiket -> nama sprint selesai terakhir yang memuatnya (dari snapshot; kosong kalau belum ada)."""
        mo = {}
        for c in recent:
            try:
                mem = self.store.cycle_members(c["id"]) if self.store else {}
            except Exception:
                mem = {}
            if mem:
                for k in mem[max(mem)]:
                    mo[k] = c["name"]
        return mo
