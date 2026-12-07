"""Plane Modules dan Intake: hanya membaca.

Yang dikatakan dokumentasi resmi (developers.plane.so) dan yang kita lakukan:
  * List modules   GET .../projects/{pid}/modules/        (id, name, description, start_date, target_date, status)
  * Module detail  GET .../projects/{pid}/modules/{id}/   (total_issues, completed_issues, cancelled_issues, ...)
                   Progres module dibaca dari hitungan di detail ini, jadi path "daftar tiket per module" (yang tidak
                   terdokumentasi dengan jelas) tidak dipakai.
  * Status module  backlog, planned, in-progress, paused, completed, cancelled. Contoh list menulis `in_progress`,
                   contoh detail `in-progress`: keduanya diterima.
  * Intake         halaman resmi baru: .../projects/{pid}/intake-issues/ ; halaman lama: .../inbox-issues/.
                   Dicoba berurutan. Nilai `status` intake berupa angka yang artinya TIDAK didokumentasikan, jadi hanya
                   ditampilkan apa adanya (jumlah per kode), tidak ditafsirkan sebagai "belum ditriase".
MR Pilot tidak menulis apa pun ke Plane di sini.
"""
import logging

from .cycles import _fmt, _is_404, counts_from, day_of
from .tracker import TrackerError, _get

log = logging.getLogger("mr_pilot.extras")

DONE_STATES = ("completed", "cancelled")
INTAKE_PATHS = ("intake-issues", "inbox-issues")
MAX_DETAILS = 15           # detail module yang dibaca per project (hemat jatah 60 request per menit)
INTAKE_PAGES = 10          # 10 x 100 baris paling banyak


def module_status(raw):
    return str(raw or "").strip().lower().replace("_", "-")


class PlaneExtras:
    def __init__(self, plane, today=None):
        self.p, self._today = plane, today
        self.intake_path = None

    def today(self):
        from .cycles import PlaneCycles
        return self._today or PlaneCycles(self.p).today_for("")

    def _base(self, pid):
        return f"{self.p._base()}/projects/{pid}"

    # ------------------------------------------------------------ modules
    def modules(self, project, limit=MAX_DETAILS):
        """(daftar module aktif dengan progres, jumlah module selesai/dibatalkan, total module)."""
        rows = [r for r in self.p._paged(f"{self._base(project['id'])}/modules/", {"per_page": 100})
                if isinstance(r, dict) and r.get("id")]
        today = self.today()
        active, closed = [], 0
        for r in rows:
            st = module_status(r.get("status"))
            if st in DONE_STATES:
                closed += 1
                continue
            start, target = day_of(r.get("start_date"), ""), day_of(r.get("target_date"), "")
            active.append({"id": str(r["id"]), "name": r.get("name") or "", "status": st, "start": start,
                           "target": target, "overdue": bool(target and target < today), "counts": counts_from(r),
                           "detail": False})
        active.sort(key=lambda m: (not m["overdue"], m["target"] or "9999-99-99", m["name"]))
        for m in active[:limit]:
            if m["counts"] is None:
                data = _get(self.p.s, f"{self._base(project['id'])}/modules/{m['id']}/", self.p._h(), None,
                            self.p.verify, "Plane")
                m["counts"] = counts_from(data)
                m["detail"] = True
        for m in active:
            c = m["counts"]
            scope = (c["total"] - c["cancelled"]) if c else None
            m["scope"] = scope
            m["done_pct"] = round(c["done"] / scope * 100) if c and scope else (0 if c else None)
        return active, closed, len(rows)

    # ------------------------------------------------------------ intake
    def intake(self, project):
        """{path, count, truncated, by_status{kode: jumlah}}; kode status dibiarkan mentah (artinya tidak terdokumentasi)."""
        paths = ([self.intake_path] if self.intake_path else []) + [n for n in INTAKE_PATHS if n != self.intake_path]
        last = None
        for name in paths:
            try:
                rows = self.p._paged(f"{self._base(project['id'])}/{name}/", {"per_page": 100}, max_pages=INTAKE_PAGES)
            except TrackerError as ex:
                last = ex
                if _is_404(ex):
                    continue
                raise
            self.intake_path = name
            by = {}
            for r in rows:
                if isinstance(r, dict):
                    k = str(r.get("status")) if r.get("status") is not None else "-"
                    by[k] = by.get(k, 0) + 1
            return {"path": name, "count": len(rows), "truncated": len(rows) >= INTAKE_PAGES * 100,
                    "by_status": dict(sorted(by.items()))}
        raise last or TrackerError("Plane: intake tidak bisa dibaca")

    # ------------------------------------------------------------ doctor
    def probe(self):
        res = []
        try:
            projects = self.p.projects()
        except TrackerError as ex:
            return [("bad", "Plane Modules", str(ex))]
        for pr in projects[:3]:
            label = f"Plane {pr.get('identifier') or pr.get('name')}"
            try:
                active, closed, total = self.modules(pr, limit=2)
                st = {}
                for m in active:
                    st[m["status"] or "-"] = st.get(m["status"] or "-", 0) + 1
                res.append(("ok", label + " / Module", f"{total} module ({closed} selesai/dibatalkan); aktif: {_fmt(st)}"))
                got = next((m for m in active if m["counts"]), None)
                if got:
                    res.append(("ok", label + " / Module", f"contoh '{got['name']}': hitungan {_fmt(got['counts'])}"
                                                           f" (dibaca dari {'detail' if got['detail'] else 'daftar'})"))
                elif active:
                    res.append(("warn", label + " / Module", "detail module tidak membawa total_issues"))
            except TrackerError as ex:
                res.append(("warn", label + " / Module", f"module tidak terbaca: {ex} (apakah fitur Module aktif di project ini?)"))
            try:
                it = self.intake(pr)
                res.append(("ok", label + " / Intake", f"{it['count']}{'+' if it['truncated'] else ''} item lewat path "
                                                        f"'{it['path']}'; kode status mentah: {_fmt(it['by_status'])}"))
            except TrackerError as ex:
                res.append(("warn", label + " / Intake", f"intake tidak terbaca: {ex} (Intake mungkin tidak aktif di project ini)"))
        return res
