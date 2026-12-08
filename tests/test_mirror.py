"""Salinan lokal tiket Plane: bacaan penuh sekali, lalu hanya tiket yang berubah; satu pembacaan pada satu waktu."""
import os
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from mr_pilot.store import Store  # noqa: E402
from mr_pilot.tracker import Tracker  # noqa: E402
from tests.test_cycles import PROJ, Resp, plane_cfg  # noqa: E402

NOW = time.time()


def iso(sec_ago):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW - sec_ago))


def row(n, ago, group="started", name="Doing", assignee=None):
    return {"id": f"w{n}", "sequence_id": n, "name": f"Tiket {n}", "state": {"id": "s", "name": name, "group": group},
            "assignees": [], "updated_at": iso(ago), "created_at": iso(ago + 100)}


class Fake:
    """Plane palsu dengan halaman 3 baris, urut -updated_at. `rows` bisa diubah antar pembacaan."""

    def __init__(self, rows, ordered=True, delay=0):
        self.rows, self.ordered, self.delay, self.pages = rows, ordered, delay, 0
        self.forbidden = set()

    def get(self, url, headers=None, params=None, timeout=None, verify=True):
        path = url.split("/api/v1/workspaces/idas", 1)[-1]
        if path == "/projects/":
            return Resp({"results": [PROJ, {"id": "p2", "name": "Sales", "identifier": "SAL"}]})
        if path.startswith("/projects/p2/"):
            return Resp({}, 403)
        if path == "/projects/p1/work-items/":
            self.pages += 1
            time.sleep(self.delay)
            rows = sorted(self.rows, key=lambda r: r["updated_at"], reverse=True) if self.ordered else list(self.rows)
            cur = int((params or {}).get("cursor") or 0)
            chunk = rows[cur:cur + 3]
            more = cur + 3 < len(rows)
            return Resp({"results": chunk, "next_page_results": more, "next_cursor": str(cur + 3) if more else None})
        return Resp({}, 404)


def make(rows, **kw):
    cfg = plane_cfg()
    store = Store(":memory:")
    fake = Fake(rows, **kw)
    return Tracker(cfg, store, fake), fake, store


def keys(items):
    return sorted(i["key"] for i in items)


def test_first_read_is_full_then_only_changed_tickets_are_read():
    rows = [row(n, 1000 + n * 100) for n in range(1, 31)]          # 30 tiket, 10 halaman
    tr, fake, _ = make(rows)
    assert len(tr.items(force=True)) == 30 and fake.pages == 10
    fake.pages = 0
    rows[4]["state"] = {"id": "s", "name": "Done", "group": "completed"}
    rows[4]["updated_at"] = iso(5)                                 # satu tiket berubah barusan
    out = tr.items(force=True)
    assert fake.pages == 1, "cukup halaman teratas: baris keduanya sudah lebih tua dari sinkronisasi terakhir"
    assert len(out) == 30 and next(i for i in out if i["key"] == "IDAS-5")["group"] == "done"


def test_full_resync_after_a_day_drops_deleted_tickets():
    rows = [row(n, 1000 + n * 100) for n in range(1, 10)]
    tr, fake, store = make(rows)
    tr.items(force=True)
    del rows[0]                                                    # tiket dihapus di Plane
    assert len(tr.items(force=True)) == 9, "bacaan bertahap tidak tahu penghapusan"
    st = store.mirror_state("p1")
    st["full"] = time.time() - 90000
    store.mirror_set_state("p1", st)
    assert len(tr.items(force=True)) == 8, "bacaan penuh 24 jam menghapusnya dari salinan"


def test_unordered_plane_is_never_cut_short():
    rows = [row(n, 1000 + n * 100) for n in range(15, 0, -1)]      # Plane mengembalikan yang terlama dulu
    tr, fake, _ = make(rows, ordered=False)
    tr.items(force=True)
    fake.pages = 0
    rows.append(row(99, 2))                                        # tiket baru di ujung daftar yang tidak terurut
    assert any(i["key"] == "IDAS-99" for i in tr.items(force=True)), "semua halaman tetap dibaca"


def test_lookback_filters_old_done_tickets_and_other_projects_without_access_are_skipped():
    rows = [row(1, 100), row(2, 86400 * 30, "completed", "Done"), row(3, 86400 * 2, "completed", "Done")]
    tr, fake, _ = make(rows)
    assert keys(tr.items(force=True)) == ["IDAS-1", "IDAS-3"], "Done lama di luar lookback tidak ikut; project 403 dilewati"
    assert len(tr.items(force=True, lookback=60)) == 3


def test_concurrent_callers_share_one_read():
    rows = [row(n, 1000 + n) for n in range(1, 13)]
    tr, fake, _ = make(rows, delay=0.05)
    res = []
    ts = [threading.Thread(target=lambda: res.append(len(tr.items(force=True)))) for _ in range(5)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert res == [12] * 5
    assert fake.pages <= 8, f"bukan 5 pembacaan penuh (4 halaman) + sisanya: {fake.pages}"

