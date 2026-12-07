"""Pantau Tim: where the team's work stands, built from the tracker (Jira / Plane) and GitLab.

Pure logic on top of `Tracker.team_items` and `Delivery.rows`, so it is easy to test with fakes.
"""
import json
import re
import statistics
import time

from .tracker import match_members

GROUPS = ("todo", "doing", "review", "qa", "done")
LABELS = {"todo": "To Do", "doing": "Doing", "review": "Review", "qa": "QA", "done": "Done"}
DAY = 86400


def _days(ts, now):
    return None if not ts else max(0, int((now - ts) // DAY))


def _due_ts(due):
    try:
        return time.mktime(time.strptime(str(due)[:10], "%Y-%m-%d")) + DAY - 1   # due day counts until its end
    except (TypeError, ValueError):
        return None


def _usernames(row):
    out = set()
    try:
        for a in json.loads(row.get("assignees") or "[]"):
            if a.get("username"):
                out.add(a["username"].lower())
    except (TypeError, ValueError):
        pass
    if not out and row.get("author_username"):
        out.add(str(row["author_username"]).lower())
    return out


KEY_RE = re.compile(r"\b([A-Za-z][A-Za-z0-9]{1,9}-\d{1,7})\b")
WEEKS = 8


def _ticket_keys(*texts):
    return {m.group(1).upper() for t in texts for m in KEY_RE.finditer(str(t or ""))}


def _iso(s):
    try:
        from datetime import datetime
        return datetime.fromisoformat(re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", str(s).replace("Z", "+00:00"))).timestamp()
    except Exception:
        return None


def _day(ts):
    return time.strftime("%Y-%m-%d", time.localtime(ts))


def weekly_done(done_ts, now, weeks=WEEKS):
    """Finished tickets per week (Monday start), oldest first, for the last `weeks` weeks including this one."""
    lt = time.localtime(now)
    monday = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday - lt.tm_wday, 12, 0, 0, 0, 0, -1))
    starts = [monday - i * 7 * DAY for i in range(weeks - 1, -1, -1)]
    out = [{"date": _day(t), "done": 0} for t in starts]
    for ts in done_ts:
        for i in range(weeks - 1, -1, -1):
            if _day(ts) >= out[i]["date"]:
                out[i]["done"] += 1
                break
    return out


class TeamBoard:
    def __init__(self, cfg, store, tracker, delivery, sprints=None):
        self.cfg = (cfg.get("teamboard") or {})
        self.store, self.tracker, self.delivery = store, tracker, delivery
        self.sprints = sprints      # sprint.SprintBoard atau None (mode "Sprint berjalan" butuh ini)

    # ------------------------------------------------------------------ helpers
    def weights(self):
        return self.cfg.get("weights") or {}

    def progress(self, counts):
        """(weighted %, simple %) over the tickets in scope. Cancelled tickets are not in `counts`."""
        total = sum(counts.get(g, 0) for g in GROUPS)
        if not total:
            return 0, 0
        w = self.weights()
        weighted = sum(counts.get(g, 0) * float(w.get(g, 0)) for g in GROUPS) / total
        return round(weighted * 100), round(counts.get("done", 0) / total * 100)

    def teams(self):
        seen, out = set(), []
        for m in self.delivery.team():
            t = m.get("team") or "Lainnya"
            if t not in seen:
                seen.add(t)
                out.append(t)
        return out

    def _mrs(self, now):
        """MR rows of the last 120 days (best effort: a GitLab outage must not break the board)."""
        try:
            return list(self.delivery.rows(now - 120 * DAY, now + DAY)), ""
        except Exception:
            return [], "MR GitLab tidak bisa dibaca sekarang; angka dan keterkaitan MR dikosongkan."

    def _history(self, provider, now):
        try:
            return self.store.tracker_history(provider, _day(now - 120 * DAY)) if self.store else {}
        except Exception:
            return {}

    @staticmethod
    def status_days(hist, state, today, first_day):
        """(days in the current status, is it only a lower bound). Counts back over consecutive daily snapshots."""
        run = list(hist or [])
        if not run or run[-1][1] != state:
            return None, True
        i = len(run) - 1
        while i > 0 and run[i - 1][1] == state:
            i -= 1
        start = run[i][0]
        try:
            days = (time.mktime(time.strptime(today, "%Y-%m-%d")) - time.mktime(time.strptime(start, "%Y-%m-%d"))) // DAY
        except ValueError:
            return None, True
        return int(days), start == first_day

    # --------------------------------------------------------------------- main
    def build(self, team=None, days=None, now=None, sprint=False):
        now = now or time.time()
        days = int(days or self.cfg.get("period_days") or 30)
        st = self.tracker.status()
        res = {"provider": st["provider"], "label": st["label"], "enabled": st["enabled"], "generated_at": now,
               "team": team or "", "teams": self.teams(), "days": days, "notes": [], "error": "",
               "summary": {}, "columns": [], "people": [], "items": [], "weights": self.weights(), "sprint": None,
               "attention": [], "weekly": [], "mr_queue": [], "hygiene": {}}
        all_members = self.delivery.team()
        members = [m for m in all_members if not team or (m.get("team") or "Lainnya") == team]
        if not st["enabled"]:
            res["error"] = ("Tracker belum aktif. Pilih Jira atau Plane di halaman Daily task, lalu isi "
                            "pengaturannya di config / .env.") if st["provider"] != "none" else \
                "Tracker dimatikan (provider: none). Pilih Jira atau Plane di halaman Daily task."
            return res
        if not members:
            res["error"] = "Daftar anggota tim masih kosong: isi di halaman Delivery tim."
            return res
        sp_keys, smap = None, {}
        if sprint:
            sm = self.sprints.sprint_map(now) if self.sprints else {"enabled": False, "error": "Sprint belum tersedia."}
            if not sm["enabled"] or not sm["current"]:
                res["error"] = sm["error"] or "Tidak ada sprint yang sedang berjalan di Plane hari ini."
                return res
            smap = sm["map"]
            sp_keys = {k for k, v in smap.items() if v["st"] == "current"}
            start = min(time.mktime(time.strptime(c["start"], "%Y-%m-%d")) for c in sm["current"] if c["start"])
            days = max(1, int((now - start) // DAY) + 1)
            res["days"] = days
            res["sprint"] = {"names": [c["name"] for c in sm["current"]], "start": min(c["start"] for c in sm["current"]),
                             "end": max(c["end"] for c in sm["current"]), "tickets": len(sp_keys)}
        try:
            fetched = self.tracker.items(lookback=max(days, WEEKS * 7))
        except Exception as ex:
            res["error"] = f"Gagal membaca {st['label']}: {ex}"
            res["sprint"] = None
            return res
        if sp_keys is not None:
            fetched = [it for it in fetched if it.get("key") in sp_keys]

        since = now - days * DAY
        stuck_after = int(self.cfg.get("stuck_days") or 3)
        today = _day(now)
        mr_rows, note = self._mrs(now)
        if note:
            res["notes"].append(note)
        hist = self._history(st["provider"], now)
        first_day = min((h[0][0] for h in hist.values() if h), default=today)

        # MRs: open count per person, and which MRs mention which ticket
        open_by_user, by_ticket, orphans = {}, {}, []
        member_names = {m["username"].lower(): m for m in members}
        for r in mr_rows:
            users = _usernames(r)
            keys = _ticket_keys(r.get("title"), r.get("source_branch"), r.get("description"))
            mr = {"iid": r.get("iid"), "title": r.get("title") or "", "url": r.get("web_url") or "",
                  "state": r.get("_state"), "project": r.get("project") or ""}
            for k in keys:
                by_ticket.setdefault(k, []).append(mr)
            if r.get("_state") != "open":
                continue
            created = _iso(r.get("mr_created_at")) or r.get("first_seen")
            age = _days(created, now)
            mine = [member_names[u] for u in users if u in member_names]
            for m in mine:
                open_by_user[m["username"].lower()] = open_by_user.get(m["username"].lower(), 0) + 1
            if mine:
                res["mr_queue"].append({**mr, "age_days": age, "people": [m["name"] or m["username"] for m in mine],
                                        "usernames": [m["username"] for m in mine], "has_ticket": bool(keys)})
                if not keys:
                    orphans.append(mr)
        res["mr_queue"].sort(key=lambda m: -(m["age_days"] or 0))

        by_person = {m["username"]: {"username": m["username"], "name": m.get("name") or m["username"],
                                     "team": m.get("team") or "Lainnya", "counts": {g: 0 for g in GROUPS},
                                     "active": 0, "mr_open": open_by_user.get(m["username"].lower(), 0),
                                     "mr_oldest_days": 0, "oldest_days": 0, "overdue": 0} for m in members}
        for m in res["mr_queue"]:
            for u in m["usernames"]:
                if u in by_person:
                    by_person[u]["mr_oldest_days"] = max(by_person[u]["mr_oldest_days"], m["age_days"] or 0)

        counts = {g: 0 for g in GROUPS}
        items, cancelled, done_ts, lead = [], 0, [], []
        unassigned = stale = 0
        unknown = {}
        for it in fetched:
            who = match_members(it, members)
            g = it.get("group")
            active = g not in ("done", "cancelled")
            if not who:
                touched = it.get("updated") or 0
                if active and touched >= since:
                    if not it.get("people"):
                        unassigned += 1
                    elif not match_members(it, all_members):
                        for p in it["people"]:
                            nm = p.get("name") or p.get("username") or p.get("email") or "?"
                            unknown[nm] = unknown.get(nm, 0) + 1
                continue
            if g == "cancelled":
                cancelled += 1
                continue
            if g not in GROUPS:
                g = "todo"
            moved = it.get("done_at") or it.get("updated")
            if g == "done":
                if moved:
                    done_ts.append(moved)
                if not moved or moved < since:
                    continue   # finished before the period
                if it.get("created") and it.get("done_at") and it["done_at"] >= it["created"]:
                    lead.append((it["done_at"] - it["created"]) / DAY)
            age = _days(it.get("updated"), now)
            sdays, lower = (None, True)
            if g != "done":
                sdays, lower = self.status_days(hist.get(it.get("key")), it.get("state") or "", today, first_day)
                if sdays is None:
                    sdays, lower = age, True
                elif lower and age is not None:
                    sdays = max(sdays, age)
            due = _due_ts(it.get("due"))
            overdue = bool(due and g != "done" and due < now)
            linked = by_ticket.get(str(it.get("key") or "").upper(), [])
            flags = []
            if overdue:
                flags.append("terlambat")
            elif due and g != "done" and due - now <= 3 * DAY:
                flags.append("hampir jatuh tempo")
            if g in ("doing", "review", "qa") and sdays is not None and sdays >= stuck_after:
                flags.append("macet")
            if mr_rows and g in ("doing", "review") and not linked:
                flags.append("tanpa MR")
            if linked and g in ("todo", "doing", "review") and all(m["state"] == "merged" for m in linked):
                flags.append("MR sudah merge")
            if g != "done" and age is not None and age >= 14 and "macet" not in flags:
                flags.append("tidak ada update 14 hari")
                stale += 1
            counts[g] += 1
            for m in who:
                row = by_person[m["username"]]
                row["counts"][g] += 1
                if g != "done":
                    row["active"] += 1
                    row["oldest_days"] = max(row["oldest_days"], sdays or 0)
                    row["overdue"] += 1 if overdue else 0
            items.append({"key": it.get("key"), "title": it.get("title"), "url": it.get("url"),
                          "state": it.get("state"), "group": g, "people": [m["name"] or m["username"] for m in who],
                          "usernames": [m["username"] for m in who], "priority": it.get("priority") or "",
                          "due": it.get("due") or "", "overdue": overdue, "age_days": age,
                          "status_days": sdays, "status_days_min": bool(lower and g != "done"), "flags": flags,
                          "mrs": [{"iid": m["iid"], "url": m["url"], "state": m["state"]} for m in linked[:4]],
                          "project": it.get("project") or "", "sprint": (smap.get(it.get("key")) or {}).get("s", "")})

        order = {g: i for i, g in enumerate(("doing", "review", "qa", "todo", "done"))}
        items.sort(key=lambda i: (order[i["group"]], -(i["status_days"] or 0), i["key"] or ""))

        # workload: active tickets + open MRs against the team median
        people = sorted(by_person.values(), key=lambda p: (-p["active"], p["name"]))
        loads = [p["active"] + p["mr_open"] for p in people]
        median = statistics.median(loads) if loads else 0
        ratio = float(self.cfg.get("overload_ratio") or 1.5)
        for p in people:
            p["load"] = p["active"] + p["mr_open"]
            p["overloaded"] = bool(len(people) >= 3 and median > 0 and p["load"] > ratio * median and p["load"] >= 4)

        weighted, simple = self.progress(counts)
        res["items"] = items
        res["columns"] = [{"group": g, "label": LABELS[g], "count": counts[g]} for g in GROUPS]
        res["people"] = people
        res["weekly"] = weekly_done(done_ts, now)
        res["mr_queue"] = res["mr_queue"][:10]
        res["hygiene"] = {"unassigned": unassigned, "stale": stale,
                          "unknown_people": [{"name": k, "count": v} for k, v in
                                             sorted(unknown.items(), key=lambda kv: -kv[1])[:8]],
                          "mr_without_ticket": len(orphans)}
        weights = {"terlambat": 0, "macet": 1, "tanpa MR": 2, "MR sudah merge": 3, "hampir jatuh tempo": 4,
                   "tidak ada update 14 hari": 5}
        att = [i for i in items if i["flags"]]
        att.sort(key=lambda i: (min(weights.get(f, 9) for f in i["flags"]), -(i["status_days"] or 0)))
        res["attention"] = att[:15]
        res["summary"] = {"total": sum(counts.values()), "active": sum(counts[g] for g in GROUPS if g != "done"),
                          "doing": counts["doing"], "review_qa": counts["review"] + counts["qa"],
                          "done": counts["done"], "overdue": sum(1 for i in items if i["overdue"]),
                          "stuck": sum(1 for i in items if "macet" in i["flags"]), "cancelled": cancelled,
                          "progress": weighted, "progress_simple": simple,
                          "lead_days": round(statistics.median(lead), 1) if lead else None,
                          "done_week": res["weekly"][-1]["done"] if res["weekly"] else 0,
                          "median_load": median}
        return res
