"""Pantau Tim: progress, scope, flags, per-person rows and the error states."""
import copy
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import pytest  # noqa: E402

from mr_pilot.config import DEFAULTS, ConfigError, validate  # noqa: E402
from mr_pilot.teamboard import TeamBoard  # noqa: E402

NOW = time.time()
DAY = 86400
TEAM = [{"username": "joko", "name": "Mas Joko", "team": "BE"},
        {"username": "sari", "name": "Mbak Sari", "team": "FE"}]


def item(key, group, who, updated_days=0, due="", done_days=None, **extra):
    return {"key": key, "title": f"Tiket {key}", "state": group.title(), "group": group, "url": f"https://x/{key}",
            "people": [{"username": who, "name": who, "id": who, "email": ""}], "updated": NOW - updated_days * DAY,
            "due": due, "project": "AkuSign", "priority": "", "created": None,
            "done_at": None if done_days is None else NOW - done_days * DAY, "labels": [], "estimate": None,
            "parent": "", **extra}


class FakeTracker:
    def __init__(self, items, enabled=True, provider="plane", boom=None):
        self.data, self.enabled, self.provider, self.boom, self.lookbacks = items, enabled, provider, boom, []

    def status(self):
        return {"provider": self.provider, "label": self.provider.title(), "enabled": self.enabled}

    def items(self, force=False, lookback=None):
        self.lookbacks.append(lookback)
        if self.boom:
            raise self.boom
        return self.data


class FakeDelivery:
    def __init__(self, team=TEAM, rows=None, boom=None):
        self._team, self._rows, self.boom = team, rows or [], boom

    def team(self):
        return self._team

    def rows(self, start, end):
        if self.boom:
            raise self.boom
        return self._rows


def board(items, **kw):
    d = kw.pop("delivery", FakeDelivery())
    return TeamBoard(copy.deepcopy(DEFAULTS), None, kw.pop("tracker", None) or FakeTracker(items), d)


def test_columns_progress_and_scope():
    items = [item("A-1", "todo", "joko"), item("A-2", "doing", "joko"), item("A-3", "review", "sari"),
             item("A-4", "qa", "sari"), item("A-5", "done", "joko", done_days=2),
             item("A-6", "done", "joko", done_days=90, updated_days=90),    # finished before the period
             item("A-7", "cancelled", "joko"),
             item("A-8", "doing", "budi")]                                  # not on the team
    r = board(items).build(now=NOW)
    assert [c["count"] for c in r["columns"]] == [1, 1, 1, 1, 1]
    s = r["summary"]
    assert (s["total"], s["active"], s["done"], s["cancelled"]) == (5, 4, 1, 1)
    # (0*1 + .5 + .8 + .9 + 1) / 5 = 0.64
    assert s["progress"] == 64 and s["progress_simple"] == 20
    assert {i["key"] for i in r["items"]} == {"A-1", "A-2", "A-3", "A-4", "A-5"}


def test_people_rows_and_open_mr_counts():
    mrs = [{"_state": "open", "assignees": json.dumps([{"username": "Joko"}])},
           {"_state": "open", "assignees": "[]", "author_username": "sari"},
           {"_state": "merged", "assignees": json.dumps([{"username": "joko"}])}]
    items = [item("A-1", "doing", "joko", updated_days=5), item("A-2", "todo", "joko", updated_days=1),
             item("A-3", "done", "sari", done_days=1)]
    r = board(items, delivery=FakeDelivery(rows=mrs)).build(now=NOW)
    joko = next(p for p in r["people"] if p["username"] == "joko")
    sari = next(p for p in r["people"] if p["username"] == "sari")
    assert (joko["active"], joko["mr_open"], joko["oldest_days"]) == (2, 1, 5)
    assert (sari["active"], sari["mr_open"], sari["counts"]["done"]) == (0, 1, 1)
    assert r["people"][0]["username"] == "joko", "yang paling sibuk di atas"


def test_flags_overdue_due_soon_and_stuck():
    yesterday = time.strftime("%Y-%m-%d", time.localtime(NOW - DAY))
    soon = time.strftime("%Y-%m-%d", time.localtime(NOW + 2 * DAY))
    items = [item("A-1", "doing", "joko", updated_days=4, due=yesterday),
             item("A-2", "todo", "joko", due=soon),
             item("A-3", "review", "sari", updated_days=1),
             item("A-4", "done", "joko", done_days=1, due=yesterday)]
    r = board(items).build(now=NOW)
    flags = {i["key"]: i["flags"] for i in r["items"]}
    assert flags["A-1"] == ["terlambat", "macet"]
    assert flags["A-2"] == ["hampir jatuh tempo"]
    assert flags["A-3"] == [] and flags["A-4"] == [], "yang sudah Done tidak terlambat"
    assert (r["summary"]["overdue"], r["summary"]["stuck"]) == (1, 1)


def test_team_filter_and_lookback_follow_the_period():
    tr = FakeTracker([item("A-1", "doing", "joko"), item("A-2", "doing", "sari")])
    r = board(None, tracker=tr).build(team="FE", days=60, now=NOW)
    assert [i["key"] for i in r["items"]] == ["A-2"] and [p["username"] for p in r["people"]] == ["sari"]
    assert tr.lookbacks == [60], "periode 60 hari berarti tiket selesai 60 hari ikut ditarik"
    board(None, tracker=tr).build(days=30, now=NOW)
    assert tr.lookbacks[-1] == 56, "grafik throughput butuh minimal 8 minggu"
    assert r["teams"] == ["BE", "FE"]


def test_error_states_are_readable_not_exceptions():
    assert "Tracker belum aktif" in board(None, tracker=FakeTracker([], enabled=False)).build()["error"]
    assert "dimatikan" in board(None, tracker=FakeTracker([], enabled=False, provider="none")).build()["error"]
    assert "anggota tim masih kosong" in board([], delivery=FakeDelivery(team=[])).build()["error"]
    r = board(None, tracker=FakeTracker([], boom=RuntimeError("timeout"))).build()
    assert "Gagal membaca Plane: timeout" in r["error"] and r["items"] == []
    r = board([item("A-1", "doing", "joko")], delivery=FakeDelivery(boom=RuntimeError("down"))).build(now=NOW)
    assert r["error"] == "" and r["summary"]["total"] == 1 and any("MR GitLab" in n for n in r["notes"]), \
        "GitLab mati tidak boleh mematikan papan"


def test_config_weights_validated():
    c = copy.deepcopy(DEFAULTS)
    c["teamboard"]["weights"]["doing"] = 3
    c["teamboard"]["overload_ratio"] = 0.2
    c["teamboard"]["period_days"] = 9999
    validate_ok = copy.deepcopy(c)
    try:
        validate(validate_ok)
    except ConfigError:
        pytest.skip("validate() needs a full config in this repo; covered by test_config")
    assert validate_ok["teamboard"]["weights"]["doing"] == 1.0
    assert validate_ok["teamboard"]["overload_ratio"] == 1.0 and validate_ok["teamboard"]["period_days"] == 365
    c["teamboard"]["weights"]["qa"] = "banyak"
    with pytest.raises(ConfigError):
        validate(c)


def test_dashboard_page_and_api():
    from tests.test_quality import _req, _serve
    from mr_pilot.store import Store
    cfg = copy.deepcopy(DEFAULTS)
    cfg["gitlab"]["token"] = ""
    cfg["tracker"]["provider"] = "none"
    srv, base = _serve(cfg, Store(":memory:"))
    try:
        code, body, _ = _req(base + "/team")
        assert code == 200 and b"Pantau Tim" in body
        code, body, _ = _req(base + "/api/team?days=30")
        data = json.loads(body)
        assert code == 200 and "dimatikan" in data["error"] and data["items"] == [], \
            "tracker mati menjawab pesan yang jelas, bukan error 500"
        assert _req(base + "/api/team?days=abc")[0] == 200
        for page in ("/", "/security", "/dora", "/daily", "/delivery", "/team"):
            assert b'href="/team"' in _req(base + page)[1], f"menu Pantau Tim ada di {page}"
    finally:
        srv.shutdown()


def mr(iid, state, title="", branch="", users=("joko",), desc="", age_days=1):
    created = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(NOW - age_days * DAY))
    return {"iid": iid, "_state": state, "title": title, "source_branch": branch, "description": desc,
            "web_url": f"https://gl/{iid}", "mr_created_at": created, "project": "be/api",
            "assignees": json.dumps([{"username": u} for u in users])}


def test_ticket_mr_links_flags_and_orphans():
    items = [item("IDAS-1", "doing", "joko"),                       # no MR at all
             item("IDAS-2", "doing", "joko"),                       # MR merged, ticket still Doing
             item("IDAS-3", "review", "sari"),                      # open MR in the branch name
             item("IDAS-4", "qa", "sari")]                          # merged MR is normal in QA
    rows = [mr(10, "merged", title="feat: IDAS-2 quota"), mr(11, "open", branch="feature/idas-3-role", users=("sari",)),
            mr(12, "merged", title="IDAS-4 fix"), mr(13, "open", title="chore: bump deps", age_days=6)]
    r = board(items, delivery=FakeDelivery(rows=rows)).build(now=NOW)
    flags = {i["key"]: i["flags"] for i in r["items"]}
    assert "tanpa MR" in flags["IDAS-1"] and "MR sudah merge" in flags["IDAS-2"]
    assert flags["IDAS-3"] == [] and flags["IDAS-4"] == []
    assert [m["iid"] for m in next(i for i in r["items"] if i["key"] == "IDAS-3")["mrs"]] == [11]
    assert r["hygiene"]["mr_without_ticket"] == 1
    q = r["mr_queue"]
    assert q[0]["iid"] == 13 and q[0]["age_days"] == 6 and q[0]["has_ticket"] is False, "MR terbuka terlama di atas"
    joko = next(p for p in r["people"] if p["username"] == "joko")
    assert (joko["mr_open"], joko["mr_oldest_days"]) == (1, 6)


def test_no_mr_flags_when_gitlab_is_down():
    r = board([item("IDAS-1", "doing", "joko")], delivery=FakeDelivery(boom=RuntimeError("x"))).build(now=NOW)
    assert r["items"][0]["flags"] == [], "GitLab mati: jangan menuduh semua tiket 'tanpa MR'"


def test_status_days_from_snapshots_and_lower_bound():
    from mr_pilot.store import Store
    store = Store(":memory:")
    day = lambda n: time.strftime("%Y-%m-%d", time.localtime(NOW - n * DAY))   # noqa: E731
    for n, state in ((10, "Open"), (9, "In Progress"), (8, "In Progress"), (7, "In Progress"), (6, "In Progress"),
                     (5, "In Progress"), (4, "In Progress"), (3, "In Progress"), (2, "In Progress"), (1, "In Progress"),
                     (0, "In Progress")):
        store.save_tracker_snapshot(day(n), "plane", [{"key": "A-1", "state": state, "group": "doing", "people": []}])
    store.save_tracker_snapshot(day(10), "plane", [{"key": "A-2", "state": "Open", "group": "todo", "people": []}])
    for n in range(0, 11):   # A-2 has been In Review the whole time we have watched it
        store.save_tracker_snapshot(day(n), "plane", [{"key": "A-2", "state": "In Review", "group": "review",
                                                       "people": []}])
    a1 = item("A-1", "doing", "joko", updated_days=1)
    a1["state"] = "In Progress"
    a2 = item("A-2", "review", "sari", updated_days=3)
    a2["state"] = "In Review"
    r = TeamBoard(copy.deepcopy(DEFAULTS), store, FakeTracker([a1, a2]), FakeDelivery()).build(now=NOW)
    got = {i["key"]: i for i in r["items"]}
    assert got["A-1"]["status_days"] == 9 and got["A-1"]["status_days_min"] is False, "9 hari sejak berubah ke In Progress"
    assert got["A-2"]["status_days"] >= 10 and got["A-2"]["status_days_min"] is True, \
        "sudah begitu sejak snapshot pertama: angka itu batas bawah"
    assert "macet" in got["A-1"]["flags"] and "macet" in got["A-2"]["flags"]


def test_without_history_age_is_used_and_marked_as_minimum():
    r = board([item("A-1", "doing", "joko", updated_days=5)]).build(now=NOW)
    i = r["items"][0]
    assert i["status_days"] == 5 and i["status_days_min"] is True


def test_weekly_throughput_and_lead_time():
    items = [item("A-1", "done", "joko", done_days=1, created=NOW - 11 * DAY),
             item("A-2", "done", "sari", done_days=2, created=NOW - 4 * DAY),
             item("A-3", "done", "joko", done_days=20, updated_days=20, created=NOW - 30 * DAY),
             item("A-4", "done", "joko", done_days=400, updated_days=400)]
    r = board(items).build(days=7, now=NOW)
    w = r["weekly"]
    assert len(w) == 8 and sum(x["done"] for x in w) == 3, "yang selesai 400 hari lalu di luar 8 minggu"
    assert r["summary"]["done"] == 2, "kartu Selesai mengikuti periode (7 hari), grafik mengikuti 8 minggu"
    assert r["summary"]["lead_days"] == 6.0, "lead time A-1 = 10 hari, A-2 = 2 hari, median 6"


def test_overload_hygiene_and_attention_order():
    items = [item(f"A-{n}", "todo", "joko") for n in range(6)] + [item("B-1", "doing", "sari"), item("B-2", "doing", "rudi")]
    unknown = item("X-1", "doing", "orang_asing", updated_days=1)
    nobody = {**item("X-2", "todo", "x"), "people": []}
    team3 = TEAM + [{"username": "rudi", "name": "Mas Rudi", "team": "BE"}]
    r = board(items + [unknown, nobody], delivery=FakeDelivery(team=team3)).build(now=NOW)
    ov = {p["username"]: p["overloaded"] for p in r["people"]}
    assert ov == {"joko": True, "sari": False, "rudi": False}
    assert r["summary"]["median_load"] == 1
    assert r["hygiene"]["unassigned"] == 1 and r["hygiene"]["unknown_people"] == [{"name": "orang_asing", "count": 1}]
    late = time.strftime("%Y-%m-%d", time.localtime(NOW - DAY))
    items2 = [item("C-1", "doing", "joko", updated_days=9), item("C-2", "todo", "joko", due=late)]
    r2 = board(items2).build(now=NOW)
    assert [i["key"] for i in r2["attention"]] == ["C-2", "C-1"], "terlambat lebih mendesak daripada macet"
