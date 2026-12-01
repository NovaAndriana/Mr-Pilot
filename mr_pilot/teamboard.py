"""Pantau Tim: where the team's work stands, built from the tracker (Jira / Plane) and GitLab.

Pure logic on top of `Tracker.team_items` and `Delivery.rows`, so it is easy to test with fakes.
"""
import json
import time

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


class TeamBoard:
    def __init__(self, cfg, store, tracker, delivery):
        self.cfg = (cfg.get("teamboard") or {})
        self.store, self.tracker, self.delivery = store, tracker, delivery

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

    def _open_mrs(self):
        """Open MRs per lower-case GitLab username (best effort: a GitLab outage must not break the board)."""
        try:
            end = time.time() + DAY
            rows = self.delivery.rows(end - 120 * DAY, end)
        except Exception:
            return {}, "MR GitLab tidak bisa dibaca sekarang; angka MR dikosongkan."
        out = {}
        for r in rows:
            if r.get("_state") != "open":
                continue
            for u in _usernames(r):
                out[u] = out.get(u, 0) + 1
        return out, ""

    # --------------------------------------------------------------------- main
    def build(self, team=None, days=None, now=None):
        now = now or time.time()
        days = int(days or self.cfg.get("period_days") or 30)
        st = self.tracker.status()
        res = {"provider": st["provider"], "label": st["label"], "enabled": st["enabled"], "generated_at": now,
               "team": team or "", "teams": self.teams(), "days": days, "notes": [], "error": "",
               "summary": {}, "columns": [], "people": [], "items": [], "weights": self.weights()}
        members = [m for m in self.delivery.team() if not team or (m.get("team") or "Lainnya") == team]
        if not st["enabled"]:
            res["error"] = ("Tracker belum aktif. Pilih Jira atau Plane di halaman Daily task, lalu isi "
                            "pengaturannya di config / .env.") if st["provider"] != "none" else \
                "Tracker dimatikan (provider: none). Pilih Jira atau Plane di halaman Daily task."
            return res
        if not members:
            res["error"] = "Daftar anggota tim masih kosong: isi di halaman Delivery tim."
            return res
        try:
            pairs = self.tracker.team_items(members, lookback=days)
        except Exception as ex:
            res["error"] = f"Gagal membaca {st['label']}: {ex}"
            return res

        since = now - days * DAY
        stuck_after = int(self.cfg.get("stuck_days") or 3)
        mrs, note = self._open_mrs()
        if note:
            res["notes"].append(note)

        by_person = {m["username"]: {"username": m["username"], "name": m.get("name") or m["username"],
                                     "team": m.get("team") or "Lainnya", "counts": {g: 0 for g in GROUPS},
                                     "active": 0, "mr_open": mrs.get(m["username"].lower(), 0),
                                     "oldest_days": 0, "overdue": 0} for m in members}
        counts = {g: 0 for g in GROUPS}
        items, cancelled = [], 0
        for it, who in pairs:
            g = it.get("group")
            if g == "cancelled":
                cancelled += 1
                continue
            if g not in GROUPS:
                g = "todo"
            moved = it.get("done_at") or it.get("updated")
            if g == "done" and (not moved or moved < since):
                continue   # finished before the period
            age = _days(it.get("updated"), now)
            due = _due_ts(it.get("due"))
            overdue = bool(due and g != "done" and due < now)
            flags = []
            if overdue:
                flags.append("terlambat")
            elif due and g != "done" and due - now <= 3 * DAY:
                flags.append("hampir jatuh tempo")
            if g in ("doing", "review", "qa") and age is not None and age >= stuck_after:
                flags.append("macet")
            counts[g] += 1
            for m in who:
                row = by_person[m["username"]]
                row["counts"][g] += 1
                if g != "done":
                    row["active"] += 1
                    row["oldest_days"] = max(row["oldest_days"], age or 0)
                    row["overdue"] += 1 if overdue else 0
            items.append({"key": it.get("key"), "title": it.get("title"), "url": it.get("url"),
                          "state": it.get("state"), "group": g, "people": [m["name"] or m["username"] for m in who],
                          "usernames": [m["username"] for m in who], "priority": it.get("priority") or "",
                          "due": it.get("due") or "", "overdue": overdue, "age_days": age, "flags": flags,
                          "project": it.get("project") or ""})

        order = {g: i for i, g in enumerate(("doing", "review", "qa", "todo", "done"))}
        items.sort(key=lambda i: (order[i["group"]], -(i["age_days"] or 0), i["key"] or ""))
        weighted, simple = self.progress(counts)
        res["items"] = items
        res["columns"] = [{"group": g, "label": LABELS[g], "count": counts[g]} for g in GROUPS]
        res["people"] = sorted(by_person.values(), key=lambda p: (-p["active"], p["name"]))
        res["summary"] = {"total": sum(counts.values()), "active": sum(counts[g] for g in GROUPS if g != "done"),
                          "doing": counts["doing"], "review_qa": counts["review"] + counts["qa"],
                          "done": counts["done"], "overdue": sum(1 for i in items if i["overdue"]),
                          "stuck": sum(1 for i in items if "macet" in i["flags"]), "cancelled": cancelled,
                          "progress": weighted, "progress_simple": simple}
        return res
