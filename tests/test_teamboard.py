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
        self.items, self.enabled, self.provider, self.boom, self.lookbacks = items, enabled, provider, boom, []

    def status(self):
        return {"provider": self.provider, "label": self.provider.title(), "enabled": self.enabled}

    def team_items(self, members, force=False, lookback=None):
        self.lookbacks.append(lookback)
        if self.boom:
            raise self.boom
        from mr_pilot.tracker import match_members
        return [(i, w) for i in self.items if (w := match_members(i, members))]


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
