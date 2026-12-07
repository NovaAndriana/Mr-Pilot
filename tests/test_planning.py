"""Sprint planning (hanya baca): jendela sprint berikutnya, kandidat, kapasitas, peringatan. Plane dipalsukan."""
import copy
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import pytest  # noqa: E402

from mr_pilot.config import DEFAULTS, ConfigError, validate  # noqa: E402
from mr_pilot.planning import Planner, candidate_key, capacity, next_window, row  # noqa: E402
from mr_pilot.sprint import SprintBoard  # noqa: E402
from mr_pilot.store import Store  # noqa: E402
from mr_pilot.tracker import Tracker  # noqa: E402
from tests.test_cycles import Session, plane_cfg, routes, work  # noqa: E402

NOON = time.mktime((2026, 12, 9, 12, 0, 0, 0, 0, -1))
BASE = "/projects/p1"


def who(w, *names):
    w["assignees"] = [{"id": n, "display_name": n} for n in names]
    return w


def backlog_row(seq, name, prio="none", due=None, state=("unstarted", "Todo"), who_=("joko",)):
    w = who(work(seq, name, state[0], state[1]), *who_)
    w["priority"], w["target_date"] = prio, due
    return w


def plan_routes(**over):
    r = routes(**{
        BASE + "/cycles/c61/": {"id": "c61", "name": "Sprint 61", "start_date": "2026-12-21", "end_date": "2027-01-01",
                                "total_issues": 1},
        BASE + "/cycles/c61/cycle-issues/": {"results": [backlog_row(7, "Sudah direncanakan", who_=("sari",))]},
        BASE + "/cycles/c59/cycle-issues/": {"results": [
            who(work(80, "x", "completed", "Done"), "joko"), who(work(81, "y", "completed", "Done"), "joko"),
            who(work(82, "z", "completed", "Done"), "sari"), who(work(83, "w", "cancelled", "Cancelled"), "sari")]},
        BASE + "/work-items/": {"results": [
            work(1, "A", "completed", "Done"), work(2, "B"), work(3, "C", "unstarted", "Todo"),
            backlog_row(7, "Sudah direncanakan", who_=("sari",)),
            backlog_row(10, "Tanpa PIC tinggi", "high", None, who_=()),
            backlog_row(11, "Urgent jatuh tempo", "urgent", "2026-12-10"),
            backlog_row(12, "Rendah", "low", "2027-01-05"),
            backlog_row(13, "Sudah selesai lama", state=("completed", "Done"))]},
    })
    r.update(over)
    return r


def board(session=None, cfg=None, store=None):
    cfg = cfg or plane_cfg()
    store = store or Store(":memory:")
    tr = Tracker(cfg, store, session or Session(plane_routes_default()))
    sb = SprintBoard(cfg, store, tr)
    return Planner(cfg, store, tr, sb), store


def plane_routes_default():
    return plan_routes()


def proj(res, i=0):
    return res["projects"][i]


# ------------------------------------------------------------------ fungsi murni
def test_next_window_prefers_the_upcoming_cycle_and_estimates_otherwise():
    cur = {"start": "2026-12-07", "end": "2026-12-18"}
    w = next_window(cur, {"id": "c61", "name": "Sprint 61", "start": "2026-12-21", "end": "2027-01-01"})
    assert w["exists"] and not w["estimated"] and w["work_days"] == 10
    w = next_window(cur, None)
    assert (w["start"], w["end"], w["exists"], w["estimated"]) == ("2026-12-21", "2027-01-01", False, True), \
        "setelah Jumat 18 Des -> Senin 21 Des, panjang sama (12 hari kalender)"
    sat = next_window({"start": "2026-12-05", "end": "2026-12-12"}, None)      # berakhir Sabtu -> mulai Senin
    assert sat["start"] == "2026-12-14"
    assert next_window(None, None) is None and next_window({"start": "", "end": ""}, None) is None


def test_row_warnings_only_from_real_data():
    win = {"start": "2026-12-21"}
    base = {"key": "A-1", "title": "t", "people": [], "estimate": None, "due": "", "group": "todo"}
    assert row(base, win, 0)["warnings"] == ["tanpa PIC", "tanpa estimasi"]
    ok = {**base, "people": [{"name": "joko"}], "estimate": 3.0, "due": "2026-12-30"}
    assert row(ok, win, 0)["warnings"] == []
    assert row({**ok, "estimate": 9.0}, win, 8)["warnings"] == ["terlalu besar"]
    assert row({**ok, "estimate": 9.0}, win, 0)["warnings"] == [], "tanpa max_estimate tidak ada penilaian ukuran"
    assert row({**ok, "due": "2026-12-10"}, win, 0)["warnings"] == ["jatuh tempo sebelum sprint"]
    assert row(ok, None, 0)["due"] == "2026-12-30"


def test_candidate_order_priority_then_due_then_oldest():
    items = [{"key": "L", "priority": "low", "due": "2026-12-01", "updated": 1},
             {"key": "N", "priority": "", "due": "", "updated": 1},
             {"key": "H2", "priority": "high", "due": "", "updated": 5},
             {"key": "H1", "priority": "high", "due": "2026-12-20", "updated": 9},
             {"key": "U", "priority": "urgent", "due": "", "updated": 9},
             {"key": "H3", "priority": "high", "due": "", "updated": 2}]
    assert [i["key"] for i in sorted(items, key=candidate_key)] == ["U", "H1", "H3", "H2", "L", "N"]


def test_capacity_manual_beats_history_and_days_off_are_proportional():
    cap = capacity({"joko", "sari", "budi"}, {"joko": 9, "sari": 6}, 3, {"Sari": 8}, {"joko": 2}, 10)
    by = {c["name"]: c for c in cap}
    assert by["joko"]["velocity"] == 3.0 and by["joko"]["capacity"] == 2.4 and by["joko"]["source"] == "riwayat"
    assert by["sari"]["capacity"] == 8 and by["sari"]["source"] == "config", "nama di config tidak peka huruf besar"
    assert by["budi"]["capacity"] is None and by["budi"]["source"] == "", "tanpa dasar tidak ditebak"
    assert capacity({"a"}, {}, 0, {}, {}, 10)[0]["velocity"] is None


# ------------------------------------------------------------------ alur penuh dengan Plane palsu
def test_planner_builds_carry_planned_candidates_and_capacity():
    pl, _ = board()
    r = pl.build(NOON)
    assert r["error"] == "" and r["unit"] == "tiket"
    p = proj(r)
    assert p["window"]["name"] == "Sprint 61" and p["window"]["exists"] and p["current"]["name"] == "Sprint 60"
    assert [x["key"] for x in p["carry"]] == ["IDAS-2", "IDAS-3"], "yang Done tidak ikut"
    assert [x["key"] for x in p["planned"]] == ["IDAS-7"]
    assert [x["key"] for x in p["candidates"]] == ["IDAS-11", "IDAS-10", "IDAS-12"], \
        "urgent, lalu high, lalu low; tiket di sprint 60 / 61 dan yang sudah selesai tidak jadi kandidat"
    assert p["candidates_total"] == 3
    c11 = p["candidates"][0]
    assert c11["warnings"] == ["tanpa estimasi", "jatuh tempo sebelum sprint"]
    assert p["candidates"][1]["warnings"][0] == "tanpa PIC"
    cap = {c["name"]: c for c in p["capacity"]}
    assert p["velocity_cycles"] == 1 and cap["joko"]["velocity"] == 2.0 and cap["sari"]["velocity"] == 1.0, \
        "Cancelled tidak dihitung sebagai selesai"
    assert cap["joko"]["capacity"] == 2.0


def test_planner_without_upcoming_estimates_window_and_marks_it():
    ses = Session(plan_routes(**{BASE + "/cycles/": {"results": [
        {"id": "c60", "name": "Sprint 60", "start_date": "2026-12-07T00:00:00Z", "end_date": "2026-12-18T00:00:00Z",
         "status": "current", "timezone": "Asia/Jakarta"}]}}))
    p = proj(board(ses)[0].build(NOON))
    assert p["window"]["estimated"] and p["window"]["start"] == "2026-12-21" and p["planned"] == []
    assert p["velocity_cycles"] == 0 and all(c["capacity"] is None for c in p["capacity"]), "tanpa riwayat: tidak ditebak"


def test_planner_uses_manual_capacity_and_max_estimate_from_config():
    cfg = plane_cfg()
    cfg["tracker"]["plane"]["cycles"].update(capacity={"joko": 5}, days_off={"joko": 5}, max_estimate=4)
    validate_ok = copy.deepcopy(cfg)
    try:
        validate(validate_ok)
        cfg = validate_ok
    except ConfigError:
        pass
    pl, _ = board(cfg=cfg)
    p = proj(pl.build(NOON))
    joko = next(c for c in p["capacity"] if c["name"] == "joko")
    assert joko["source"] == "config" and joko["capacity"] == 2.5, "5 tiket x (10-5)/10 hari kerja"
    assert p["settings"]["max_estimate"] == 4


def test_planner_caches_and_rate_limit_floor():
    ses = Session(plan_routes())
    pl, _ = board(ses)
    pl.build(NOON)
    n = len(ses.calls)
    pl.build(NOON + 10)
    pl.build(NOON + 10, force=True)
    assert len(ses.calls) == n, "5 menit cache, dan muat ulang paksa dibatasi 30 detik"
    pl.build(NOON + 40, force=True)
    assert len(ses.calls) > n


def test_completed_sprint_items_are_read_once():
    ses = Session(plan_routes())
    pl, _ = board(ses)
    pl.build(NOON)
    before = ses.n("/cycles/c59/cycle-issues/")
    pl.build(NOON + 3600)                      # cache habis, sprint 59 tidak dibaca lagi
    assert before >= 1 and ses.n("/cycles/c59/cycle-issues/") == before


def test_planner_errors_are_clear():
    cfg = plane_cfg()
    cfg["tracker"]["provider"] = "jira"
    assert "Plane" in board(cfg=cfg)[0].build(NOON)["error"]
    # project tanpa sprint berjalan dan tanpa sprint berikutnya
    ses = Session(plan_routes(**{BASE + "/cycles/": {"results": []}}))
    p = proj(board(ses)[0].build(NOON))
    assert p["window"] is None and "Belum ada sprint" in p["message"]


def test_config_capacity_validation():
    c = copy.deepcopy(DEFAULTS)
    c["tracker"]["plane"]["cycles"] = {"capacity": {" Joko ": "6", "sari": 4.5}, "days_off": {"joko": 2}, "max_estimate": "8"}
    validate(c)
    pc = c["tracker"]["plane"]["cycles"]
    assert pc["capacity"] == {"Joko": 6, "sari": 4.5} and pc["days_off"] == {"joko": 2} and pc["max_estimate"] == 8.0
    for bad in ({"capacity": {"joko": "banyak"}}, {"days_off": {"joko": -1}}, {"max_estimate": "besar"}):
        c = copy.deepcopy(DEFAULTS)
        c["tracker"]["plane"]["cycles"] = bad
        with pytest.raises(ConfigError):
            validate(c)


def test_dashboard_planning_page_and_api():
    from tests.test_quality import _req, _serve
    cfg = copy.deepcopy(DEFAULTS)
    cfg["gitlab"]["token"] = ""
    cfg["tracker"]["provider"] = "none"
    srv, base = _serve(cfg, Store(":memory:"))
    try:
        code, body, _ = _req(base + "/planning")
        assert code == 200 and b"Planning" in body and b"/api/sprint/plan" in body
        code, body, _ = _req(base + "/api/sprint/plan")
        assert code == 200 and "Plane" in json.loads(body)["error"]
        for page in ("/", "/security", "/dora", "/daily", "/delivery", "/team", "/sprint", "/planning"):
            assert b'href="/planning"' in _req(base + page)[1], f"menu Planning ada di {page}"
    finally:
        srv.shutdown()
