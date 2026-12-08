"""Plane Cycles (sprint) data layer: status from dates, tickets per cycle with the two documented paths,
daily snapshots, and the doctor probe. Plane is faked; shapes follow developers.plane.so."""
import copy
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import pytest  # noqa: E402

from mr_pilot.config import DEFAULTS, ConfigError, validate  # noqa: E402
from mr_pilot.cycles import PlaneCycles, ZoneInfo, counts_from, cycle_status, day_of  # noqa: E402
from mr_pilot.store import Store  # noqa: E402
from mr_pilot.tracker import Plane, Tracker, _retry_wait  # noqa: E402

NOW = "2026-12-08T03:00:00Z"
PROJ = {"id": "p1", "name": "AkuSign", "identifier": "IDAS"}


class Resp:
    def __init__(self, data, code=200, headers=None):
        self.data, self.status_code, self.headers = data, code, headers or {}

    def json(self):
        return self.data


class Session:
    """Routes by URL suffix, in order; records every call."""
    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def get(self, url, headers=None, params=None, timeout=None, verify=True):
        self.calls.append((url, dict(params or {})))
        for suffix, fn in self.routes.items():
            if url.endswith(suffix):
                out = fn(params or {}) if callable(fn) else fn
                return out if isinstance(out, Resp) else Resp(out)
        return Resp({}, 404)

    def n(self, suffix):
        return sum(1 for u, _ in self.calls if u.endswith(suffix))


def work(seq, name, group="started", state="In Progress", est=None, wid=None):
    return {"id": wid or f"w{seq}", "name": name, "sequence_id": seq, "state": {"name": state, "group": group},
            "assignees": [{"id": "u1", "display_name": "joko"}], "updated_at": NOW, "created_at": NOW,
            "target_date": None, "estimate_point": est}


def cyc(cid, name, start, end, status="current", **counts):
    return {"id": cid, "name": name, "start_date": start, "end_date": end, "status": status,
            "timezone": "Asia/Jakarta", **counts}


COUNTS60 = {"total_issues": 3, "completed_issues": 1, "cancelled_issues": 0, "started_issues": 1,
            "unstarted_issues": 1, "backlog_issues": 0}
COUNTS59 = {"total_issues": 10, "completed_issues": 8, "cancelled_issues": 1, "started_issues": 0,
            "unstarted_issues": 1, "backlog_issues": 0}


def plane_cfg():
    c = copy.deepcopy(DEFAULTS)
    c["tracker"]["plane"].update(url="https://plane.corp.id", workspace="idas", api_key="key")
    c["tracker"]["provider"] = "plane"
    return c


def routes(**over):
    base = "/projects/p1"
    r = {
        "/projects/": {"results": [PROJ]},
        base + "/cycles/": {"results": [
            # Plane says "current" for all of them: our own date-based status must win
            cyc("c59", "Sprint 59", "2026-11-23T00:00:00Z", "2026-12-04T00:00:00Z"),
            cyc("c60", "Sprint 60", "2026-12-07T00:00:00Z", "2026-12-18T00:00:00Z"),
            cyc("c61", "Sprint 61", "2026-12-21T00:00:00Z", "2027-01-01T00:00:00Z")]},
        base + "/cycles/c60/": {**cyc("c60", "Sprint 60", "2026-12-07", "2026-12-18"), **COUNTS60},
        base + "/cycles/c59/": {**cyc("c59", "Sprint 59", "2026-11-23", "2026-12-04"), **COUNTS59},
        base + "/cycles/c60/cycle-issues/": {"results": [work(1, "A", "completed", "Done"), work(2, "B"),
                                                         work(3, "C", "unstarted", "Todo")]},
    }
    r.update(over)
    return r


def pc(session, today="2026-12-09", **kw):
    return PlaneCycles(Plane(plane_cfg()["tracker"]["plane"], session), today=today, **kw)


# ------------------------------------------------------------------ pure helpers
def test_status_comes_from_dates_and_both_ends_are_inclusive():
    assert cycle_status("2026-12-07", "2026-12-18", "2026-12-06") == "upcoming"
    assert cycle_status("2026-12-07", "2026-12-18", "2026-12-07") == "current"
    assert cycle_status("2026-12-07", "2026-12-18", "2026-12-18") == "current"
    assert cycle_status("2026-12-07", "2026-12-18", "2026-12-19") == "completed"
    assert cycle_status("", "2026-12-18", "2026-12-10") == "draft"


def test_day_uses_the_cycle_timezone():
    assert day_of("2026-12-07", "") == "2026-12-07" and day_of("", "") == "" and day_of("bukan tanggal") == ""
    assert day_of("2026-12-06T17:00:00Z", "") == "2026-12-06", "tanpa zona: UTC"
    if ZoneInfo is not None:
        try:
            ZoneInfo("Asia/Jakarta")
        except Exception:
            pytest.skip("tzdata tidak ada")
        assert day_of("2026-12-06T17:00:00Z", "Asia/Jakarta") == "2026-12-07", "00:00 WIB = 17:00 UTC hari sebelumnya"
        assert day_of("2026-12-18T00:00:00+0700", "Asia/Jakarta") == "2026-12-18"


def test_counts_need_total_issues():
    assert counts_from({"name": "x"}) is None and counts_from(None) is None
    assert counts_from(COUNTS60) == {"total": 3, "done": 1, "cancelled": 0, "started": 1, "unstarted": 1, "backlog": 0}


def test_retry_wait_prefers_retry_after_then_rate_limit_reset():
    assert _retry_wait({"Retry-After": "2"}) == 2.0
    assert _retry_wait({"Retry-After": "999"}) == 20.0
    assert 1.0 <= _retry_wait({"X-RateLimit-Reset": str(time.time() + 7)}) <= 7.5
    assert _retry_wait({}) == 3.0 and _retry_wait({"Retry-After": "abc"}) == 3.0


# ------------------------------------------------------------------ listing + tickets
def test_overview_finds_current_upcoming_and_recent_cycles():
    s = Session(routes())
    ov = pc(s).overview()
    e = ov["projects"][0]
    assert [c["name"] for c in e["current"]] == ["Sprint 60"]
    assert [c["name"] for c in e["upcoming"]] == ["Sprint 61"] and [c["name"] for c in e["recent"]] == ["Sprint 59"]
    cur = e["current"][0]
    assert cur["start"] == "2026-12-07" and cur["end"] == "2026-12-18"
    assert cur["counts"]["total"] == 3 and cur["counts"]["done"] == 1
    assert [i["key"] for i in cur["items"]] == ["IDAS-1", "IDAS-2", "IDAS-3"]
    assert e["recent"][0]["counts"]["done"] == 8, "cycle lama: hitungan dari detail"
    assert ov["errors"] == []
    assert s.n("/cycles/c60/cycle-issues/") == 1 and s.n("/cycles/c59/cycle-issues/") == 0, "cycle lama tanpa daftar tiket"


def test_falls_back_to_work_items_path_and_remembers_it():
    base = "/projects/p1/cycles/c60/"
    r = routes()
    r.pop(base + "cycle-issues/")
    r[base + "work-items/"] = {"results": [work(1, "A"), work(2, "B")]}
    s = Session(r)
    x = pc(s)
    items, info = x.items(x.list(PROJ)[1])
    assert [i["key"] for i in items] == ["IDAS-1", "IDAS-2"] and info["path"] == "work-items"
    x.items(x.list(PROJ)[1])
    assert s.n(base + "cycle-issues/") == 1, "path yang gagal tidak dicoba lagi"


def test_retries_without_expand_when_the_endpoint_rejects_it():
    seen = []

    def issues(p):
        seen.append(dict(p))
        if "expand" in p:
            return Resp({"error": "bad expand"}, 400)
        return {"results": [dict(work(1, "A"), state="s-doing", assignees=["u1"])]}
    r = routes(**{"/projects/p1/cycles/c60/cycle-issues/": issues,
                  "/projects/p1/states/": {"results": [{"id": "s-doing", "name": "In Progress", "group": "started"}]},
                  "/members/": {"results": [{"member": {"id": "u1", "display_name": "joko"}}]}})
    x = pc(Session(r))
    items, _ = x.items(x.list(PROJ)[1])
    assert "expand" in seen[0] and "expand" not in seen[1]
    assert items[0]["state"] == "In Progress" and items[0]["people"][0]["username"] == "joko"


def test_wrapped_rows_and_bare_ids_are_understood():
    wrapped = {"results": [{"id": "ci1", "cycle": "c60", "issue": work(1, "A")}]}
    x = pc(Session(routes(**{"/projects/p1/cycles/c60/cycle-issues/": wrapped})))
    items, info = x.items(x.list(PROJ)[1])
    assert [i["key"] for i in items] == ["IDAS-1"] and info["shapes"] == ["pembungkus"]

    bare = {"results": [{"id": "ci1", "cycle": "c60", "issue": "w7"}, {"id": "ci2", "cycle": "c60", "issue": "hilang"}]}
    r = routes(**{"/projects/p1/cycles/c60/cycle-issues/": bare,
                  "/projects/p1/work-items/": {"results": [work(7, "G", wid="w7")]}})
    x = pc(Session(r))
    items, info = x.items(x.list(PROJ)[1])
    assert [i["key"] for i in items] == ["IDAS-7"] and info["shapes"] == ["id saja"] and info["unresolved"] == 1


def test_a_broken_project_is_reported_not_fatal():
    other = {"id": "p2", "name": "Mobile", "identifier": "MOB"}
    r = routes(**{"/projects/": {"results": [PROJ, other]}})
    ov = pc(Session(r)).overview()
    assert [e["project"]["identifier"] for e in ov["projects"]] == ["IDAS"]
    assert len(ov["errors"]) == 1 and "Mobile" in ov["errors"][0]


def test_cycle_view_is_sent_only_when_configured():
    s = Session(routes())
    pc(s).list(PROJ)
    assert "cycle_view" not in s.calls[-1][1]
    pc(s, view="all").list(PROJ)
    assert s.calls[-1][1]["cycle_view"] == "all"


# ------------------------------------------------------------------ snapshots
def test_snapshot_stores_current_cycle_daily_and_finished_cycle_once():
    store = Store(":memory:")
    s = Session(routes())
    assert pc(s).snapshot(store) == 2
    day = time.strftime("%Y-%m-%d")
    h = store.cycle_history("c60")
    assert h == [{"day": day, "total": 3, "done": 1, "cancelled": 0, "started": 1, "unstarted": 1, "backlog": 0}]
    assert store.cycle_members("c60")[day]["IDAS-1"][0] == "done"
    assert store.cycle_final_exists("c59") and not store.cycle_final_exists("c60")
    detail59 = s.n("/cycles/c59/")
    assert pc(s).snapshot(store) == 1, "kedua kali: hanya cycle berjalan"
    assert s.n("/cycles/c59/") == detail59, "cycle yang sudah final tidak ditarik lagi"
    assert len(store.cycle_history("c60")) == 1, "satu baris per hari, run terakhir menang"


def test_membership_is_replaced_not_accumulated_within_a_day():
    store = Store(":memory:")
    pc(Session(routes())).snapshot(store)
    r = routes(**{"/projects/p1/cycles/c60/cycle-issues/": {"results": [work(1, "A", "completed", "Done")]}})
    pc(Session(r)).snapshot(store)
    assert list(store.cycle_members("c60")[time.strftime("%Y-%m-%d")]) == ["IDAS-1"]


def test_tracker_facade_respects_provider_and_switch():
    store = Store(":memory:")
    assert Tracker(plane_cfg(), store, Session(routes())).cycles() is not None
    off = plane_cfg()
    off["tracker"]["plane"]["cycles"]["enabled"] = False
    assert Tracker(off, store, Session(routes())).cycles() is None
    jira = plane_cfg()
    jira["tracker"]["provider"] = "jira"
    assert Tracker(jira, store, Session(routes())).snapshot_cycles() == 0
    assert Tracker(copy.deepcopy(DEFAULTS), store, Session({})).cycles() is None, "Plane belum diisi"


def test_config_cycles_block_is_validated():
    c = copy.deepcopy(DEFAULTS)
    c["tracker"]["plane"]["cycles"] = {"history": "99", "enabled": "false", "view": " ALL "}
    validate(c)
    assert c["tracker"]["plane"]["cycles"] == {"enabled": False, "history": 12, "view": "all", "capacity": {},
                                                       "days_off": {}, "max_estimate": 0.0}
    c["tracker"]["plane"]["cycles"] = {"history": "banyak"}
    with pytest.raises(ConfigError):
        validate(c)


# ------------------------------------------------------------------ doctor probe
def test_probe_reports_what_the_docs_left_open():
    r = routes(**{"/projects/p1/cycles/c60/cycle-issues/": {"results": [work(1, "A", est=3), work(2, "B", est="uuid-x")]}})
    res = pc(Session(r)).probe()
    text = "\n".join(f"{lvl}|{n}|{i}" for lvl, n, i in res)
    assert "3 cycle; dari tanggal: completed 1, current 1, upcoming 1; status dari Plane: current 3" in text
    assert "2 tiket lewat path 'cycle-issues', bentuk: work item" in text
    assert "detail bilang 3 tiket, daftar memberi 2" in text and "warn" in text
    assert "estimate_point mentah: 3, 'uuid-x'" in text
    assert not any(lvl == "bad" for lvl, _, _ in res)


def test_probe_flags_missing_cycles_feature_and_hidden_cycles():
    res = pc(Session({"/projects/": {"results": [PROJ]}})).probe()
    assert res[0][0] == "bad" and "Cycles aktif" in res[0][2]

    def lst(p):
        return {"results": [cyc("c60", "Sprint 60", "2026-12-07", "2026-12-18")]} if not p.get("cycle_view") else \
            {"results": [cyc("c60", "Sprint 60", "2026-12-07", "2026-12-18"), cyc("c59", "Sprint 59", "2026-11-23", "2026-12-04")]}
    res = pc(Session(routes(**{"/projects/p1/cycles/": lst}))).probe()
    assert any("isi tracker.plane.cycles.view: all" in i for _, _, i in res)


def test_forbidden_project_is_skipped_quietly_not_an_error():
    from mr_pilot.cycles import is_forbidden
    other = {"id": "p2", "name": "Sales", "identifier": "SAL"}
    r = routes(**{"/projects/": {"results": [PROJ, other]}, "/projects/p2/cycles/": Resp({}, 403)})
    ov = pc(Session(r)).overview()
    assert [e["project"]["id"] for e in ov["projects"]] == ["p1"]
    assert ov["skipped"] == ["Sales"] and ov["errors"] == []
    assert is_forbidden("Plane menolak kunci/token (HTTP 403). Cek") and not is_forbidden("HTTP 404")
    probe = pc(Session(r)).probe()
    assert any(lv == "warn" and "bukan anggota" in info for lv, _, info in probe)
    assert not any(lv == "bad" for lv, _, _ in probe)
