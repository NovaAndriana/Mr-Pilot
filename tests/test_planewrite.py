"""Tulis ke Plane (fase 6): dimatikan secara default, pratinjau lalu terapkan, token sekali pakai, tidak memindahkan
tiket diam-diam, pembacaan ulang, penolakan 403/400/5xx, dan jejak audit. Plane dipalsukan dengan keadaan yang berubah."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import pytest  # noqa: E402
import requests  # noqa: E402

from mr_pilot.config import DEFAULTS, validate  # noqa: E402
from mr_pilot.planewrite import PlaneWrite, WriteRefused  # noqa: E402
from mr_pilot.store import Store  # noqa: E402
from mr_pilot.tracker import Tracker  # noqa: E402
from tests.test_cycles import PROJ, Resp, plane_cfg, work  # noqa: E402

BASE = "/projects/p1"


class FakePlane:
    """Plane kecil yang keadaannya berubah ketika ditulis. Tanggal cycle disimpan persis seperti dikirim."""

    def __init__(self):
        self.cycles = {"c60": ("Sprint 60", "2026-12-07", "2026-12-18"), "c61": ("Sprint 61", "2026-12-21", "2027-01-01")}
        self.rows = {w["id"]: w for w in [
            work(1, "A", "completed", "Done"), work(2, "B"), work(3, "C", "unstarted", "Todo"),
            work(7, "Sudah di sprint 61", "unstarted", "Todo"), work(10, "Backlog 10", "unstarted", "Todo"),
            work(11, "Backlog 11", "unstarted", "Todo"), work(13, "Selesai lama", "completed", "Done")]}
        self.members = {"c60": ["w1", "w2", "w3"], "c61": ["w7"]}
        self.posts, self.fail, self.store_days = [], None, None   # store_days: paksa tanggal yang "disimpan" Plane

    # -- gaya requests.Session
    def get(self, url, headers=None, params=None, timeout=None, verify=True):
        path = url.split("/api/v1/workspaces/idas", 1)[-1]
        if path == "/projects/":
            return Resp({"results": [PROJ]})
        if path == BASE + "/cycles/":
            return Resp({"results": [self._cyc(cid) for cid in self.cycles]})
        if path == BASE + "/work-items/":
            return Resp({"results": list(self.rows.values())})
        for cid in self.cycles:
            if path == f"{BASE}/cycles/{cid}/cycle-issues/":
                return Resp({"results": [self.rows[w] for w in self.members[cid]]})
            if path == f"{BASE}/cycles/{cid}/":
                return Resp(self._cyc(cid))
        return Resp({}, 404)

    def _cyc(self, cid):
        n, s, e = self.cycles[cid]
        return {"id": cid, "name": n, "start_date": s, "end_date": e, "timezone": "Asia/Jakarta", "total_issues": 0}

    def post(self, url, headers=None, json=None, timeout=None, verify=True):
        path = url.split("/api/v1/workspaces/idas", 1)[-1]
        self.posts.append((path, json))
        if isinstance(self.fail, Exception):
            raise self.fail
        if self.fail:
            return Resp(self.fail[1], self.fail[0])
        if path == BASE + "/cycles/":
            cid = f"c{62 + len(self.cycles) - 2}"
            day = self.store_days
            fix = lambda v: day or v[:10]
            self.cycles[cid] = (json["name"], fix(json["start_date"]), fix(json["end_date"]))
            self.members[cid] = []
            return Resp({"id": cid, **json}, 201)
        for cid in list(self.cycles):
            if path == f"{BASE}/cycles/{cid}/cycle-issues/":
                self.members[cid] += json["issues"]
                return Resp([{"id": "x"}], 200)
            if path == f"{BASE}/cycles/{cid}/transfer-issues/":
                new = json["new_cycle_id"]
                keep = [w for w in self.members[cid] if self.rows[w]["state"]["group"] in ("completed", "cancelled")]
                move = [w for w in self.members[cid] if w not in keep]
                self.members[new] += move
                self.members[cid] = keep
                return Resp({"message": "Success"}, 200)
        return Resp({}, 404)


def make(write=True, plane=None):
    cfg = plane_cfg()
    cfg["tracker"]["plane"]["write"] = write
    plane = plane or FakePlane()
    store = Store(":memory:")
    tr = Tracker(cfg, store, plane)
    pw = PlaneWrite(tr, store)
    return pw, plane, store


def prev(pw, **a):
    a.setdefault("project_id", "p1")
    return pw.preview(a)


# ------------------------------------------------------------------ dimatikan secara default
def test_write_is_off_by_default_and_nothing_is_sent():
    assert DEFAULTS["tracker"]["plane"]["write"] is False
    pw, plane, _ = make(write=False)
    assert not pw.enabled()
    with pytest.raises(WriteRefused, match="belum dinyalakan"):
        prev(pw, action="create_cycle", name="Sprint 62", start="2027-01-04", end="2027-01-15")
    assert plane.posts == []


def test_config_write_flag_is_validated_as_bool():
    c = plane_cfg()
    c["tracker"]["plane"]["write"] = "true"
    validate(c)
    assert c["tracker"]["plane"]["write"] is True
    c["tracker"]["plane"]["write"] = "off"
    validate(c)
    assert c["tracker"]["plane"]["write"] is False


# ------------------------------------------------------------------ buat sprint
def test_create_preview_is_read_only_and_apply_writes_once():
    pw, plane, store = make()
    p = prev(pw, action="create_cycle", name="Sprint 62", start="2027-01-04", end="2027-01-15")
    assert p["ok"] and p["token"] and plane.posts == [], "pratinjau tidak boleh menulis"
    assert any("2027-01-03T17:00:00Z" in ln for ln in p["lines"]), "00:00 WIB = 17:00 UTC hari sebelumnya"
    res = pw.apply(p["token"])
    assert res["ok"] and len(plane.posts) == 1
    path, body = plane.posts[0]
    assert path == BASE + "/cycles/" and body["name"] == "Sprint 62"
    assert body["start_date"] == "2027-01-03T17:00:00Z" and body["end_date"] == "2027-01-15T16:59:59Z"
    assert store.plane_writes()[0]["ok"] == 1 and "Sprint 62" in store.plane_writes()[0]["title"]
    with pytest.raises(WriteRefused, match="kedaluwarsa atau sudah dipakai"):
        pw.apply(p["token"])
    assert len(plane.posts) == 1, "token sekali pakai: tidak ada penulisan kedua"


def test_create_validations_block_without_a_token():
    pw, plane, _ = make()
    for kw in ({"name": "", "start": "2026-12-21", "end": "2027-01-01"},
               {"name": "X", "start": "2026-12-32", "end": "2027-01-01"},
               {"name": "X", "start": "2027-01-02", "end": "2027-01-01"}):
        with pytest.raises(WriteRefused):
            prev(pw, action="create_cycle", **kw)
    dup = prev(pw, action="create_cycle", name="sprint 61", start="2027-02-01", end="2027-02-12")
    assert not dup["ok"] and "token" not in dup and "sudah ada sprint bernama" in dup["blocked"][0]
    over = prev(pw, action="create_cycle", name="Sprint 62", start="2026-12-30", end="2027-01-08")
    assert not over["ok"] and "tumpang tindih" in over["blocked"][0]
    assert plane.posts == []


def test_create_reports_when_plane_stored_other_dates():
    pw, plane, _ = make()
    plane.store_days = "2027-01-03"          # Plane menyimpan tanggal bergeser sehari
    p = prev(pw, action="create_cycle", name="Sprint 62", start="2027-01-04", end="2027-01-15")
    res = pw.apply(p["token"])
    assert res["ok"] and any("berbeda dari yang diminta" in w for w in res["warnings"])


# ------------------------------------------------------------------ tambah tiket
def test_add_items_skips_done_unknown_and_tickets_already_in_other_sprints():
    pw, plane, _ = make()
    p = prev(pw, action="add_items", cycle_id="c61",
             keys=["IDAS-10", "IDAS-11", "IDAS-7", "IDAS-2", "IDAS-13", "IDAS-999"])
    assert p["ok"]
    joined = " | ".join(p["skipped"])
    assert "IDAS-7: sudah ada di Sprint 61" in joined
    assert "IDAS-2: sudah ada di Sprint 60" in joined and "tidak dipindahkan otomatis" in joined
    assert "IDAS-13: sudah selesai" in joined and "IDAS-999: tidak ditemukan" in joined
    res = pw.apply(p["token"])
    assert res["ok"] and plane.posts[0][1] == {"issues": ["w10", "w11"]}
    assert plane.members["c60"] == ["w1", "w2", "w3"], "tiket sprint lain tidak disentuh"
    assert "2 dari 2" in res["verify"][0] and not res["warnings"]


def test_add_items_blocks_empty_completed_and_oversized_requests():
    pw, plane, _ = make()
    with pytest.raises(WriteRefused, match="minimal satu"):
        prev(pw, action="add_items", cycle_id="c61", keys=[])
    with pytest.raises(WriteRefused, match="maksimal"):
        prev(pw, action="add_items", cycle_id="c61", keys=[f"IDAS-{i}" for i in range(60)])
    none = prev(pw, action="add_items", cycle_id="c61", keys=["IDAS-7"])
    assert not none["ok"] and "tidak ada tiket" in none["blocked"][0]
    plane.cycles["c58"] = ("Sprint 58", "2026-11-09", "2026-11-20")
    plane.members["c58"] = []
    old = prev(pw, action="add_items", cycle_id="c58", keys=["IDAS-10"])
    assert not old["ok"] and "sudah selesai" in old["blocked"][0]
    with pytest.raises(WriteRefused, match="tidak ditemukan"):
        prev(pw, action="add_items", cycle_id="nope", keys=["IDAS-10"])
    assert plane.posts == []


def test_apply_refuses_when_plane_changed_after_the_preview():
    pw, plane, store = make()
    p = prev(pw, action="add_items", cycle_id="c61", keys=["IDAS-10", "IDAS-11"])
    plane.members["c60"].append("w10")        # orang lain memasukkan IDAS-10 ke Sprint 60 setelah pratinjau
    with pytest.raises(WriteRefused, match="berubah sejak pratinjau"):
        pw.apply(p["token"])
    assert plane.posts == [] and store.plane_writes() == []


def test_tampered_or_unknown_tokens_are_rejected():
    pw, plane, _ = make()
    for tok in ("", None, "abc", "x" * 40):
        with pytest.raises(WriteRefused):
            pw.apply(tok)
    assert plane.posts == []


# ------------------------------------------------------------------ pindahkan sisa
def test_transfer_moves_only_unfinished_and_verifies():
    pw, plane, _ = make()
    p = prev(pw, action="transfer", from_id="c60", to_id="c61")
    assert p["ok"] and [ln.split()[0] for ln in p["lines"]] == ["IDAS-2", "IDAS-3"]
    assert any("Plane sendiri yang menentukan" in w for w in p["warnings"])
    res = pw.apply(p["token"])
    assert res["ok"] and plane.posts[0] == (BASE + "/cycles/c60/transfer-issues/", {"new_cycle_id": "c61"})
    assert plane.members["c60"] == ["w1"] and plane.members["c61"] == ["w7", "w2", "w3"]
    assert "2 dari 2" in res["verify"][0] and not res["warnings"]


def test_transfer_blocks_same_cycle_completed_target_and_nothing_to_move():
    pw, plane, _ = make()
    assert "sama" in prev(pw, action="transfer", from_id="c60", to_id="c60")["blocked"][0]
    plane.cycles["c58"] = ("Sprint 58", "2026-11-09", "2026-11-20")
    plane.members["c58"] = []
    assert any("sudah selesai" in b for b in prev(pw, action="transfer", from_id="c60", to_id="c58")["blocked"])
    assert any("tidak ada tiket" in b for b in prev(pw, action="transfer", from_id="c58", to_id="c61")["blocked"])
    assert plane.posts == []


# ------------------------------------------------------------------ kegagalan
@pytest.mark.parametrize("fail,needle,uncertain", [
    ((403, {"detail": "no"}), "tidak punya hak menulis", False),
    ((401, {}), "menolak API key", False),
    ((400, {"name": ["sudah dipakai"]}), "HTTP 400", False),
    ((500, {}), "mungkin sudah atau belum", True),
    (requests.exceptions.ReadTimeout("lambat"), "mungkin sudah atau belum", True),
])
def test_failures_are_reported_plainly_and_logged(fail, needle, uncertain):
    pw, plane, store = make()
    p = prev(pw, action="create_cycle", name="Sprint 62", start="2027-01-04", end="2027-01-15")
    plane.fail = fail
    res = pw.apply(p["token"])
    assert not res["ok"] and needle in res["message"] and bool(res.get("uncertain")) is uncertain
    log = store.plane_writes()
    assert len(log) == 1 and log[0]["ok"] == 0
    assert "Sprint 62" not in plane.cycles.values().__str__(), "tidak ada yang tertulis"


def test_audit_log_never_stores_the_api_key():
    pw, plane, store = make()
    p = prev(pw, action="add_items", cycle_id="c61", keys=["IDAS-10"])
    pw.apply(p["token"])
    with store.lock:
        rows = [dict(r) for r in store.db.execute("SELECT * FROM plane_writes")]
    assert rows and "key" not in str(rows).replace("keys", "")
    ev = store.events_after(0)
    assert any(e["type"] == "plane" and e["level"] == "success" for e in ev)


# ------------------------------------------------------------------ lewat HTTP dashboard
def _dash(write):
    from tests.test_quality import _serve
    cfg = plane_cfg()
    cfg["tracker"]["plane"]["write"] = write
    srv, base = _serve(cfg, Store(":memory:"))
    app = srv.RequestHandlerClass.app
    plane = FakePlane()
    app.tracker.session = plane
    return srv, base, app, plane


def test_http_requires_csrf_header_and_respects_the_switch():
    from tests.test_quality import _req
    body = {"action": "create_cycle", "project_id": "p1", "name": "Sprint 62", "start": "2027-01-04", "end": "2027-01-15"}
    srv, base, app, plane = _dash(write=False)
    try:
        assert _req(base + "/api/sprint/write/preview", "POST", body)[0] == 403, "tanpa header X-MRPilot ditolak"
        code, out, _ = _req(base + "/api/sprint/write/preview", "POST", body, {"X-MRPilot": "1"})
        assert code == 400 and b"belum dinyalakan" in out
        code, out, _ = _req(base + "/api/sprint/write/apply", "POST", {"token": "x"}, {"X-MRPilot": "1"})
        assert code == 400 and plane.posts == []
        assert _req(base + "/api/sprint/write/log")[0] == 200
    finally:
        srv.shutdown()


def test_http_preview_then_apply_and_caches_are_dropped():
    import json
    from tests.test_quality import _req
    body = {"action": "create_cycle", "project_id": "p1", "name": "Sprint 62", "start": "2027-01-04", "end": "2027-01-15"}
    srv, base, app, plane = _dash(write=True)
    try:
        hdr = {"X-MRPilot": "1"}
        code, out, _ = _req(base + "/api/sprint/write/preview", "POST", body, hdr)
        pv = json.loads(out)
        assert code == 200 and pv["ok"] and plane.posts == []
        app.planner._cache = (1, {"stale": True})
        code, out, _ = _req(base + "/api/sprint/write/apply", "POST", {"token": pv["token"]}, hdr)
        res = json.loads(out)
        assert code == 200 and res["ok"] and len(plane.posts) == 1
        assert app.planner._cache is None, "cache planning dibuang agar tampilan membaca Plane lagi"
        code, out, _ = _req(base + "/api/sprint/write/log")
        assert json.loads(out)["log"][0]["ok"] == 1
        code, out, _ = _req(base + "/api/sprint/write/apply", "POST", {"token": pv["token"]}, hdr)
        assert code == 400 and len(plane.posts) == 1
        plane.fail = (403, {})
        pv2 = json.loads(_req(base + "/api/sprint/write/preview", "POST",
                              {**body, "name": "Sprint 63", "start": "2027-01-18", "end": "2027-01-29"}, hdr)[1])
        code, out, _ = _req(base + "/api/sprint/write/apply", "POST", {"token": pv2["token"]}, hdr)
        assert code == 200 and not json.loads(out)["ok"] and "hak menulis" in json.loads(out)["message"]
    finally:
        srv.shutdown()


def test_plane_projects_and_write_can_come_from_env_without_editing_config_yaml(tmp_path, monkeypatch):
    from mr_pilot.config import load_config
    cfgf = tmp_path / "config.yaml"
    cfgf.write_text("tracker:\n  plane:\n    projects: []\n")          # config.yaml lama: tanpa 'write'
    monkeypatch.setenv("PLANE_PROJECTS", "IDAS, AKUSIGNBUG")
    monkeypatch.setenv("PLANE_WRITE", "true")
    c = load_config(str(cfgf))
    assert c["tracker"]["plane"]["projects"] == ["IDAS", "AKUSIGNBUG"] and c["tracker"]["plane"]["write"] is True
    assert c["_config_path"] == str(cfgf)
    cfgf.write_text("tracker:\n  plane:\n    projects: [OPS]\n    write: false\n")   # yang tertulis di yaml menang
    c = load_config(str(cfgf))
    assert c["tracker"]["plane"]["projects"] == ["OPS"] and c["tracker"]["plane"]["write"] is False
    monkeypatch.delenv("PLANE_PROJECTS"); monkeypatch.delenv("PLANE_WRITE")
    assert load_config(str(cfgf))["tracker"]["plane"]["write"] is False
