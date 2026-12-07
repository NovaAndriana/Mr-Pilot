"""Halaman Sprint: hitungan waktu, pace, burndown, risiko, cache, dan halaman/API di dashboard. Plane dipalsukan."""
import copy
import json
import os
import sys
import time
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from mr_pilot.config import DEFAULTS  # noqa: E402
from mr_pilot.sprint import SprintBoard, brief, burndown, pace, sprint_view, timeline, workdays  # noqa: E402
from mr_pilot.store import Store  # noqa: E402
from mr_pilot.tracker import Tracker  # noqa: E402
from tests.test_cycles import Session, plane_cfg, routes  # noqa: E402

NOON = time.mktime((2026, 12, 9, 12, 0, 0, 0, 0, -1))      # rabu 9 Des 2026, hari ke-3 sprint 60
W = {"todo": 0, "doing": 0.5, "review": 0.8, "qa": 0.9, "done": 1}


def test_workdays_and_timeline_for_sprint_60():
    assert workdays(date(2026, 12, 7), date(2026, 12, 18)) == 10
    assert workdays(date(2026, 12, 12), date(2026, 12, 13)) == 0, "akhir pekan"
    assert workdays(date(2026, 12, 18), date(2026, 12, 7)) == 0
    t = timeline("2026-12-07", "2026-12-18", "2026-12-09")
    assert (t["days"], t["work_days"], t["work_elapsed"], t["work_left"], t["expected_pct"]) == (12, 10, 3, 7, 30)
    assert timeline("2026-12-07", "2026-12-18", "2026-12-06")["work_elapsed"] == 0, "belum mulai"
    assert timeline("2026-12-07", "2026-12-18", "2026-12-30")["work_left"] == 0, "sudah lewat"
    assert timeline("", "2026-12-18", "2026-12-09")["work_days"] == 0, "tanggal kosong tidak error"


def test_pace_thresholds():
    assert pace(20, 30, "current") == "sesuai"             # selisih 10 masih wajar
    assert pace(10, 30, "current") == "agak tertinggal"    # selisih 20
    assert pace(0, 50, "current") == "tertinggal"          # selisih 50
    assert pace(0, 50, "upcoming") == "" and pace(0, 50, "completed") == ""


def test_burndown_does_not_invent_missing_days():
    c = {"start": "2026-12-07", "end": "2026-12-18"}
    hist = [{"day": "2026-12-07", "total": 10, "done": 0, "cancelled": 0},
            {"day": "2026-12-08", "total": 10, "done": 2, "cancelled": 0}]
    rows = burndown(c, hist, 7, "2026-12-09")
    assert len(rows) == 12 and rows[0]["ideal"] == 9 and rows[-1]["ideal"] == 0
    assert rows[0]["remaining"] == 10 and rows[1]["remaining"] == 8
    assert rows[2]["remaining"] == 7, "hari ini memakai data langsung"
    assert rows[3]["remaining"] is None, "hari tanpa snapshot dikosongkan"
    assert burndown({"start": "", "end": ""}, [], None, "2026-12-09") == []
    assert burndown(c, [], None, "2026-12-09")[0]["ideal"] is None, "tanpa data tidak ada garis ideal"


def it(key, group, people=("joko",), due="", est=None):
    return {"key": key, "title": key, "state": group, "group": group, "people": list(people), "url": "https://x/" + key,
            "due": due, "priority": "", "estimate": est, "updated": 0, "done_at": None, "project": "AkuSign"}


def cyc(**over):
    return {"id": "c60", "name": "Sprint 60", "project": "AkuSign", "identifier": "IDAS", "start": "2026-12-07",
            "end": "2026-12-18", "status": "current", "timezone": "", "api_status": "", "counts": None, **over}


def test_sprint_view_numbers_flags_and_people():
    items = [it("IDAS-1", "done", est=2), it("IDAS-2", "doing", due="2026-12-08", est=3), it("IDAS-3", "todo", people=()),
             it("IDAS-4", "review", due="2026-12-30"), it("IDAS-5", "cancelled")]
    s = sprint_view(cyc(), items, [], {}, "2026-12-14", W)          # hari ke-6 dari 10 -> rencana 60%
    assert s["counts"]["cancelled"] == 1 and s["scope"] == 4, "cancelled tidak masuk cakupan"
    assert s["progress_simple"] == 25 and s["progress"] == round((0 + 0.5 + 0.8 + 1) / 4 * 100)
    assert s["timeline"]["expected_pct"] == 60 and s["pace"] == "tertinggal" and s["gap"] == 35
    flags = {a["key"]: a["flags"] for a in s["attention"]}
    assert flags["IDAS-2"] == ["terlambat"]
    assert set(flags["IDAS-3"]) == {"tanpa assignee", "belum dimulai"}
    assert flags["IDAS-4"] == ["jatuh tempo setelah sprint"] and "IDAS-1" not in flags and "IDAS-5" not in flags
    assert s["attention"][0]["key"] == "IDAS-2", "yang terlambat paling atas"
    assert s["estimate"] == {"items": 2, "total": 5.0, "done": 2.0}
    names = {p["name"]: p for p in s["people"]}
    assert names["Tanpa assignee"]["total"] == 1 and names["joko"]["total"] == 3 and names["joko"]["overdue"] == 1
    assert all(r["key"] != "IDAS-5" or r["group"] == "cancelled" for r in s["items"])


def test_scope_added_is_measured_from_first_membership_snapshot():
    items = [it("A", "todo"), it("B", "todo"), it("C", "todo")]
    s = sprint_view(cyc(), items, [], {"2026-12-07": {"A": ("todo", None), "B": ("todo", None)}}, "2026-12-09", W)
    assert s["added"] == {"since": "2026-12-07", "count": 1}
    assert sprint_view(cyc(), items, [], {}, "2026-12-09", W)["added"] is None


def test_count_mismatch_is_reported():
    s = sprint_view(cyc(counts={"total": 9, "done": 0, "cancelled": 0, "started": 0, "unstarted": 0, "backlog": 0}),
                    [it("A", "todo")], [], {}, "2026-12-09", W)
    assert s["notes"] and "9" in s["notes"][0]


def test_brief_uses_stored_final_when_api_has_no_counts():
    h = [{"day": "2026-12-04", "total": 10, "done": 8, "cancelled": 1, "started": 0, "unstarted": 1, "backlog": 0}]
    b = brief(cyc(status="completed"), h)
    assert b["scope"] == 9 and b["done_pct"] == 89
    assert brief(cyc(status="completed"), [])["done_pct"] is None


def board(session=None, cfg=None, store=None):
    cfg = cfg or plane_cfg()
    store = store or Store(":memory:")
    return SprintBoard(cfg, store, Tracker(cfg, store, session or Session(routes()))), store


def test_board_reads_running_sprint_and_neighbours():
    b, _ = board()
    r = b.build(NOON)
    assert r["error"] == "" and r["today"] == "2026-12-09"
    p = r["projects"][0]
    assert [s["name"] for s in p["current"]] == ["Sprint 60"], "status dari tanggal, bukan label Plane"
    s = p["current"][0]
    assert s["scope"] == 3 and s["counts"]["done"] == 1 and s["timeline"]["work_elapsed"] == 3
    assert [c["name"] for c in p["upcoming"]] == ["Sprint 61"] and [c["name"] for c in p["recent"]] == ["Sprint 59"]
    assert p["recent"][0]["done_pct"] == 89


def test_board_caches_and_protects_the_rate_limit():
    ses = Session(routes())
    b, _ = board(ses)
    b.build(NOON)
    n = len(ses.calls)
    b.build(NOON + 10)
    assert len(ses.calls) == n, "dalam 5 menit tidak membaca Plane lagi"
    b.build(NOON + 10, force=True)
    assert len(ses.calls) == n, "tombol muat ulang tidak boleh melewati batas 30 detik"
    b.build(NOON + 40, force=True)
    assert len(ses.calls) > n, "setelah 30 detik muat ulang benar-benar membaca ulang"


def test_board_messages_when_not_usable():
    cfg = plane_cfg()
    cfg["tracker"]["provider"] = "jira"
    r, _ = board(cfg=cfg)
    assert "Plane" in r.build(NOON)["error"]
    cfg = copy.deepcopy(DEFAULTS)
    cfg["tracker"]["provider"] = "plane"
    assert "belum lengkap" in board(cfg=cfg)[0].build(NOON)["error"]
    cfg = plane_cfg()
    cfg["tracker"]["plane"]["cycles"]["enabled"] = False
    assert "dimatikan" in board(cfg=cfg)[0].build(NOON)["error"]


def test_failed_project_does_not_hide_the_others():
    from tests.test_cycles import Resp
    ses = Session(routes(**{"/projects/": {"results": [{"id": "p1", "name": "AkuSign", "identifier": "IDAS"},
                                                       {"id": "p2", "name": "OPS", "identifier": "OPS"}]},
                            "/projects/p2/cycles/": Resp({}, 403)}))
    r = board(ses)[0].build(NOON)
    assert r["projects"] and r["projects"][0]["current"][0]["name"] == "Sprint 60"
    assert any("OPS" in n for n in r["notes"]), "kegagalan OPS muncul sebagai catatan, bukan mematikan halaman"


def test_dashboard_page_and_api():
    from tests.test_quality import _req, _serve
    cfg = copy.deepcopy(DEFAULTS)
    cfg["gitlab"]["token"] = ""
    cfg["tracker"]["provider"] = "none"
    srv, base = _serve(cfg, Store(":memory:"))
    try:
        code, body, _ = _req(base + "/sprint")
        assert code == 200 and b"Sprint" in body and b"/api/sprint" in body
        code, body, _ = _req(base + "/api/sprint")
        assert code == 200 and "Plane" in json.loads(body)["error"], "tracker mati menjawab pesan jelas, bukan 500"
        for page in ("/", "/security", "/dora", "/daily", "/delivery", "/team", "/sprint"):
            assert b'href="/sprint"' in _req(base + page)[1], f"menu Sprint ada di {page}"
    finally:
        srv.shutdown()


def test_snapshot_feeds_burndown_over_days():
    ses = Session(routes())
    b, store = board(ses)
    cy = b.tracker.cycles(today="2026-12-08")
    cy.snapshot(store)
    r = board(Session(routes()), store=store)[0].build(NOON)
    s = r["projects"][0]["current"][0]
    assert s["snapshots"] == 1 and any(x["remaining"] is not None for x in s["burndown"])


def test_people_from_plane_are_dicts_and_become_names():
    pj = {"id": "u1", "username": "joko", "name": "Joko S", "email": "j@x"}
    s = sprint_view(cyc(), [{**it("A", "doing"), "people": [pj]}, {**it("B", "todo"), "people": [{"username": "sari"}]}],
                    [], {}, "2026-12-09", W)
    assert {p["name"] for p in s["people"]} == {"Joko S", "sari"}
    assert s["items"][0]["people"] == ["Joko S"], "halaman menerima daftar nama, bukan objek"


# ------------------------------------------------------------------ fase 3: peta sprint untuk halaman lain
def test_sprint_map_current_live_and_recent_from_store():
    ses = Session(routes())
    b, store = board(ses)
    # snapshot terakhir sprint 59 (sudah selesai) di database, tanpa membaca Plane lagi
    store.save_cycle_snapshot("2026-12-04", {"project_id": "p1", "id": "c59", "name": "Sprint 59", "start": "2026-11-23",
                                              "end": "2026-12-04", "status": "completed", "final": True,
                                              "counts": {"total": 2, "done": 2, "cancelled": 0, "started": 0,
                                                         "unstarted": 0, "backlog": 0}},
                              [{"key": "IDAS-90", "group": "done"}, {"key": "IDAS-1", "group": "done"}])
    m = b.sprint_map(NOON)
    assert m["enabled"] and [c["name"] for c in m["current"]] == ["Sprint 60"]
    assert m["map"]["IDAS-2"] == {"s": "Sprint 60", "st": "current"}
    assert m["map"]["IDAS-90"] == {"s": "Sprint 59", "st": "completed"}
    assert m["map"]["IDAS-1"]["st"] == "current", "tiket yang pindah memakai sprint yang berjalan"


def test_sprint_map_never_raises():
    cfg = plane_cfg()
    cfg["tracker"]["provider"] = "jira"
    m = board(cfg=cfg)[0].sprint_map(NOON)
    assert m["enabled"] is False and "Plane" in m["error"] and m["map"] == {}


def test_teamboard_sprint_mode_only_keeps_sprint_tickets_and_starts_at_sprint_start():
    from tests.test_teamboard import FakeDelivery, FakeTracker, item as titem
    from mr_pilot.teamboard import TeamBoard

    class Sprints:
        def sprint_map(self, now=None):
            return {"enabled": True, "error": "", "current": [{"name": "Sprint 60", "start": "2026-12-07", "end": "2026-12-18",
                                                                 "project": "AkuSign"}],
                    "map": {"A-1": {"s": "Sprint 60", "st": "current"}, "A-9": {"s": "Sprint 59", "st": "completed"}}}
    now = time.mktime((2026, 12, 9, 12, 0, 0, 0, 0, -1))
    items = [titem("A-1", "doing", "joko"), titem("A-2", "doing", "joko"), titem("A-9", "doing", "joko")]
    tr = FakeTracker(items)
    r = TeamBoard(copy.deepcopy(DEFAULTS), None, tr, FakeDelivery(), Sprints()).build(sprint=True, now=now)
    assert r["error"] == "" and {i["key"] for i in r["items"]} == {"A-1"}, "hanya tiket di sprint berjalan"
    assert r["items"][0]["sprint"] == "Sprint 60" and r["days"] == 3, "periode dimulai dari tanggal mulai sprint"
    assert r["sprint"] == {"names": ["Sprint 60"], "start": "2026-12-07", "end": "2026-12-18", "tickets": 1}
    # tanpa mode sprint tidak ada yang berubah
    r2 = TeamBoard(copy.deepcopy(DEFAULTS), None, FakeTracker(items), FakeDelivery(), Sprints()).build(now=now)
    assert len(r2["items"]) == 3 and r2["sprint"] is None


def test_teamboard_sprint_mode_messages():
    from tests.test_teamboard import FakeDelivery, FakeTracker
    from mr_pilot.teamboard import TeamBoard

    class Off:
        def sprint_map(self, now=None):
            return {"enabled": False, "error": "", "current": [], "map": {}}
    r = TeamBoard(copy.deepcopy(DEFAULTS), None, FakeTracker([]), FakeDelivery(), Off()).build(sprint=True)
    assert "sprint" in r["error"].lower() and r["items"] == []
    r = TeamBoard(copy.deepcopy(DEFAULTS), None, FakeTracker([]), FakeDelivery()).build(sprint=True)
    assert r["error"], "tanpa SprintBoard tetap pesan jelas, bukan error"


def test_dashboard_sprint_map_endpoint_and_team_sprint_param():
    from tests.test_quality import _req, _serve
    cfg = copy.deepcopy(DEFAULTS)
    cfg["gitlab"]["token"] = ""
    cfg["tracker"]["provider"] = "none"
    srv, base = _serve(cfg, Store(":memory:"))
    try:
        code, body, _ = _req(base + "/api/sprint/map")
        d = json.loads(body)
        assert code == 200 and d["enabled"] is False and d["map"] == {}
        code, body, _ = _req(base + "/api/team?sprint=1")
        assert code == 200 and json.loads(body)["error"]
        for page in ("/daily", "/delivery", "/team"):
            assert b"sprintMap" in _req(base + "/static/common.js")[1]
            assert _req(base + page)[0] == 200
    finally:
        srv.shutdown()
