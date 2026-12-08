"""Plane Modules dan Intake (hanya baca), ringkasan sprint untuk Telegram, dan perintah /sprint. Plane dipalsukan."""
import copy
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from mr_pilot.extras import PlaneExtras, module_status  # noqa: E402
from mr_pilot.sprint import SprintBoard, sprint_text  # noqa: E402
from mr_pilot.store import Store  # noqa: E402
from mr_pilot.tracker import Plane, Tracker  # noqa: E402
from tests.test_cycles import Resp, Session, plane_cfg, routes, work  # noqa: E402

NOON = time.mktime((2026, 12, 9, 12, 0, 0, 0, 0, -1))
PROJ = {"id": "p1", "name": "AkuSign", "identifier": "IDAS"}
BASE = "/projects/p1"
DETAIL = {"total_issues": 12, "completed_issues": 5, "cancelled_issues": 2, "started_issues": 4,
          "unstarted_issues": 1, "backlog_issues": 0}


def mod(i, name, status, target="2026-12-31", **extra):
    return {"id": i, "name": name, "start_date": "2026-11-01", "target_date": target, "status": status, **extra}


def mod_routes(**over):
    r = {
        BASE + "/modules/": {"results": [
            mod("m1", "E-Meterai v2", "in_progress", "2026-12-31"),         # contoh list: garis bawah
            mod("m2", "Migrasi lama", "in-progress", "2026-11-30"),          # lewat target
            mod("m3", "Selesai", "completed"), mod("m4", "Batal", "cancelled"),
            mod("m5", "Tanpa tanggal", "planned", None)]},
        BASE + "/modules/m1/": {**mod("m1", "E-Meterai v2", "in-progress"), **DETAIL},
        BASE + "/modules/m2/": {**mod("m2", "Migrasi lama", "in-progress"), "total_issues": 4, "completed_issues": 1,
                                "cancelled_issues": 0, "started_issues": 1, "unstarted_issues": 2, "backlog_issues": 0},
        BASE + "/modules/m5/": {**mod("m5", "Tanpa tanggal", "planned", None), "total_issues": 0, "completed_issues": 0,
                                "cancelled_issues": 0, "started_issues": 0, "unstarted_issues": 0, "backlog_issues": 0},
        BASE + "/intake-issues/": {"results": [{"id": "i1", "status": 0, "issue": {"name": "a"}},
                                                {"id": "i2", "status": -2, "issue": {"name": "b"}},
                                                {"id": "i3", "status": 0, "issue": {"name": "c"}}]},
    }
    r.update(over)
    return r


def ex(session, today="2026-12-09"):
    return PlaneExtras(Plane(plane_cfg()["tracker"]["plane"], session), today=today)


def test_module_status_accepts_underscore_and_dash():
    assert module_status("in_progress") == module_status("In-Progress") == "in-progress" and module_status(None) == ""


def test_modules_progress_from_detail_and_closed_ones_are_not_fetched():
    ses = Session(mod_routes())
    active, closed, total = ex(ses).modules(PROJ)
    assert (len(active), closed, total) == (3, 2, 5)
    assert [m["name"] for m in active] == ["Migrasi lama", "E-Meterai v2", "Tanpa tanggal"], \
        "yang lewat target dulu, lalu target terdekat, tanpa tanggal terakhir"
    by = {m["id"]: m for m in active}
    assert by["m2"]["overdue"] and not by["m1"]["overdue"] and not by["m5"]["overdue"]
    assert by["m1"]["scope"] == 10 and by["m1"]["done_pct"] == 50, "Cancelled tidak dihitung"
    assert by["m5"]["scope"] == 0 and by["m5"]["done_pct"] == 0, "module kosong tidak membagi nol"
    assert ses.n("/modules/m3/") == 0 and ses.n("/modules/m4/") == 0, "module selesai tidak dibaca detailnya"


def test_modules_use_counts_from_the_list_when_present_and_respect_the_limit():
    rows = [mod(f"x{i}", f"M{i}", "planned", f"2026-12-{10 + i}") for i in range(4)]
    rows[0].update(DETAIL)
    ses = Session({BASE + "/modules/": {"results": rows},
                   **{BASE + f"/modules/x{i}/": {**DETAIL} for i in range(4)}})
    active, _, _ = ex(ses).modules(PROJ, limit=2)
    assert ses.n("/modules/x0/") == 0, "hitungan sudah ada di daftar: tidak perlu detail"
    assert ses.n("/modules/x1/") == 1 and ses.n("/modules/x2/") == 0 and ses.n("/modules/x3/") == 0
    assert [m["counts"] is None for m in active] == [False, False, True, True], "di atas batas: kosong, tidak ditebak"


def test_intake_tries_both_paths_remembers_and_keeps_raw_status():
    ses = Session({BASE + "/intake-issues/": Resp({}, 404),
                   BASE + "/inbox-issues/": {"results": [{"status": 0}, {"status": -2}, {"status": 0}, {"id": "x"}]}})
    e = ex(ses)
    r = e.intake(PROJ)
    assert r["path"] == "inbox-issues" and r["count"] == 4 and r["by_status"] == {"-": 1, "-2": 1, "0": 2}
    n = ses.n("/intake-issues/")
    e.intake(PROJ)
    assert ses.n("/intake-issues/") == n, "path yang berhasil diingat"
    r = ex(Session(mod_routes())).intake(PROJ)
    assert r["path"] == "intake-issues" and r["by_status"] == {"-2": 1, "0": 2}


def test_intake_errors_are_not_swallowed_silently():
    from mr_pilot.tracker import TrackerError
    import pytest
    with pytest.raises(TrackerError):
        ex(Session({BASE + "/intake-issues/": Resp({}, 403)})).intake(PROJ)
    with pytest.raises(TrackerError):
        ex(Session({BASE + "/intake-issues/": Resp({}, 404), BASE + "/inbox-issues/": Resp({}, 404)})).intake(PROJ)


def test_probe_reports_real_shapes():
    out = ex(Session({"/projects/": {"results": [PROJ]}, **mod_routes()})).probe()
    text = " | ".join(f"{lv}:{info}" for lv, _, info in out)
    assert "5 module (2 selesai/dibatalkan)" in text and "in-progress 2" in text
    assert "path 'intake-issues'" in text and "kode status mentah: -2 1, 0 2" in text
    assert all(lv == "ok" for lv, _, _ in out)


def board(session):
    cfg = plane_cfg()
    store = Store(":memory:")
    return SprintBoard(cfg, store, Tracker(cfg, store, session)), store


def test_board_extras_isolate_failures_and_cache():
    ses = Session({"/projects/": {"results": [PROJ]}, **mod_routes(**{BASE + "/modules/": Resp({}, 500)})})
    b, _ = board(ses)
    r = b.extras(NOON)
    p = r["projects"][0]
    assert r["error"] == "" and p["modules"] == [] and any("Module AkuSign" in e for e in p["errors"])
    assert p["intake"]["count"] == 3, "module gagal tidak mematikan intake"
    n = len(ses.calls)
    b.extras(NOON + 5)
    b.extras(NOON + 5, force=True)
    assert len(ses.calls) == n, "cache 5 menit dan muat ulang paksa dibatasi 30 detik"


def test_board_extras_skip_project_without_access():
    ses = Session({"/projects/": {"results": [PROJ]}, **mod_routes(**{BASE + "/modules/": Resp({}, 403)})})
    r = board(ses)[0].extras(NOON)
    assert r["projects"] == [] and any("dilewati" in n for n in r["notes"]) and r["error"] == ""


def test_board_extras_messages():
    cfg = plane_cfg()
    cfg["tracker"]["provider"] = "jira"
    store = Store(":memory:")
    assert "Plane" in SprintBoard(cfg, store, Tracker(cfg, store, Session({}))).extras(NOON)["error"]
    r = board(Session({"/projects/": {"results": [PROJ]}, **mod_routes()}))[0].extras(NOON)
    assert r["projects"][0]["modules_total"] == 5 and r["projects"][0]["modules_unread"] == 0


# ------------------------------------------------------------------ Telegram
def full_board():
    r = routes()
    r["/projects/p1/cycles/c60/cycle-issues/"] = {"results": [
        work(1, "A", "completed", "Done"), work(2, "B <i>x</i> & y"), work(3, "C", "unstarted", "Todo")]}
    r["/projects/p1/cycles/c60/cycle-issues/"]["results"][1]["target_date"] = "2026-12-05"
    return board(Session(r))[0]


def test_sprint_text_has_the_same_numbers_as_the_page_and_escapes_html():
    b = full_board()
    data = b.build(NOON)
    t = sprint_text(data, url="https://mr.example/sprint")
    s = data["projects"][0]["current"][0]
    assert "Sprint 60" in t and "7 Des s/d 18 Des" in t and f"Selesai {s['counts']['done']} dari {s['scope']}" in t
    assert f"hari kerja {s['timeline']['work_elapsed']} dari {s['timeline']['work_days']}" in t
    assert "IDAS-2" in t and "terlambat" in t and "Berikutnya: Sprint 61 (21 Des s/d 1 Jan)" in t
    assert t.rstrip().endswith("Detail: https://mr.example/sprint")
    assert "B &lt;i&gt;x&lt;/i&gt; &amp; y" in t and "<i>x</i>" not in t, "judul tiket di-escape untuk Telegram HTML"
    bad = sprint_text({"error": "x <y>"}, "")
    assert "x &lt;y&gt;" in bad and "<y>" not in bad


def test_sprint_text_when_no_sprint_is_running():
    b = full_board()
    data = b.build(NOON)
    data["projects"][0]["current"] = []
    assert "Tidak ada sprint yang berjalan" in sprint_text(data)


def test_telegram_sprint_command_and_help():
    from tests.test_flow import make_app
    app, gl, tg = make_app()
    app._sprintboard = full_board()
    n = len(tg.sent)
    app.on_message({"from": {"id": 42}, "text": "/sprint"})
    sent = " ".join(t for _, t, _ in tg.sent[n:])
    assert "Sprint 60" in sent and "Selesai" in sent
    app.on_message({"from": {"id": 42}, "text": "/help"})
    assert "/sprint" in tg.sent[-1][1]
    app.on_message({"from": {"id": 99}, "text": "/sprint"})        # bukan pengguna yang diizinkan
    assert len(tg.sent) == n + 2


def test_telegram_sprint_command_failure_is_reported_not_raised():
    from tests.test_flow import make_app
    app, _, tg = make_app()

    class Boom:
        def build(self):
            raise RuntimeError("plane mati")
    app._sprintboard = Boom()
    app.on_message({"from": {"id": 42}, "text": "/sprint"})
    assert "Gagal membaca sprint" in tg.sent[-1][1] and "plane mati" in tg.sent[-1][1]


def test_dashboard_extras_endpoint():
    import json
    from mr_pilot.config import DEFAULTS
    from tests.test_quality import _req, _serve
    cfg = copy.deepcopy(DEFAULTS)
    cfg["gitlab"]["token"] = ""
    cfg["tracker"]["provider"] = "none"
    srv, base = _serve(cfg, Store(":memory:"))
    try:
        code, body, _ = _req(base + "/api/sprint/extras")
        assert code == 200 and "Plane" in json.loads(body)["error"]
        assert b"/api/sprint/extras" in _req(base + "/sprint")[1]
    finally:
        srv.shutdown()
