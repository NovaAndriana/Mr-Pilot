"""Tulis ke Plane Cycles (fase 6): buat sprint, masukkan tiket, pindahkan sisa sprint.

Aturan keselamatan (semuanya wajib):
  * Mati secara default: harus `tracker.plane.write: true` di config.
  * Setiap perubahan lewat dua langkah. Langkah 1 (pratinjau) hanya membaca Plane dan mengembalikan rencana plus
    token sekali pakai (berlaku 10 menit). Langkah 2 (terapkan) dipanggil dari tombol "Terapkan" yang ditekan manusia.
  * Saat menerapkan, rencana dihitung ulang dari keadaan Plane saat itu. Kalau hasilnya beda dengan pratinjau, ditolak.
  * Tiket yang sudah berada di sprint lain tidak pernah dipindahkan diam-diam: dilewati dan dilaporkan.
  * Setelah menulis, hasilnya dibaca ulang dari Plane dan dibandingkan dengan yang diminta.
  * Semua penerapan dicatat (tabel plane_writes + log aktivitas), yang berhasil maupun yang gagal.
Yang dokumentasi Plane tidak jelaskan tidak ditebak: format tanggal, perilaku tambah tiket yang sudah ada di cycle lain,
dan arti "belum selesai" pada transfer. Semuanya dibaca ulang setelah menulis dan ditampilkan apa adanya.
"""
import hashlib
import json
import logging
import re
import secrets
import threading
import time
from datetime import datetime, timezone

import requests

from .cycles import _tz
from .tracker import TrackerError, _retry_wait
from .util import redact, short_error

log = logging.getLogger("mr_pilot.planewrite")

TOKEN_TTL = 600
MAX_ITEMS = 50
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
OPEN = ("done", "cancelled")


class WriteRefused(ValueError):
    """Input atau keadaan yang tidak boleh ditulis (jawaban 400 ke dashboard)."""


class WriteUncertain(TrackerError):
    """Permintaan terkirim tapi jawabannya tidak jelas: mungkin sudah, mungkin belum terproses."""


def _post(session, url, headers, body, verify):
    h = {**headers, "Content-Type": "application/json"}
    for attempt in (1, 2):
        try:
            r = session.post(url, headers=h, json=body, timeout=(10, 40), verify=verify)
        except requests.exceptions.SSLError:
            raise TrackerError("Sertifikat Plane tidak dipercaya (taruh file .pem di data/certs atau matikan verify_ssl)") from None
        except requests.exceptions.RequestException as ex:
            raise WriteUncertain(f"Tidak ada jawaban jelas dari Plane ({short_error(ex)}). Perubahan mungkin sudah atau belum "
                                 "terproses; cek di Plane sebelum mencoba lagi.") from None
        if r.status_code == 429 and attempt == 1:
            time.sleep(_retry_wait(r.headers))
            continue
        break
    code = r.status_code
    if code == 401:
        raise TrackerError("Plane menolak API key (HTTP 401).")
    if code == 403:
        raise TrackerError("Plane menolak: API key atau akunnya tidak punya hak menulis cycle (HTTP 403). Butuh izin "
                           "'projects.cycles:write' dan peran Member/Admin di project ini.")
    if code == 404:
        raise TrackerError("Plane: alamat atau cycle tidak ditemukan (HTTP 404).")
    if code == 429:
        raise TrackerError("Plane: terlalu banyak request (rate limit). Tidak ada yang berubah; coba lagi sebentar lagi.")
    if code >= 500:
        raise WriteUncertain(f"Plane membalas HTTP {code}. Perubahan mungkin sudah atau belum terproses; cek di Plane.")
    if code >= 400:
        detail = ""
        try:
            detail = json.dumps(r.json(), ensure_ascii=False)[:300]
        except ValueError:
            detail = (r.text or "")[:200]
        raise TrackerError(f"Plane menolak permintaan (HTTP {code}): {redact(detail)}")
    try:
        return r.json()
    except ValueError:
        return {}


def _iso(day, tz, end=False):
    d = datetime.strptime(day, "%Y-%m-%d")
    d = d.replace(hour=23, minute=59, second=59) if end else d
    return d.replace(tzinfo=tz or timezone.utc).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _valid_day(s):
    if not isinstance(s, str) or not DAY.fullmatch(s):
        return False
    try:
        datetime.strptime(s, "%Y-%m-%d")
        return True
    except ValueError:
        return False


def fingerprint(plan):
    core = {k: plan[k] for k in ("action", "project_id", "endpoint", "payload")}
    return hashlib.sha256(json.dumps(core, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class PlaneWrite:
    def __init__(self, tracker, store, on_change=None):
        self.tracker, self.store, self.on_change = tracker, store, on_change
        self._pending, self._lock = {}, threading.Lock()

    # ------------------------------------------------------------ plumbing
    def enabled(self):
        return self.tracker.write_enabled()

    def _ctx(self, args):
        if not self.enabled():
            raise WriteRefused("Tulis ke Plane belum dinyalakan. Isi tracker.plane.write: true di config, lalu mulai ulang MR Pilot.")
        cy = self.tracker.cycles()
        if cy is None:
            raise WriteRefused("Plane belum dikonfigurasi atau fitur Cycles dimatikan.")
        pid = str(args.get("project_id") or "")
        project = next((p for p in cy.p.projects() if str(p.get("id")) == pid), None)
        if not project:
            raise WriteRefused("Project tidak ditemukan di Plane (cek plane.projects).")
        return cy, project

    @staticmethod
    def _cycle(cycles, cid, label):
        c = next((x for x in cycles if x["id"] == str(cid or "")), None)
        if not c:
            raise WriteRefused(f"{label} tidak ditemukan di Plane (mungkin baru dihapus). Muat ulang halaman.")
        return c

    # ------------------------------------------------------------ preview
    def build(self, args):
        """Rencana tanpa menulis apa pun. Selalu membaca keadaan Plane yang terbaru."""
        action = str(args.get("action") or "")
        cy, project = self._ctx(args)
        fn = {"create_cycle": self._create, "add_items": self._add, "transfer": self._transfer}.get(action)
        if fn is None:
            raise WriteRefused("aksi tidak dikenal")
        plan = fn(cy, project, args)
        plan.update(action=action, project_id=str(project["id"]), project=project.get("name") or "")
        plan["fingerprint"] = fingerprint(plan)
        return plan

    def _create(self, cy, project, a):
        name = str(a.get("name") or "").strip()
        start, end = str(a.get("start") or ""), str(a.get("end") or "")
        if not name or len(name) > 255:
            raise WriteRefused("nama sprint wajib diisi (maksimal 255 huruf)")
        if not (_valid_day(start) and _valid_day(end)):
            raise WriteRefused("tanggal harus YYYY-MM-DD yang valid")
        if start > end:
            raise WriteRefused("tanggal mulai tidak boleh setelah tanggal selesai")
        cycles = cy.list(project)
        blocked, warns = [], []
        if any(c["name"].strip().lower() == name.lower() for c in cycles):
            blocked.append(f"sudah ada sprint bernama '{name}' di project ini")
        for c in cycles:
            if c["start"] and c["end"] and not (end < c["start"] or start > c["end"]):
                blocked.append(f"tanggalnya tumpang tindih dengan {c['name']} ({c['start']} s/d {c['end']}); "
                               "Plane umumnya menolak cycle yang tumpang tindih")
        tzname = next((c["timezone"] for c in reversed(cycles) if c.get("timezone")), "")
        tz = _tz(tzname)
        if not tz:
            warns.append("zona waktu sprint lain tidak diketahui, tanggal dikirim sebagai UTC; hasilnya akan dicek setelah dibuat")
        payload = {"name": name, "start_date": _iso(start, tz), "end_date": _iso(end, tz, end=True)}
        return {"endpoint": "cycles/", "payload": payload, "blocked": blocked, "warnings": warns,
                "title": f"Buat sprint '{name}'",
                "lines": [f"Project: {project.get('name')}", f"Nama: {name}", f"Tanggal: {start} s/d {end}"
                          + (f" (zona waktu {tzname})" if tzname else " (UTC)"),
                          f"Dikirim ke Plane: {payload['start_date']} s/d {payload['end_date']}"],
                "check": {"name": name, "start": start, "end": end, "timezone": tzname}}

    def _members(self, cy, cycles, exclude_id=""):
        """key -> nama sprint (hanya sprint berjalan dan akan datang); tiket yang sudah 'terparkir' di satu sprint."""
        where = {}
        for c in cycles:
            if c["status"] in ("current", "upcoming") and c["id"] != exclude_id:
                items, _ = cy.items(c)
                for i in items:
                    where.setdefault(i["key"], c["name"])
        return where

    def _add(self, cy, project, a):
        keys = a.get("keys")
        if not isinstance(keys, list) or not keys or not all(isinstance(k, str) and k.strip() for k in keys):
            raise WriteRefused("pilih minimal satu tiket")
        keys = list(dict.fromkeys(k.strip() for k in keys))
        if len(keys) > MAX_ITEMS:
            raise WriteRefused(f"maksimal {MAX_ITEMS} tiket per penerapan; bagi jadi beberapa kali")
        cycles = cy.list(project)
        target = self._cycle(cycles, a.get("cycle_id"), "Sprint tujuan")
        blocked, skipped = [], []
        if target["status"] == "completed":
            blocked.append(f"{target['name']} sudah selesai; tidak bisa menambah tiket ke sprint yang sudah lewat")
        pname = project.get("name") or project.get("identifier")
        by_key = {i["key"]: i for i in self.tracker.items() if i.get("project") == pname}
        elsewhere = self._members(cy, cycles, exclude_id=target["id"])
        here = {i["key"] for i in cy.items(target)[0]}
        uids, lines = [], []
        for k in keys:
            it = by_key.get(k)
            if not it or not it.get("uid"):
                skipped.append(f"{k}: tidak ditemukan di project ini")
            elif it["group"] in OPEN:
                skipped.append(f"{k}: sudah {'selesai' if it['group'] == 'done' else 'dibatalkan'}")
            elif k in here:
                skipped.append(f"{k}: sudah ada di {target['name']}")
            elif k in elsewhere:
                skipped.append(f"{k}: sudah ada di {elsewhere[k]}; tidak dipindahkan otomatis (pakai 'Pindahkan sisa sprint')")
            else:
                uids.append(it["uid"])
                lines.append(f"{k}  {it.get('title') or ''}")
        if not uids:
            blocked.append("tidak ada tiket yang bisa ditambahkan")
        return {"endpoint": f"cycles/{target['id']}/cycle-issues/", "payload": {"issues": sorted(uids)},
                "blocked": blocked, "warnings": [], "skipped": skipped,
                "title": f"Masukkan {len(uids)} tiket ke {target['name']}", "lines": lines,
                "check": {"cycle_id": target["id"], "keys": [k for k in keys if by_key.get(k, {}).get("uid") in set(uids)]}}

    def _transfer(self, cy, project, a):
        cycles = cy.list(project)
        src = self._cycle(cycles, a.get("from_id"), "Sprint asal")
        dst = self._cycle(cycles, a.get("to_id"), "Sprint tujuan")
        blocked, warns = [], []
        if src["id"] == dst["id"]:
            blocked.append("sprint asal dan tujuan sama")
        if dst["status"] == "completed":
            blocked.append(f"{dst['name']} sudah selesai; tidak bisa dijadikan tujuan")
        items, _ = cy.items(src)
        left = [i for i in items if i["group"] not in OPEN]
        if not left:
            blocked.append(f"tidak ada tiket yang belum selesai di {src['name']}")
        have = {i["key"] for i in cy.items(dst)[0]}
        if any(i["key"] in have for i in left):
            warns.append("sebagian tiket tampaknya sudah ada di sprint tujuan")
        warns.append("Plane sendiri yang menentukan tiket mana yang 'belum selesai' (dokumentasinya tidak merinci). "
                     "Daftar tiket di atas adalah perkiraan MR Pilot dari status tiket; hasil sebenarnya dibaca ulang setelah diterapkan.")
        return {"endpoint": f"cycles/{src['id']}/transfer-issues/", "payload": {"new_cycle_id": dst["id"]},
                "blocked": blocked, "warnings": warns, "skipped": [],
                "title": f"Pindahkan sisa {src['name']} ke {dst['name']}",
                "lines": [f"{i['key']}  {i.get('title') or ''}" for i in left],
                "check": {"from_id": src["id"], "to_id": dst["id"], "keys": [i["key"] for i in left]}}

    # ------------------------------------------------------------ token
    def preview(self, args):
        plan = self.build(args)
        out = {k: plan[k] for k in ("action", "project", "title", "lines", "warnings", "blocked", "skipped")
               if k in plan}
        out["ok"] = not plan["blocked"]
        if out["ok"]:
            tok = secrets.token_urlsafe(24)
            with self._lock:
                now = time.time()
                self._pending = {t: v for t, v in self._pending.items() if v["exp"] > now}
                if len(self._pending) >= 50:
                    self._pending.pop(min(self._pending, key=lambda t: self._pending[t]["exp"]))
                self._pending[tok] = {"args": dict(args), "fp": plan["fingerprint"], "exp": now + TOKEN_TTL}
            out["token"], out["expires_in"] = tok, TOKEN_TTL
        return out

    # ------------------------------------------------------------ apply
    def apply(self, token):
        with self._lock:                    # sekali pakai: pratinjau yang sama tidak bisa diterapkan dua kali
            pend = self._pending.pop(str(token or ""), None)
        if not pend or pend["exp"] < time.time():
            raise WriteRefused("Pratinjau sudah kedaluwarsa atau sudah dipakai. Buat pratinjau baru.")
        plan = self.build(pend["args"])
        if plan["fingerprint"] != pend["fp"] or plan["blocked"]:
            raise WriteRefused("Keadaan di Plane berubah sejak pratinjau (atau tidak lagi memenuhi syarat). "
                               "Tidak ada yang ditulis; buat pratinjau baru.")
        cy, project = self._ctx(pend["args"])
        base = f"{cy._base(project['id'])}/{plan['endpoint']}"
        res = {"ok": False, "title": plan["title"], "message": "", "verify": [], "warnings": []}
        try:
            data = _post(cy.p.s, base, cy.p._h(), plan["payload"], cy.p.verify)
            res["ok"] = True
            res["verify"], res["warnings"], res["message"] = self._verify(cy, project, plan, data)
        except WriteUncertain as ex:
            res["message"], res["uncertain"] = str(ex), True
        except TrackerError as ex:
            res["message"] = str(ex)
        except Exception as ex:
            log.exception("tulis ke Plane")
            res["message"] = f"Gagal: {redact(ex)[:300]}"
        self._audit(plan, res)
        if self.on_change:
            self.on_change()
        return res

    def _verify(self, cy, project, plan, data):
        """Baca ulang dari Plane dan bandingkan dengan yang diminta. -> (baris cek, peringatan, pesan)."""
        chk, ok, warn = plan["check"], [], []
        try:
            if plan["action"] == "create_cycle":
                new = next((c for c in cy.list(project) if c["name"].strip().lower() == chk["name"].lower()), None)
                if not new:
                    warn.append("Sprint belum terlihat saat dibaca ulang; muat ulang halaman.")
                else:
                    ok.append(f"Terbaca di Plane: {new['name']}, {new['start']} s/d {new['end']}")
                    if (new["start"], new["end"]) != (chk["start"], chk["end"]):
                        warn.append(f"Tanggal di Plane ({new['start']} s/d {new['end']}) berbeda dari yang diminta "
                                    f"({chk['start']} s/d {chk['end']}). Perbaiki di Plane dan kabari agar format tanggalnya disesuaikan.")
                return ok, warn, f"Sprint '{chk['name']}' dibuat."
            if plan["action"] == "add_items":
                cyc = self._cycle(cy.list(project), chk["cycle_id"], "Sprint tujuan")
                now = {i["key"] for i in cy.items(cyc)[0]}
                miss = [k for k in chk["keys"] if k not in now]
                ok.append(f"{len(chk['keys']) - len(miss)} dari {len(chk['keys'])} tiket terbaca di {cyc['name']}")
                if miss:
                    warn.append("Belum terbaca di sprint tujuan: " + ", ".join(miss))
                return ok, warn, f"{len(chk['keys']) - len(miss)} tiket dimasukkan ke {cyc['name']}."
            cycles = cy.list(project)
            src, dst = self._cycle(cycles, chk["from_id"], "Sprint asal"), self._cycle(cycles, chk["to_id"], "Sprint tujuan")
            in_dst = {i["key"] for i in cy.items(dst)[0]}
            moved = [k for k in chk["keys"] if k in in_dst]
            ok.append(f"{len(moved)} dari {len(chk['keys'])} tiket yang diperkirakan kini terbaca di {dst['name']}")
            if len(moved) != len(chk["keys"]):
                warn.append("Tidak semua tiket perkiraan pindah; Plane punya aturan 'belum selesai' sendiri. Cek di Plane.")
            return ok, warn, f"Sisa {src['name']} dipindahkan ke {dst['name']}."
        except (TrackerError, WriteRefused) as ex:
            return ok, warn + [f"Permintaan berhasil, tetapi pembacaan ulang gagal: {ex}"], "Permintaan diterima Plane."

    def _audit(self, plan, res):
        detail = {"payload": plan["payload"], "verify": res.get("verify"), "warnings": res.get("warnings")}
        try:
            self.store.add_plane_write(plan["action"], plan["project_id"], plan["title"], json.dumps(detail, ensure_ascii=False),
                                       bool(res["ok"]), res["message"])
            self.store.add_event("plane", ("Plane: " if res["ok"] else "Plane GAGAL: ") + plan["title"],
                                 res["message"] or "; ".join(res.get("verify") or []),
                                 level="success" if res["ok"] else "error")
        except Exception:
            log.exception("catatan tulis Plane gagal disimpan")
        log.info("Plane write %s %s -> %s", plan["action"], plan["title"], "ok" if res["ok"] else res["message"])
