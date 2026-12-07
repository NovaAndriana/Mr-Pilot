"""Main loop: poll GitLab -> review -> Telegram buttons -> merge -> Teams."""
import json
import logging
import os
import queue
import threading
import time
from contextlib import contextmanager
from datetime import datetime

from .ai import AIManager
from .formatting import VERDICT_LABEL, build_messages, e, review_buttons
from .suggestions import post_findings, postable
from .gitlab_api import GitLab
from .quality import CodeQuality
from .reviewer import Reviewer, heuristic_flags
from .store import Store
from .teams import Teams
from .telegram_api import Telegram, TelegramError
from .util import redact, short_error

log = logging.getLogger("mr_pilot")

DONE = ("merged", "rejected", "closed")
# statuses that are retried on the next poll even when the head sha did not change
RETRY = ("waiting_bot", "error", "notify_failed", "unassigned", "closed")
PENDING = ("notified", "waiting_bot", "error", "notify_failed", "merging")


def mr_key(pid, iid):
    return f"{pid}:{iid}"


def now_str():
    return datetime.now().strftime("%d/%m %H:%M")


def mr_meta(mr):
    """MR fields kept for the dashboard."""
    author = mr.get("author") or {}
    asg = mr.get("assignees") or ([mr["assignee"]] if mr.get("assignee") else [])
    hp = mr.get("head_pipeline") or mr.get("pipeline") or {}
    return dict(project=((mr.get("references") or {}).get("full") or "").split("!")[0],
                author=author.get("name"), author_username=author.get("username"),
                source_branch=mr.get("source_branch"), target_branch=mr.get("target_branch"),
                pipeline=hp.get("status") or "none", mr_created_at=mr.get("created_at"),
                labels=json.dumps(mr.get("labels") or [], ensure_ascii=False),
                milestone=(mr.get("milestone") or {}).get("title") or "",
                description=(mr.get("description") or "")[:2000],
                assignees=json.dumps([{"username": a.get("username"), "name": a.get("name")}
                                      for a in asg if a.get("username")], ensure_ascii=False))


class Stop(BaseException):
    """Raised (outside critical sections) when SIGTERM/SIGINT asks the app to stop.
    BaseException (like KeyboardInterrupt) so generic `except Exception` handlers can't swallow it."""


class App:
    def __init__(self, cfg, dry_run=False, gl=None, tg=None, store=None):
        self.cfg = cfg
        self.dry = dry_run
        g, t = cfg["gitlab"], cfg["telegram"]
        self.gl = gl or GitLab(g["url"], g["token"], verify=g["verify_ssl"])
        self.tg = tg or Telegram(t["bot_token"], t["chat_id"], proxy=t.get("proxy"), api_base=t.get("api_base"))
        # dry-run uses a throwaway DB so a test run doesn't mark MRs as "already notified"
        self.store = store or Store(":memory:" if dry_run else cfg["storage"]["db_path"])
        self.allowed = set(t["allowed_user_ids"])
        self.ai = AIManager(cfg, self.store)
        self.reviewer = Reviewer(cfg, self.gl, self.ai)
        self.teams = Teams(cfg)
        self.quality = CodeQuality(cfg, self.gl, self.store, cfg.get("_base_dir", "."), self.ai)
        from .pipelines import PipelineWatcher
        self.pipes = PipelineWatcher(cfg, self.gl, self.store, self.ai, self.safe_send, self.event)
        self.ai.notify = self.safe_send  # quota alerts (80% / exhausted) go to Telegram
        from .digest import Digest
        self.digest = Digest(cfg, self.store, self.safe_send)
        from .merge_order import MergeOrder
        self.order = MergeOrder(cfg, self.gl, self.store)
        from .delivery import Delivery
        self.delivery = Delivery(cfg, self.store, self.ai, self.gl, self.safe_send, me=lambda: self.username)
        # Security + DORA read lots of GitLab data: they run on a background thread with their own HTTP
        # session, so a long first sync never delays a Merge tap. Their Telegram messages are queued and
        # sent from the main loop.
        from .dora import DoraCollector
        from .security import SecurityWatcher
        self._bg_out = queue.Queue()
        bg_gl = gl or GitLab(g["url"], g["token"], verify=g["verify_ssl"])
        self.security = SecurityWatcher(cfg, bg_gl, self.store, self._bg_send, self.event)
        self.dora = DoraCollector(cfg, bg_gl, self.store, self._bg_send, self.event)
        self._bg_thread = None
        self._last_tick = 0.0
        self.username = g.get("username") or None
        self.last_poll = 0.0
        self.last_prune = 0.0
        self.stop_requested = False
        self._critical = 0
        self._tg_backoff_until = 0.0
        self._tg_warned = 0.0
        self._tg_fail = 0
        self._tg_fail_logged = 0.0
        # Telegram has its own thread while running (run_forever): commands and button taps are answered
        # right away even during a long AI review. Heavy actions are queued to the main loop (_defer).
        self.tg_poll = self.tg if tg else Telegram(t["bot_token"], t["chat_id"], proxy=t.get("proxy"),
                                                   api_base=t.get("api_base"))
        self._threaded = False
        self._tg_thread = None
        self._actions = queue.Queue()
        self._busy = ""
        self.heartbeat_path = os.path.join(cfg.get("_base_dir", "."), ".heartbeat")

    # ------------------------------------------------------------- lifecycle
    @contextmanager
    def critical(self):
        """Work that must not be cut in half by SIGTERM (merge, posting a decision)."""
        self._critical += 1
        try:
            yield
        finally:
            self._critical -= 1

    def request_stop(self, *_):
        self.stop_requested = True
        if not self._critical:
            raise Stop()

    # ------------------------------------------------------- telegram thread
    def _defer(self, fn, *a, **kw):
        """Run now (tests, one-off commands) or, while the Telegram thread is active, queue it for the main
        loop so only one thread touches an MR at a time."""
        if not self._threaded:
            return fn(*a, **kw)
        if self._busy:
            self.safe_send(f"⏳ MR Pilot sedang {e(self._busy)}. Perintah Anda dijalankan setelah selesai.")
        self._actions.put((fn, a, kw))

    def _run_actions(self, wait=0.0):
        first = True
        while True:
            try:
                fn, a, kw = self._actions.get(timeout=wait) if (first and wait) else self._actions.get_nowait()
            except queue.Empty:
                return
            first = False
            try:
                fn(*a, **kw)
            except Stop:
                raise
            except Exception as ex:
                log.exception("Aksi Telegram gagal")
                self.safe_send(f"⚠️ Error: {e(short_error(ex))}")

    def _tg_loop(self):
        while not self.stop_requested:
            try:
                self.poll_telegram(25)
            except Exception as ex:  # never let the thread die
                self._tg_failed(short_error(ex))
                time.sleep(5)

    def _ensure_tg_thread(self):
        if self._tg_thread and self._tg_thread.is_alive():
            return
        if self._tg_thread:
            log.warning("Thread Telegram berhenti, dijalankan ulang.")
        self._tg_thread = threading.Thread(target=self._tg_loop, name="mrp-telegram", daemon=True)
        self._tg_thread.start()

    def watch(self):
        w = self.cfg["gitlab"].get("watch") or ["reviewer", "assignee"]
        if self.cfg["gitlab"].get("also_assigned_to_me") and "assignee" not in w:
            w = list(w) + ["assignee"]
        return w

    def my_roles(self, mr):
        """Which watched roles I have on this MR: ['Reviewer', 'Assignee']."""
        me, w, roles = self.username, self.watch(), []
        if "reviewer" in w and any(r.get("username") == me for r in (mr.get("reviewers") or [])):
            roles.append("Reviewer")
        if "assignee" in w and (any(a.get("username") == me for a in (mr.get("assignees") or []))
                                or (mr.get("assignee") or {}).get("username") == me):
            roles.append("Assignee")
        return roles

    def ensure_user(self):
        if not self.username:
            self.username = self.gl.me()["username"]
        if self.store.kv_get("gitlab_user") != self.username:
            self.store.kv_set("gitlab_user", self.username)
        return self.username

    def event(self, type_, title, detail="", key=None, level="info"):
        try:
            self.store.add_event(type_, redact(title), redact(detail), key, level)
        except Exception:
            log.exception("gagal simpan event")

    def heartbeat(self):
        now = time.time()
        if now - getattr(self, "_hb_last", 0) < 10:  # every loop pass; one fsync'd write per 10s is plenty
            return
        self._hb_last = now
        try:
            with open(self.heartbeat_path, "w") as f:
                f.write(str(int(time.time())))
        except OSError:
            pass
        self.store.kv_set("heartbeat", time.time())

    def recover(self):
        """After a crash/kill: MRs left in 'merging' are re-checked against GitLab."""
        for rec in self.store.by_status("merging"):
            key = mr_key(rec["project_id"], rec["iid"])
            try:
                mr = self.gl.get_mr(rec["project_id"], rec["iid"])
            except Exception as ex:
                log.warning("recover %s: %s", key, short_error(ex))
                continue
            state = mr.get("state")
            if state == "merged":
                self.store.upsert(key, status="merged", decided_at=time.time())
                self.event("merged", f"!{rec['iid']} ternyata sudah merged (dipulihkan setelah restart)", "", key,
                           "success")
                self._finish_card(rec, f"<b>✅ Merged</b> · {now_str()} · <i>dipulihkan setelah restart</i>")
            elif state == "closed":
                self.store.upsert(key, status="closed", decided_at=time.time())
            else:
                self.store.upsert(key, status="notified")
                self.safe_send(f"⚠️ Merge !{rec['iid']} terputus (MR Pilot sempat berhenti). "
                               f"MR masih terbuka, silakan tap Merge lagi.")

    def _bg_send(self, text, **kw):
        self._bg_out.put((text, kw))

    def _drain_bg(self):
        while True:
            try:
                text, kw = self._bg_out.get_nowait()
            except queue.Empty:
                return
            self.safe_send(text, **kw)

    def start_background(self):
        if self._bg_thread or not (self.security.enabled or self.dora.enabled):
            return

        def loop():
            while not self.stop_requested:
                for name, job in (("keamanan", self.security), ("DORA", self.dora)):
                    try:
                        job.tick()
                    except Exception as ex:
                        log.warning("Sinkron %s gagal: %s", name, short_error(ex))
                        log.debug("detail", exc_info=True)
                for _ in range(5):
                    if self.stop_requested:
                        return
                    time.sleep(1)
        self._bg_thread = threading.Thread(target=loop, name="mrp-security-dora", daemon=True)
        self._bg_thread.start()

    def run_forever(self):
        self.ensure_user()
        self.recover()
        self.start_background()
        self.event("system", "MR Pilot aktif", f"Memantau MR untuk @{self.username}")
        interval = int(self.cfg["gitlab"]["poll_interval_seconds"])
        log.info("MR Pilot jalan untuk @%s (cek tiap %ss)", self.username, interval)
        if self.cfg["telegram"].get("startup_message"):
            self.safe_send(f"🟢 MR Pilot aktif, memantau MR untuk <b>@{e(self.username)}</b>.")
        self._threaded = True
        while not self.stop_requested:
            self.heartbeat()
            self._ensure_tg_thread()
            if time.time() - self.last_poll >= interval:
                self.last_poll = time.time()
                try:
                    self.poll_gitlab()
                    self.store.kv_set("last_poll_ok", time.time())
                    self.store.kv_del("last_poll_error")
                except Stop:
                    raise
                except Exception as ex:
                    msg = short_error(ex)
                    log.warning("Gagal cek GitLab: %s", msg)
                    log.debug("detail", exc_info=True)
                    self.store.kv_set("last_poll_error", f"{time.strftime('%H:%M')} {msg}")
                    self.event("error", "Gagal cek GitLab", msg, level="error")
            if time.time() - self._last_tick >= 60:
                self._last_tick = time.time()
                try:
                    self.digest.tick()
                except Stop:
                    raise
                except Exception as ex:
                    log.warning("Ringkasan/pengingat gagal: %s", short_error(ex))
                try:
                    self.delivery.weekly_tick(url=self._dash_url("/delivery"))
                except Stop:
                    raise
                except Exception as ex:
                    log.warning("Laporan delivery mingguan gagal: %s", short_error(ex))
            if time.time() - self.last_prune > 86400:
                self.last_prune = time.time()
                try:
                    n = self.store.prune()
                    if n:
                        log.info("Pembersihan data lama: %s baris", n)
                except Exception:
                    log.exception("prune gagal")
            if time.time() - getattr(self, "_last_tsnap", 0) > 6 * 3600:
                self._last_tsnap = time.time()
                try:
                    from .tracker import Tracker
                    n = Tracker(self.cfg, self.store).snapshot_today()
                    if n:
                        log.info("Snapshot tracker harian: %s tiket", n)
                    c = Tracker(self.cfg, self.store).snapshot_cycles()
                    if c:
                        log.info("Snapshot sprint Plane: %s cycle", c)
                except Exception as ex:
                    log.warning("Snapshot tracker harian gagal: %s", short_error(ex))
            self._drain_bg()
            if self._threaded:
                self._run_actions(wait=2.0)
            else:
                self.poll_telegram(interval)

    def poll_telegram(self, interval):
        if time.time() < self._tg_backoff_until:
            time.sleep(max(0.0, min(5, self._tg_backoff_until - time.time())))
            return
        try:
            self.handle_updates(timeout=max(1, min(25, interval)))
        except Stop:
            raise
        except TelegramError as ex:
            if ex.is_conflict:
                # same bot token polled elsewhere (e.g. PC + server): explain once, back off
                if time.time() - self._tg_warned > 600:
                    self._tg_warned = time.time()
                    log.error("Bot Telegram yang sama sedang dipakai MR Pilot lain (409). Matikan salah satu: "
                              "PC atau server. Tombol Telegram tidak akan berfungsi di instance ini.")
                    self.event("error", "Bot Telegram dipakai instance lain",
                               "Matikan MR Pilot di PC atau di server; hanya satu yang boleh jalan.", level="error")
                self._tg_backoff_until = time.time() + 30
                self.store.kv_set("tg_last_error", f"{time.strftime('%H:%M')} bot dipakai instance lain (409)")
            else:
                self._tg_failed(str(ex))
        except Exception as ex:
            self._tg_failed(short_error(ex))
        else:
            if self._tg_fail:
                log.info("Telegram tersambung lagi setelah %s kali gagal.", self._tg_fail)
                self._tg_fail = 0
            self.store.kv_set("tg_last_ok", time.time())
            self.store.kv_del("tg_last_error")

    def _tg_failed(self, msg):
        """Network/API trouble: exponential backoff (5s..60s), log the first failure and then every 10 min."""
        self._tg_fail += 1
        self.store.kv_set("tg_last_error", f"{time.strftime('%H:%M')} {msg}"[:200])
        if self._tg_fail == 1 or time.time() - self._tg_fail_logged > 600:
            self._tg_fail_logged = time.time()
            log.warning("Telegram: %s (dicoba ulang otomatis)", msg)
        self._tg_backoff_until = time.time() + min(5 * 2 ** (self._tg_fail - 1), 60)

    # ------------------------------------------------------------- Telegram io
    def _dash_url(self, path):
        base = str((self.cfg.get("dashboard") or {}).get("public_url") or "").rstrip("/")
        return base + path if base else ""

    def safe_send(self, text, **kw):
        if self.dry:
            print("[TELEGRAM]", text)
            return 0
        try:
            return self.tg.send(text, **kw)
        except Exception as ex:
            log.warning("Gagal kirim Telegram: %s", short_error(ex))
            return 0

    def safe_edit(self, msg_id, text, buttons=None):
        if self.dry:
            print("[TELEGRAM EDIT]", text)
            return
        if not msg_id:  # original card never arrived: send the new state instead
            self.safe_send(text, buttons=buttons) if buttons else self.safe_send(text)
            return
        try:
            self.tg.edit(msg_id, text, buttons)
        except Exception as ex:
            log.warning("Gagal edit pesan Telegram (%s), kirim pesan baru", short_error(ex))
            self.safe_send(text)

    def _finish_card(self, rec, line):
        """Append the final state to the MR card (buttons removed) and remember the new text."""
        text = (rec.get("tg_text") or f"<b>!{rec['iid']}</b> {e(rec.get('title'))}") + "\n\n" + line
        self.safe_edit(rec.get("tg_msg_id"), text)
        self.store.upsert(mr_key(rec["project_id"], rec["iid"]), tg_text=text)

    # --------------------------------------------------------------- GitLab
    def poll_gitlab(self):
        g = self.cfg["gitlab"]
        me = self.ensure_user()
        mrs = self.gl.list_review_mrs(me, watch=self.watch())
        projects = set(g.get("projects") or [])
        seen = set()
        for m in mrs:
            if self.stop_requested:
                break
            if g.get("skip_draft") and (m.get("draft") or m.get("work_in_progress")):
                continue
            if (m.get("author") or {}).get("username") == me:
                continue
            proj = ((m.get("references") or {}).get("full") or "").split("!")[0]
            if projects and proj not in projects:
                continue
            key = mr_key(m["project_id"], m["iid"])
            seen.add(key)
            rec = self.store.get(key)
            if rec and rec["sha"] == m["sha"]:
                if rec["status"] == "merging":
                    continue
                if rec["status"] not in RETRY:
                    continue
                if rec["status"] in ("error", "notify_failed") and (rec.get("attempts") or 0) >= 5:
                    continue
            self._run_actions()  # Merge/Tolak taps that arrived meanwhile don't wait for the whole list
            self._busy = f"mereview !{m['iid']}"
            try:
                self.process(m["project_id"], m["iid"], rec)
            except Stop:
                raise
            except Exception as ex:
                msg = short_error(ex)
                log.warning("Gagal proses MR %s: %s", key, msg)
                log.debug("detail", exc_info=True)
                attempts = ((rec.get("attempts") or 0) + 1) if rec and rec["sha"] == m["sha"] else 1
                self.store.upsert(key, project_id=m["project_id"], iid=m["iid"], sha=m["sha"],
                                  title=m.get("title"), web_url=m.get("web_url"), status="error",
                                  attempts=attempts)
                if attempts in (1, 5):
                    self.safe_send(f"⚠️ Gagal memproses {e(m.get('web_url'))}: {e(msg)}"
                                   + ("\n<i>Berhenti mencoba sampai ada commit baru.</i>" if attempts == 5 else ""))
                self.event("error", f"Gagal memproses !{m['iid']}", msg, key, "error")
            finally:
                self._busy = ""
        self.sync_closed(seen)
        self.pipes.check_all()

    def process(self, pid, iid, rec=None, force_llm=False, header=None):
        key = mr_key(pid, iid)
        mr = self.gl.get_mr(pid, iid)
        if mr.get("state") != "opened":
            self.store.upsert(key, status="merged" if mr.get("state") == "merged" else "closed",
                              decided_at=time.time(), merged_at=mr.get("merged_at"))
            return
        same_sha = bool(rec and rec.get("sha") == mr["sha"])
        first_seen = rec["first_seen"] if same_sha and rec.get("first_seen") else time.time()
        review = self.reviewer.review(mr, first_seen, force_llm=force_llm)
        base = dict(project_id=pid, iid=iid, sha=mr["sha"], title=mr.get("title"),
                    web_url=mr.get("web_url"), first_seen=first_seen, **mr_meta(mr))
        if not rec:
            self.event("mr_new", f"MR baru !{iid}: {mr.get('title')}",
                       f"oleh {base['author']} → {base['target_branch']}", key)
        elif not same_sha:
            self.event("mr_updated", f"Commit baru di !{iid}", mr.get("title") or "", key)
        if review is None:
            if not rec or rec.get("status") != "waiting_bot" or not same_sha:
                self.event("waiting", f"!{iid} menunggu komentar bot review", "", key)
                # tell the lead right away; the full card follows when the bot review is in
                roles = self.my_roles(mr)
                self.safe_send(f"🕒 <b>MR {'diperbarui' if rec and not same_sha else 'baru'}</b> "
                               f"<a href=\"{e(mr.get('web_url'), True)}\">!{iid}</a> {e(mr.get('title'))}\n"
                               f"👤 {e(base['author'])}" + (f" · Anda: {e(', '.join(roles))}" if roles else "")
                               + f"\n<i>Menunggu komentar bot AI review (maks {int(self.cfg['review']['bot']['wait_minutes'])}"
                               f" menit). Kartu dengan tombol Merge/Tolak menyusul.</i>")
            self.store.upsert(key, status="waiting_bot", **base)
            log.info("MR %s menunggu komentar bot review", key)
            return
        quality = None
        if self.quality.enabled:
            try:
                quality = self.quality.run(mr, dry=self.dry)
                c = quality["counts"]
                lvl = "error" if c["error"] else ("warning" if c["warning"] else "success")
                self.event("quality", f"Standar kode !{iid}: {c['error']} error, {c['warning']} warning, "
                           f"{c['info']} info", f"{quality['posted']} komentar baru di GitLab", key, lvl)
                self._threads_event(iid, key, quality.get("threads"))
            except Stop:
                raise
            except Exception as ex:
                log.warning("Code quality gagal untuk %s: %s", key, short_error(ex))
                self.event("error", f"Cek standar kode gagal !{iid}", short_error(ex), key, "error")
        elif not same_sha and not self.dry:
            # code-standard check off: still follow up the review comments the team may have fixed
            try:
                th = self.quality.threads.reconcile(
                    mr, self.gl.get_diffs(pid, iid),
                    adopt=(self.cfg["code_quality"].get("report") or {}).get("follow_up_existing", True))
                self._threads_event(iid, key, th)
                quality = {"threads": th} if th.get("fixed") or th.get("open") else None
            except Exception as ex:
                log.info("cek ulang komentar !%s: %s", iid, short_error(ex))
        order = None
        if self.order.enabled:
            closed = self.order.followup(mr) if not self.dry else []
            if closed:
                self.event("fixed", f"!{iid} sudah disesuaikan setelah merge MR lain", "", key, "success")
            order = self.order.check(mr)
            if order is not None:
                order["affected_by"] = self.order.affected_by(pid, iid)
                if any(r["level"] == "high" for r in order["relations"]):
                    self.event("order", f"!{iid}: perhatikan urutan merge",
                               order["relations"][0]["reason"], key, "warning")
        if header is None:
            is_update = bool(rec and rec.get("tg_msg_id") and not same_sha)
            header = "🔄 MR diperbarui (ada commit baru)" if is_update else "🔔 MR baru untuk direview"
            roles = self.my_roles(mr)
            if roles:
                header += f" · Anda: {', '.join(roles)}"
        # retire the old Telegram card for this MR (buttons removed)
        if rec and rec.get("tg_msg_id") and rec.get("tg_text") and rec.get("status") not in ("notify_failed",):
            self.safe_edit(rec["tg_msg_id"], rec["tg_text"] + "\n\n<i>↪️ Diganti review terbaru di bawah.</i>")
        flags = heuristic_flags(mr, self.cfg) + list(review.get("flags") or [])
        detail, text = build_messages(mr, review, flags, header, quality, order)
        if detail:
            self.safe_send(detail)
        pf_mode = self.cfg["review"]["llm"].get("post_findings", "manual")
        msg_id = self.safe_send(text, buttons=review_buttons(pid, iid, mr["web_url"],
                                                             self.cfg["merge"]["source_branch"],
                                                             suggest=pf_mode != "off" and bool(postable(review))))
        if not msg_id and not self.dry:
            # Telegram unreachable: keep the review, retry the card on the next poll
            attempts = ((rec.get("attempts") or 0) + 1) if same_sha and rec else 1
            self.store.upsert(key, status="notify_failed", review=review, tg_msg_id=0, tg_text=text,
                              attempts=attempts, verdict=review["verdict"], quality=quality, **base)
            self.event("error", f"Kartu !{iid} gagal dikirim ke Telegram", "dicoba lagi otomatis", key, "error")
            return
        self.store.upsert(key, status="notified", review=review, tg_msg_id=msg_id,
                          tg_text=text, attempts=0, notified_at=time.time(), verdict=review["verdict"], quality=quality, **base)
        self.event("review", f"Review !{iid} selesai: {VERDICT_LABEL.get(review['verdict'], review['verdict'])}",
                   review.get("summary", "")[:300], key,
                   {"APPROVE": "success", "REQUEST_CHANGES": "error"}.get(review["verdict"], "warning"))
        log.info("MR %s dinotifikasi (verdict %s)", key, review["verdict"])
        if pf_mode == "auto" and not self.dry:
            n, ok, _ = post_findings(self.gl, self.store, mr, review, severities=("blocker", "major"))
            if n:
                self.event("review", f"{n} saran dikirim ke !{iid}", f"{ok} bisa langsung di-Apply", key)

    def after_merge(self, mr):
        """Another MR just landed: tell Nova (and the authors) which open MRs will now fail or conflict."""
        if not self.order.enabled or self.dry:
            return
        try:
            affected = self.order.after_merge(mr)
        except Exception as ex:
            log.warning("cek MR terdampak: %s", short_error(ex))
            return
        if not affected:
            return
        comment = (self.cfg.get("merge_order") or {}).get("comment_on_affected", True)
        posted = self.order.record_affected(mr, affected, comment=comment)
        lines = [f"🔀 <b>!{mr['iid']} sudah di-merge ke <code>{e(mr.get('target_branch'))}</code>.</b> "
                 f"MR berikut kemungkinan error/conflict sekarang:"]
        for a in affected[:6]:
            lines.append(f"• <a href=\"{e(a['web_url'], True)}\">!{a['iid']}</a> {e(a['title'])}"
                         + (f" ({e(a['author'])})" if a.get("author") else ""))
            for r in a["relations"][:2]:
                lines.append(f"   {e(r['reason'])}")
        if posted:
            lines.append(f"<i>{posted} author sudah saya beri tahu lewat komentar di MR-nya untuk rebase.</i>")
        self.safe_send("\n".join(lines))
        for a in affected:
            self.event("order", f"!{a['iid']} terdampak merge !{mr['iid']}",
                       a["relations"][0]["reason"], mr_key(a["project_id"], a["iid"]), "warning")

    def _order_hint(self, pid, iid):
        info = self.order.affected_by(pid, iid) if self.order.enabled else None
        if not info:
            return ""
        return (f"\n🔀 Kemungkinan karena !{info['merged']} ({e(info.get('merged_title') or '')}) sudah di-merge "
                f"duluan: " + e("; ".join(info.get("reasons") or [])[:400]))

    def _threads_event(self, iid, key, th):
        if th and th.get("fixed"):
            self.event("fixed", f"!{iid}: {len(th['fixed'])} catatan sudah diperbaiki",
                       f"{th['open']} masih terbuka" if th.get("open") else "semua catatan beres", key, "success")

    def sync_closed(self, open_keys):
        """MRs merged/closed outside the bot, or where I'm no longer reviewer: update card and status."""
        for rec in self.store.by_status("notified", "waiting_bot", "error", "notify_failed"):
            key = mr_key(rec["project_id"], rec["iid"])
            if key in open_keys:
                continue
            try:
                mr = self.gl.get_mr(rec["project_id"], rec["iid"])
            except Exception:
                continue
            state = mr.get("state")
            if state == "opened":
                still_mine = bool(self.my_roles(mr))
                if not still_mine and ("reviewers" in mr or "assignees" in mr):
                    self.store.upsert(key, status="unassigned")
                    self.event("closed", f"!{rec['iid']} tidak lagi di-assign ke Anda", rec.get("title") or "", key)
                    self._finish_card(rec, "<i>ℹ️ Anda tidak lagi reviewer MR ini.</i>")
                continue  # draft / filtered: keep as is
            self.store.upsert(key, status="merged" if state == "merged" else "closed", decided_at=time.time())
            self.event("closed", f"!{rec['iid']} {state} di luar MR Pilot", rec.get("title") or "", key)
            if state == "merged":
                self.after_merge(mr)
            if rec.get("tg_text"):
                self._finish_card(rec, f"<i>ℹ️ MR sudah {e(state)} di luar MR Pilot ({now_str()}).</i>")

    # -------------------------------------------------------------- Telegram
    def handle_updates(self, timeout=25):
        offset = int(self.store.kv_get("tg_offset", 0) or 0)
        for u in self.tg_poll.get_updates(offset, timeout):
            # at-most-once: never re-run a Merge tap after a crash
            self.store.kv_set("tg_offset", u["update_id"] + 1)
            try:
                if "callback_query" in u:
                    self.on_callback(u["callback_query"])
                elif "message" in u:
                    self.on_message(u["message"])
            except Stop:
                raise
            except Exception as ex:
                log.exception("Gagal proses update Telegram")
                self.safe_send(f"⚠️ Error: {e(short_error(ex))}")

    def on_callback(self, cb):
        cid = cb.get("id")
        if (cb.get("from") or {}).get("id") not in self.allowed:
            self.tg.answer(cid, "Tidak diizinkan")
            log.warning("Tombol ditekan oleh user tidak dikenal: %s", (cb.get("from") or {}).get("id"))
            return
        try:
            action, pid, iid = (cb.get("data") or "").split("|")
            pid, iid = int(pid), int(iid)
        except ValueError:
            self.tg.answer(cid, "Tombol tidak dikenal")
            return
        msg_id = (cb.get("message") or {}).get("message_id")
        rec = self.store.get(mr_key(pid, iid))
        if not rec:
            self.tg.answer(cid, "Data MR tidak ditemukan")
            return
        if action in ("m", "md", "mf", "mfd", "x", "ps") and rec["status"] in DONE + ("merging",):
            label = {"merged": "sudah di-merge", "rejected": "sudah ditolak", "closed": "sudah ditutup",
                     "merging": "sedang diproses"}[rec["status"]]
            self.tg.answer(cid, f"MR ini {label}")
            return
        if action in ("m", "md"):
            self.tg.answer(cid, "Memproses merge…")
            self._defer(self.do_merge, rec, confirmed=False, delete_branch=self.want_delete(action))
        elif action in ("mf", "mfd"):
            self.tg.answer(cid, "Merge…")
            self._defer(self.do_merge, rec, confirmed=True, confirm_msg_id=msg_id,
                        delete_branch=self.want_delete(action))
        elif action == "c":
            self.tg.answer(cid, "Dibatalkan")
            self.safe_edit(msg_id, "Merge dibatalkan.")
        elif action == "x":
            self.tg.answer(cid)
            self.ask_reject_reason(rec)
        elif action == "ps":
            self.tg.answer(cid, "Mengirim saran…")
            self._defer(self.send_suggestions, rec)
        elif action == "rr":
            self.tg.answer(cid, "Review ulang…")
            self._defer(lambda: self.process(pid, iid, rec, force_llm=self.reviewer.llm_available(),
                                             header="🔁 Review ulang"))
        else:
            self.tg.answer(cid, "Tombol tidak dikenal")

    def on_message(self, msg):
        if (msg.get("from") or {}).get("id") not in self.allowed:
            return
        text = (msg.get("text") or "").strip()
        reply = msg.get("reply_to_message")
        if reply:
            key = self.store.kv_get(f"reject:{reply.get('message_id')}")
            if key:
                self._defer(self.finish_reject, self.store.get(key), text, reply.get("message_id"))
                return
        cmd = text.split()[0].split("@")[0].lower() if text else ""
        if cmd in ("/start", "/help"):
            self.safe_send("<b>MR Pilot</b>\n/status: MR yang menunggu keputusan\n"
                           "/cek: cek GitLab sekarang\n/digest: ringkasan sekarang\n/kuota: pemakaian AI\n"
                           "/keamanan: temuan SAST & secret\n/dora: performa delivery tim\n"
                           "/delivery: pekerjaan tim minggu ini (/delivery lalu · bulan · bulanlalu)\n"
                           "/sprint: sprint Plane yang berjalan (progres, tiket perlu perhatian)\n\n"
                           "Kartu MR punya tombol Merge, Tolak, Review ulang, Kirim saran ke MR, dan Buka MR.")
        elif cmd == "/status":
            pend = self.store.by_status("notified", "waiting_bot", "error", "notify_failed")
            if not pend:
                self.safe_send("Tidak ada MR yang menunggu. 👍")
            else:
                lines = ["<b>Menunggu keputusan:</b>"]
                for r in pend[:40]:
                    v = (r.get("review") or {}).get("verdict", "")
                    lines.append(f"• <a href=\"{e(r['web_url'], True)}\">!{r['iid']}</a> {e(r['title'])} "
                                 f"[{e(r['status'])}{' · ' + VERDICT_LABEL.get(v, v) if v else ''}]")
                self.safe_send("\n".join(lines))
        elif cmd == "/kuota":
            self.safe_send(self.ai.quota_report())
        elif cmd == "/keamanan":
            self.safe_send(self.security.report())
        elif cmd == "/dora":
            self.safe_send(self.dora.report())
        elif cmd in ("/delivery", "/laporan"):
            arg = text.split()[1].lower() if len(text.split()) > 1 else ""
            kind = {"lalu": "last_week", "bulan": "this_month", "bulanlalu": "last_month"}.get(arg, "this_week")
            self._defer(lambda: self.safe_send(self.delivery.text(self.delivery.build(kind),
                                                                  url=self._dash_url("/delivery"))))
        elif cmd == "/sprint":
            self._defer(self._send_sprint)
        elif cmd == "/digest":
            self._defer(self.digest.send_digest)
        elif cmd == "/cek":
            self._defer(self._cek_now)

    def _send_sprint(self):
        """/sprint: angka yang sama dengan halaman Sprint di dashboard (satu SprintBoard, cache 5 menit)."""
        from .sprint import SprintBoard, sprint_text
        from .tracker import Tracker
        try:
            if getattr(self, "_sprintboard", None) is None:
                self._sprintboard = SprintBoard(self.cfg, self.store, Tracker(self.cfg, self.store))
            self.safe_send(sprint_text(self._sprintboard.build(), url=self._dash_url("/sprint")))
        except Exception as ex:
            log.exception("/sprint gagal")
            self.safe_send(f"Gagal membaca sprint: {e(str(ex))}")

    def _cek_now(self):
        self.last_poll = time.time()
        self.poll_gitlab()
        self.safe_send("Selesai cek GitLab.")

    # ----------------------------------------------------------------- merge
    def pipeline_ok(self, mr):
        m = self.cfg["merge"]
        hp = mr.get("head_pipeline") or mr.get("pipeline")
        if not hp:
            return bool(m["allow_no_pipeline"]), "MR tidak punya pipeline."
        st = hp.get("status")
        if st == "success" or not m["require_pipeline_success"]:
            return True, ""
        if st in ("running", "pending", "created", "waiting_for_resource", "preparing", "scheduled"):
            return False, f"Pipeline masih <b>{e(st)}</b>. Tap Merge lagi setelah selesai."
        return False, f"Pipeline <b>{e(st)}</b>, merge ditahan."

    def want_delete(self, action):
        """Delete the source branch? Only when explicitly chosen (md/mfd) or configured `delete`."""
        sb = self.cfg["merge"]["source_branch"]
        if sb == "keep":
            return False
        return sb == "delete" or action in ("md", "mfd")

    def do_merge(self, rec, confirmed=False, confirm_msg_id=None, delete_branch=False):
        pid, iid = rec["project_id"], rec["iid"]
        mcfg = self.cfg["merge"]
        verdict = (rec.get("review") or {}).get("verdict", "UNKNOWN")
        reasons = []
        if mcfg["confirm_if_not_approved"] and verdict != "APPROVE":
            reasons.append(f"Verdict review: {VERDICT_LABEL.get(verdict, verdict)}")
        q_err = ((rec.get("quality") or {}).get("counts") or {}).get("error", 0)
        if mcfg.get("confirm_if_quality_errors") and q_err:
            reasons.append(f"Standar kode: ❌ {q_err} error")
        if mcfg.get("confirm_if_open_threads", True) and not confirmed:
            try:
                op = self.quality.threads.open_threads(pid, iid)
            except Exception as ex:
                log.info("cek thread terbuka !%s: %s", iid, short_error(ex))
                op = []
            if op:
                first = (op[0].get("message") or op[0].get("title") or "").strip()
                reasons.append(f"Masih ada {len(op)} catatan error/risiko di GitLab yang belum diperbaiki"
                               + (f", mis. {first[:120]}" if first else ""))
        sec = self.security.mr_result(pid, iid, rec.get("sha"))
        if mcfg.get("confirm_if_security", True) and sec and sec.get("serious"):
            reasons.append(f"Keamanan: temuan baru dari MR ini ({sec['summary']})")

        mr = self.gl.get_mr(pid, iid)
        key = mr_key(pid, iid)
        if mr.get("state") != "opened":
            self.store.upsert(key, status="merged" if mr.get("state") == "merged" else "closed",
                              decided_at=time.time(), merged_at=mr.get("merged_at"))
            self._finish_card(rec, f"<i>ℹ️ MR sudah {e(mr.get('state'))}.</i>")
            return
        if mr["sha"] != rec["sha"]:
            self.safe_send(f"🔄 Ada commit baru di !{iid} sejak direview. Saya review ulang dulu.")
            self.process(pid, iid, rec)
            return
        if mr.get("has_conflicts"):
            self.safe_send(f"⛔ !{iid} punya conflict, tidak bisa di-merge.")
            return
        if mr.get("draft") or mr.get("work_in_progress"):
            self.safe_send(f"⛔ !{iid} masih Draft, tidak bisa di-merge.")
            return
        ok, reason = self.pipeline_ok(mr)
        if not ok:
            self.safe_send(f"⏸️ !{iid}: {reason}"
                           + ("\n<i>Saya kabari begitu pipeline hijau.</i>" if "masih" in reason else ""))
            if "masih" in reason:
                self.store.kv_set(f"wait_green:{key}", 1)
            return
        if mcfg.get("confirm_if_order", True) and self.order.enabled and not confirmed:
            od = self.order.check(mr) or {}
            from .merge_order import must_wait
            for r in must_wait(od.get("relations") or [], iid)[:2]:
                reasons.append(f"Urutan merge: !{r['first']} sebaiknya di-merge dulu ({r['reason']})")
            for r in [x for x in od.get("relations") or [] if x["first"] is None and x["level"] == "high"][:2]:
                reasons.append(f"Bentrok dengan !{r['other']}: {r['reason']}")
        # blocking checks first, then ask: no point confirming a merge that cannot happen yet
        if reasons and not confirmed:
            self.safe_send(f"<b>!{iid}</b> " + "\n".join(e(r) for r in reasons) + "\nYakin tetap merge?",
                           buttons=[[("⚠️ Ya, tetap merge" + (" + hapus branch" if delete_branch else ""),
                                      f"{'mfd' if delete_branch else 'mf'}|{pid}|{iid}"),
                                     ("Batal", f"c|{pid}|{iid}")]])
            return
        if confirm_msg_id:
            self.safe_edit(confirm_msg_id, f"Merge !{iid} diproses…")
        if self.dry:
            print(f"[DRY RUN] akan merge {key}")
            return

        with self.critical():
            if mcfg["approve_before_merge"]:
                try:
                    r = self.gl.approve(pid, iid, mr["sha"])
                    if r.status_code not in (200, 201, 401):
                        log.info("approve !%s -> HTTP %s", iid, r.status_code)
                except Exception as ex:
                    log.warning("approve gagal (diabaikan): %s", short_error(ex))

            self.store.upsert(key, status="merging")
            try:
                if not delete_branch and mr.get("force_remove_source_branch"):
                    # the MR's own "Delete source branch" checkbox would delete it anyway: switch it off
                    try:
                        self.gl.set_remove_source_branch(pid, iid, False)
                    except Exception as ex:
                        log.warning("tidak bisa mematikan 'hapus source branch' di !%s: %s", iid, short_error(ex))
                r = self.gl.merge(pid, iid, sha=mr["sha"], remove_source_branch=delete_branch,
                                  squash=mcfg["squash"])
            except Exception as ex:
                # the request may or may not have reached GitLab: check the real state instead of guessing
                log.warning("merge !%s: %s", iid, short_error(ex))
                try:
                    state = self.gl.get_mr(pid, iid).get("state")
                except Exception:
                    state = None
                if state != "merged":
                    self.store.upsert(key, status="notified")
                    self.safe_send(f"⛔ Merge !{iid} gagal: {e(short_error(ex))}. Silakan coba lagi.")
                    self.event("error", f"Merge !{iid} gagal", short_error(ex), key, "error")
                    return
                body = self.gl.get_mr(pid, iid)
            else:
                try:
                    body = r.json()
                except ValueError:
                    body = {}
                if not isinstance(body, dict):
                    body = {}
                if r.status_code != 200 or body.get("state") != "merged":
                    self.store.upsert(key, status="notified")
                    msg = body.get("message") or body.get("error") or ""
                    if isinstance(msg, (list, dict)):
                        msg = str(msg)
                    if r.status_code == 200:
                        msg = f"state = {body.get('state')} (mungkin merge train / auto-merge)"
                    hint = {401: "token tidak punya akses", 403: "Anda tidak punya izin merge di project ini",
                            405: "MR belum bisa di-merge (approval wajib, diskusi belum resolved, atau draft)",
                            406: "ada conflict / branch tidak bisa di-merge", 409: "SHA berubah, ada commit baru",
                            422: "branch tidak bisa di-merge"}.get(r.status_code, "")
                    why = self._order_hint(pid, iid)
                    self.safe_send(f"⛔ Merge !{iid} gagal (HTTP {r.status_code}): {e(msg)}"
                                   + (f"\n<i>{e(hint)}</i>" if hint else "") + why)
                    self.event("error", f"Merge !{iid} gagal", f"HTTP {r.status_code}: {msg}", key, "error")
                    return

            self.store.upsert(key, status="merged", decided_at=time.time())
            status, text = self.teams.notify_merged({**mr, **body})
            teams_line = {"sent": "Teams: terkirim ✅", "off": "Teams: nonaktif",
                          "copy": "Teams: salin pesan di bawah"}.get(status, f"Teams: {status} ⚠️")
            self._finish_card(self.store.get(key) or rec,
                              f"<b>✅ Merged</b> ke <code>{e(mr['target_branch'])}</code> · {now_str()} · {e(teams_line)}\n"
                              f"🌿 Branch <code>{e(mr.get('source_branch'))}</code> "
                              + ("dihapus" if delete_branch else "dipertahankan"))
            if status not in ("sent", "off"):
                self.safe_send(text, html=False)
            self.event("merged", f"!{iid} di-merge ke {mr['target_branch']}",
                       f"{mr.get('title')} · {teams_line}", key, "success")
            log.info("MR %s merged; teams=%s", key, status)
        self.after_merge({**mr, **{k: v for k, v in body.items() if k in ("merge_commit_sha", "state")}})

    def send_suggestions(self, rec):
        pid, iid = rec["project_id"], rec["iid"]
        mr = self.gl.get_mr(pid, iid)
        if mr.get("state") != "opened":
            self.safe_send(f"MR !{iid} sudah {e(mr.get('state'))}, saran tidak dikirim.")
            return
        if mr["sha"] != rec["sha"]:
            self.safe_send(f"🔄 Ada commit baru di !{iid}. Tap 🔁 Review ulang dulu supaya saran sesuai kode terbaru.")
            return
        if not postable(rec.get("review")):
            self.safe_send(f"Tidak ada temuan dengan lokasi baris yang bisa dikirim untuk !{iid}.")
            return
        n, ok, dup = post_findings(self.gl, self.store, mr, rec["review"])
        if not n and dup:
            self.safe_send(f"Saran untuk !{iid} sudah pernah dikirim.")
            return
        self.safe_send(f"💬 {n} saran dikirim ke <a href=\"{e(mr.get('web_url'), True)}\">!{iid}</a>"
                       + (f", {ok} bisa langsung di-Apply oleh developer." if ok else "."))
        self.event("review", f"{n} saran dikirim ke !{iid}", f"{ok} bisa langsung di-Apply", mr_key(pid, iid))

    # ---------------------------------------------------------------- reject
    def ask_reject_reason(self, rec):
        msg_id = self.safe_send(
            f"Tulis komentar untuk <b>!{rec['iid']}</b> {e(rec.get('title'))}\n"
            f"(akan diposting di MR atas nama Anda). Balas <b>-</b> kalau tidak perlu komentar.",
            force_reply=True)
        if msg_id:
            self.store.kv_set(f"reject:{msg_id}", mr_key(rec["project_id"], rec["iid"]))

    def finish_reject(self, rec, text, prompt_id=None):
        if not rec:
            return
        key = mr_key(rec["project_id"], rec["iid"])
        if rec["status"] in DONE:
            self.safe_send(f"MR !{rec['iid']} sudah {e(rec['status'])}, komentar tidak dikirim.")
            self.store.kv_del(f"reject:{prompt_id}")
            return
        posted = False
        with self.critical():
            if text and text != "-":
                if self.dry:
                    print("[DRY RUN] komentar MR:", text)
                else:
                    try:
                        self.gl.add_note(rec["project_id"], rec["iid"], text)
                    except Exception as ex:
                        # keep the prompt so the user can simply reply again
                        self.safe_send(f"⛔ Komentar ke !{rec['iid']} gagal dikirim: {e(short_error(ex))}. "
                                       f"Balas lagi pesan tadi untuk mencoba ulang.")
                        return
                posted = True
            self.store.kv_del(f"reject:{prompt_id}")
            self.store.upsert(key, status="rejected", decided_at=time.time())
            self.event("rejected", f"!{rec['iid']} ditolak", text if posted else "", key, "warning")
            self._finish_card(rec, f"<b>❌ Ditolak</b> · {now_str()}" + (" · komentar terkirim" if posted else ""))
