"""SQLite state: MRs, code-standard violations, activity events (dashboard), key/value."""
import json
import os
import sqlite3
import threading
import time

_BASE_COLS = ["project_id", "iid", "sha", "title", "web_url", "status", "review",
              "tg_msg_id", "tg_text", "first_seen", "attempts", "updated_at"]

_EXTRA_COLS = {"project": "TEXT", "author": "TEXT", "author_username": "TEXT",
               "source_branch": "TEXT", "target_branch": "TEXT", "verdict": "TEXT",
               "pipeline": "TEXT", "quality": "TEXT", "decided_at": "REAL", "mr_created_at": "TEXT",
               "notified_at": "REAL", "labels": "TEXT", "milestone": "TEXT", "description": "TEXT",
               "merged_at": "TEXT", "assignees": "TEXT"}
COLUMNS = _BASE_COLS + list(_EXTRA_COLS)  # one source of truth: new columns are added to _EXTRA_COLS only


class Store:
    def __init__(self, path):
        d = os.path.dirname(path)
        if d and path != ":memory:":
            os.makedirs(d, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path, timeout=15, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        if path != ":memory:":
            # Rollback journal, not WAL: WAL needs shared-memory mmap that fails on some bind mounts
            # (Docker Desktop on Windows/macOS, network drives). One process writes, so WAL gains little.
            self.db.execute("PRAGMA journal_mode=DELETE")
            self.db.execute("PRAGMA synchronous=FULL")
            self.db.execute("PRAGMA busy_timeout=15000")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS mrs(
                key TEXT PRIMARY KEY, project_id INTEGER, iid INTEGER, sha TEXT,
                title TEXT, web_url TEXT, status TEXT, review TEXT,
                tg_msg_id INTEGER, tg_text TEXT, first_seen REAL,
                attempts INTEGER DEFAULT 0, updated_at REAL);
            CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
            CREATE TABLE IF NOT EXISTS violations(
                id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, mr_key TEXT, scope TEXT,
                sha TEXT, commit_sha TEXT, author TEXT, project TEXT, stack TEXT,
                rule TEXT, severity TEXT, source TEXT, path TEXT, line INTEGER,
                message TEXT, snippet TEXT, posted INTEGER DEFAULT 0);
            CREATE INDEX IF NOT EXISTS ix_viol_mr ON violations(mr_key, scope);
            CREATE INDEX IF NOT EXISTS ix_viol_ts ON violations(ts);
            CREATE TABLE IF NOT EXISTS events(
                id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, type TEXT,
                mr_key TEXT, title TEXT, detail TEXT, level TEXT);
            CREATE INDEX IF NOT EXISTS ix_events_ts ON events(ts);
            CREATE TABLE IF NOT EXISTS ai_calls(
                id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, provider TEXT, task TEXT,
                ok INTEGER, ms INTEGER, error TEXT);
            CREATE TABLE IF NOT EXISTS sec_findings(
                fp TEXT PRIMARY KEY, project_id INTEGER, project TEXT, kind TEXT, severity TEXT, name TEXT,
                description TEXT, file TEXT, line INTEGER, rule TEXT, rule_url TEXT, scanner TEXT,
                status TEXT, first_seen REAL, last_seen REAL, fixed_at REAL, pipeline_id INTEGER,
                ref TEXT, sha TEXT, web_url TEXT);
            CREATE INDEX IF NOT EXISTS ix_sec_proj ON sec_findings(project_id, status);
            CREATE TABLE IF NOT EXISTS sec_projects(
                project_id INTEGER PRIMARY KEY, project TEXT, web_url TEXT, ref TEXT, state TEXT, detail TEXT,
                last_scan REAL, pipeline_id INTEGER, pipeline_url TEXT, checked_at REAL);
            CREATE TABLE IF NOT EXISTS dora_deploys(
                key TEXT PRIMARY KEY, project_id INTEGER, project TEXT, env TEXT, source TEXT, sha TEXT,
                ref TEXT, finished_at REAL, n_commits INTEGER, lead_median REAL, lead_values TEXT,
                fix_commit INTEGER DEFAULT 0, rollback INTEGER DEFAULT 0, web_url TEXT, title TEXT);
            CREATE INDEX IF NOT EXISTS ix_dora_ts ON dora_deploys(project_id, finished_at);
            CREATE TABLE IF NOT EXISTS daily_tasks(
                id INTEGER PRIMARY KEY AUTOINCREMENT, ticket TEXT, title TEXT, link TEXT, team TEXT, grp TEXT,
                pic TEXT, parent_id INTEGER, scope TEXT, ord REAL, active INTEGER DEFAULT 1,
                created_at REAL, updated_at REAL);
            CREATE INDEX IF NOT EXISTS ix_daily_ticket ON daily_tasks(ticket);
            CREATE TABLE IF NOT EXISTS daily_entries(
                task_id INTEGER, day TEXT, progress TEXT, pct INTEGER, status TEXT, status_note TEXT,
                next_action TEXT, blocker TEXT, waiting_on TEXT, updated_at REAL, PRIMARY KEY(task_id, day));
            CREATE INDEX IF NOT EXISTS ix_daily_day ON daily_entries(day);
            CREATE TABLE IF NOT EXISTS tracker_snapshots(
                day TEXT, provider TEXT, key TEXT, state TEXT, grp TEXT, assignee TEXT, updated REAL,
                PRIMARY KEY(day, provider, key));
            CREATE INDEX IF NOT EXISTS ix_tsnap_key ON tracker_snapshots(provider, key, day);
            CREATE TABLE IF NOT EXISTS cycle_snapshots(
                day TEXT, project_id TEXT, cycle_id TEXT, name TEXT, start TEXT, end TEXT, status TEXT,
                total INTEGER, done INTEGER, cancelled INTEGER, started INTEGER, unstarted INTEGER, backlog INTEGER,
                final INTEGER DEFAULT 0, PRIMARY KEY(day, project_id, cycle_id));
            CREATE INDEX IF NOT EXISTS ix_csnap_cycle ON cycle_snapshots(cycle_id, day);
            CREATE TABLE IF NOT EXISTS cycle_membership(
                day TEXT, cycle_id TEXT, key TEXT, grp TEXT, estimate REAL, PRIMARY KEY(day, cycle_id, key));
            CREATE TABLE IF NOT EXISTS plane_mirror(
                pid TEXT, uid TEXT, item TEXT, updated REAL, PRIMARY KEY(pid, uid));
            CREATE TABLE IF NOT EXISTS plane_writes(
                id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL, action TEXT, project_id TEXT, title TEXT,
                detail TEXT, ok INTEGER, message TEXT);
            CREATE TABLE IF NOT EXISTS dora_incidents(
                key TEXT PRIMARY KEY, project_id INTEGER, project TEXT, title TEXT, created_at REAL,
                closed_at REAL, web_url TEXT);
        """)
        have_ai = {r[1] for r in self.db.execute("PRAGMA table_info(ai_calls)")}
        for col in ("tokens_in", "tokens_out"):
            if col not in have_ai:
                self.db.execute(f"ALTER TABLE ai_calls ADD COLUMN {col} INTEGER DEFAULT 0")
        have = {r[1] for r in self.db.execute("PRAGMA table_info(mrs)")}
        for col, typ in _EXTRA_COLS.items():
            if col not in have:
                self.db.execute(f"ALTER TABLE mrs ADD COLUMN {col} {typ}")
        self.db.commit()

    # ------------------------------------------------------------------ mrs
    @staticmethod
    def _row(r):
        if r is None:
            return None
        d = dict(r)
        for k in ("review", "quality"):
            d[k] = json.loads(d[k]) if d.get(k) else None
        return d

    def get(self, key):
        with self.lock:
            return self._row(self.db.execute("SELECT * FROM mrs WHERE key=?", (key,)).fetchone())

    def upsert(self, key, **fields):
        fields["updated_at"] = time.time()
        for k in ("review", "quality"):
            if k in fields and not isinstance(fields[k], (str, type(None))):
                fields[k] = json.dumps(fields[k], ensure_ascii=False)
        bad = set(fields) - set(COLUMNS)
        if bad:
            raise KeyError(bad)
        cols = ["key"] + list(fields)
        sql = (f"INSERT INTO mrs({','.join(cols)}) VALUES({','.join('?' * len(cols))}) "
               f"ON CONFLICT(key) DO UPDATE SET " + ",".join(f"{c}=excluded.{c}" for c in fields))
        with self.lock:
            self.db.execute(sql, [key] + list(fields.values()))
            self.db.commit()

    def by_status(self, *statuses):
        q = f"SELECT * FROM mrs WHERE status IN ({','.join('?' * len(statuses))}) ORDER BY updated_at"
        with self.lock:
            return [self._row(r) for r in self.db.execute(q, statuses).fetchall()]

    def all_mrs(self, limit=200):
        with self.lock:
            return [self._row(r) for r in self.db.execute(
                "SELECT * FROM mrs ORDER BY updated_at DESC LIMIT ?", (limit,)).fetchall()]

    # ------------------------------------------------------------------- kv
    def kv_get(self, k, default=None):
        with self.lock:
            r = self.db.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone()
        return r[0] if r else default

    def kv_set(self, k, v):
        with self.lock:
            self.db.execute("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, str(v)))
            self.db.commit()

    def kv_del(self, k):
        with self.lock:
            self.db.execute("DELETE FROM kv WHERE k=?", (k,))
            self.db.commit()

    # ------------------------------------------------------ tracker snapshots
    def save_tracker_snapshot(self, day, provider, items):
        rows = [(day, provider, i["key"], i.get("state") or "", i.get("group") or "",
                 ", ".join((p.get("name") or p.get("username") or "") for p in i.get("people") or []),
                 i.get("updated")) for i in items if i.get("key")]
        with self.lock:
            self.db.executemany("INSERT OR REPLACE INTO tracker_snapshots VALUES(?,?,?,?,?,?,?)", rows)
            self.db.commit()
        return len(rows)

    def tracker_snapshot_exists(self, day, provider):
        with self.lock:
            return self.db.execute("SELECT 1 FROM tracker_snapshots WHERE day=? AND provider=? LIMIT 1",
                                   (day, provider)).fetchone() is not None

    def tracker_history(self, provider, since_day):
        """{key: [(day, state, grp), ...]} oldest first, for days >= since_day."""
        out = {}
        with self.lock:
            for r in self.db.execute("SELECT key, day, state, grp FROM tracker_snapshots "
                                     "WHERE provider=? AND day>=? ORDER BY key, day", (provider, since_day)):
                out.setdefault(r[0], []).append((r[1], r[2], r[3]))
        return out

    # ---------------------------------------------------------- cycle (sprint) snapshots
    def save_cycle_snapshot(self, day, row, members=None):
        """One row per cycle per day (the last run of the day wins) + which tickets were in it."""
        c = row.get("counts") or {}
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO cycle_snapshots VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (day, str(row["project_id"]), str(row["id"]), row.get("name") or "", row.get("start") or "",
                             row.get("end") or "", row.get("status") or "", c.get("total"), c.get("done"),
                             c.get("cancelled"), c.get("started"), c.get("unstarted"), c.get("backlog"),
                             1 if row.get("final") else 0))
            if members is not None:
                self.db.execute("DELETE FROM cycle_membership WHERE day=? AND cycle_id=?", (day, str(row["id"])))
                self.db.executemany("INSERT OR REPLACE INTO cycle_membership VALUES(?,?,?,?,?)",
                                    [(day, str(row["id"]), m["key"], m.get("group") or "", m.get("estimate"))
                                     for m in members if m.get("key")])
            self.db.commit()

    def cycle_final_exists(self, cycle_id):
        with self.lock:
            return self.db.execute("SELECT 1 FROM cycle_snapshots WHERE cycle_id=? AND final=1 LIMIT 1",
                                   (str(cycle_id),)).fetchone() is not None

    def cycle_history(self, cycle_id):
        """[{day, total, done, cancelled, started, unstarted, backlog}] oldest first."""
        cols = ("day", "total", "done", "cancelled", "started", "unstarted", "backlog")
        with self.lock:
            return [dict(zip(cols, r)) for r in self.db.execute(
                "SELECT day, total, done, cancelled, started, unstarted, backlog FROM cycle_snapshots "
                "WHERE cycle_id=? ORDER BY day", (str(cycle_id),))]

    def cycle_members(self, cycle_id):
        """{day: {key: (grp, estimate)}} for the days that have a membership snapshot."""
        out = {}
        with self.lock:
            for d, k, g, e in self.db.execute("SELECT day, key, grp, estimate FROM cycle_membership "
                                              "WHERE cycle_id=? ORDER BY day", (str(cycle_id),)):
                out.setdefault(d, {})[k] = (g, e)
        return out

    # ------------------------------------------------------------ violations
    def replace_mr_violations(self, mr_key, sha, project, vs):
        """Current state of an MR (scope='mr'): replaced on every check."""
        with self.lock:
            self.db.execute("DELETE FROM violations WHERE mr_key=? AND scope='mr'", (mr_key,))
            self._insert(mr_key, "mr", sha, None, None, project, vs)

    def add_commit_violations(self, mr_key, commit_sha, author, project, vs):
        """History (scope='commit'): what each commit introduced. Used for trends."""
        with self.lock:
            self._insert(mr_key, "commit", commit_sha, commit_sha, author, project, vs)

    def _insert(self, mr_key, scope, sha, commit_sha, author, project, vs):
        now = time.time()
        self.db.executemany(
            "INSERT INTO violations(ts,mr_key,scope,sha,commit_sha,author,project,stack,rule,severity,"
            "source,path,line,message,snippet,posted) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [(now, mr_key, scope, sha, commit_sha, v.get("author") or author, project, v.get("stack"),
              v["rule"], v["severity"], v.get("source"), v.get("path"), v.get("line"),
              v.get("message"), v.get("snippet"), int(bool(v.get("posted")))) for v in vs])
        self.db.commit()

    def mr_violations(self, mr_key):
        with self.lock:
            return [dict(r) for r in self.db.execute(
                "SELECT * FROM violations WHERE mr_key=? AND scope='mr' ORDER BY "
                "CASE severity WHEN 'error' THEN 0 WHEN 'warning' THEN 1 ELSE 2 END, path, line",
                (mr_key,)).fetchall()]

    # --------------------------------------------------------------- events
    def add_event(self, type_, title, detail="", mr_key=None, level="info"):
        with self.lock:
            cur = self.db.execute("INSERT INTO events(ts,type,mr_key,title,detail,level) VALUES(?,?,?,?,?,?)",
                                  (time.time(), type_, mr_key, title, detail, level))
            self.db.commit()
            return cur.lastrowid

    # Salinan lokal tiket Plane per project: pembacaan berikutnya hanya mengambil tiket yang berubah.
    def mirror_load(self, pid):
        with self.lock:
            rows = self.db.execute("SELECT item FROM plane_mirror WHERE pid=?", (pid,)).fetchall()
        return [json.loads(r[0]) for r in rows]

    def mirror_save(self, pid, items, replace=False):
        with self.lock:
            if replace:
                self.db.execute("DELETE FROM plane_mirror WHERE pid=?", (pid,))
            self.db.executemany("INSERT OR REPLACE INTO plane_mirror VALUES(?,?,?,?)",
                                [(pid, it["uid"], json.dumps(it, ensure_ascii=False), it.get("updated") or 0) for it in items])
            self.db.commit()

    def mirror_state(self, pid):
        try:
            return json.loads(self.kv_get(f"pmirror:{pid}") or "{}")
        except ValueError:
            return {}

    def mirror_set_state(self, pid, state):
        self.kv_set(f"pmirror:{pid}", json.dumps(state))

    def add_plane_write(self, action, project_id, title, detail, ok, message):
        with self.lock:
            self.db.execute("INSERT INTO plane_writes(ts,action,project_id,title,detail,ok,message) VALUES(?,?,?,?,?,?,?)",
                            (time.time(), action, project_id, title, detail, 1 if ok else 0, message))
            self.db.commit()

    def plane_writes(self, limit=20):
        with self.lock:
            rows = self.db.execute("SELECT id,ts,action,title,ok,message FROM plane_writes ORDER BY id DESC LIMIT ?",
                                   (limit,)).fetchall()
        return [dict(r) for r in rows]

    def events_after(self, after_id=0, limit=50):
        with self.lock:
            rows = self.db.execute("SELECT * FROM events WHERE id>? ORDER BY id DESC LIMIT ?",
                                   (after_id, limit)).fetchall()
        return [dict(r) for r in reversed(rows)]

    def last_event_id(self):
        with self.lock:
            r = self.db.execute("SELECT MAX(id) FROM events").fetchone()
        return r[0] or 0

    # ------------------------------------------------------------- ai usage
    def add_ai_call(self, provider, task, ok, ms, error="", tokens_in=0, tokens_out=0):
        with self.lock:
            self.db.execute("INSERT INTO ai_calls(ts,provider,task,ok,ms,error,tokens_in,tokens_out) "
                            "VALUES(?,?,?,?,?,?,?,?)", (time.time(), provider, task, int(bool(ok)), ms,
                                                        (error or "")[:300], int(tokens_in), int(tokens_out)))
            self.db.commit()

    def ai_stats(self, days=7):
        since = time.time() - days * 86400
        with self.lock:
            rows = self.db.execute(
                "SELECT provider, COUNT(*) n, SUM(ok) ok, AVG(CASE WHEN ok=1 THEN ms END) avg_ms, MAX(ts) last_ts, "
                "COALESCE(SUM(tokens_in), 0) tokens_in, COALESCE(SUM(tokens_out), 0) tokens_out "
                "FROM ai_calls WHERE ts>=? GROUP BY provider", (since,)).fetchall()
            errs = self.db.execute("SELECT provider, task, ts, error FROM ai_calls WHERE ok=0 AND ts>=? "
                                   "ORDER BY ts DESC LIMIT 15", (since,)).fetchall()
        return {"by_provider": [dict(r) for r in rows], "recent_errors": [dict(r) for r in errs]}

    # -------------------------------------------------------------- upkeep
    def prune(self, events_days=90, ai_days=90, violations_days=365):
        """Retention so the database doesn't grow forever. Returns rows deleted."""
        now = time.time()
        n = 0
        with self.lock:
            for sql, days in (("DELETE FROM events WHERE ts < ?", events_days),
                              ("DELETE FROM ai_calls WHERE ts < ?", ai_days),
                              ("DELETE FROM violations WHERE scope='commit' AND ts < ?", violations_days),
                              ("DELETE FROM sec_findings WHERE status='fixed' AND fixed_at < ?", 180),
                              ("DELETE FROM dora_deploys WHERE finished_at < ?", 400),
                              ("DELETE FROM dora_incidents WHERE created_at < ?", 400)):
                n += self.db.execute(sql, (now - days * 86400,)).rowcount
            n += self.db.execute("DELETE FROM tracker_snapshots WHERE day < ?",
                                 (time.strftime("%Y-%m-%d", time.localtime(now - 120 * 86400)),)).rowcount
            old = time.strftime("%Y-%m-%d", time.localtime(now - 180 * 86400))
            n += self.db.execute("DELETE FROM cycle_snapshots WHERE day < ?", (old,)).rowcount
            n += self.db.execute("DELETE FROM cycle_membership WHERE day < ?", (old,)).rowcount
            # reject prompts that were never answered
            n += self.db.execute("DELETE FROM kv WHERE k LIKE 'reject:%' AND rowid NOT IN "
                                 "(SELECT rowid FROM kv WHERE k LIKE 'reject:%' ORDER BY rowid DESC LIMIT 50)").rowcount
            self.db.commit()
        return n

    # kv entries that are NOT history: GitLab "already posted" markers (prevent duplicate comments),
    # logged-out sessions, Telegram update offset, cached GitLab username
    # work data the lead typed in (team list, delivery edits, daily check settings) survives a reset
    KEEP_KV = ("cq_%", "threads:%", "sugg:%", "revoked_sessions", "tg_offset", "gitlab_user",
               "delivery_%", "dl_%", "daily_%")

    HISTORY_TABLES = ("mrs", "events", "violations", "ai_calls", "sec_findings", "sec_projects", "dora_deploys",
                      "dora_incidents")

    def reset(self, everything=False):
        """Delete history (MRs, activity, violations, AI stats, transient kv). Returns {table: rows}."""
        out = {}
        with self.lock:
            for t in self.HISTORY_TABLES:
                out[t] = self.db.execute(f"DELETE FROM {t}").rowcount
            if everything:
                out["kv"] = self.db.execute("DELETE FROM kv").rowcount
            else:
                cond = " AND ".join("k NOT LIKE ?" for _ in self.KEEP_KV)
                out["kv"] = self.db.execute(f"DELETE FROM kv WHERE {cond}", self.KEEP_KV).rowcount
            self.db.execute("DELETE FROM sqlite_sequence WHERE name IN ('events','violations','ai_calls')")
            self.db.commit()
            self.db.execute("VACUUM")  # really drop the old data from the file
        return out

    def counts(self):
        with self.lock:
            return {t: self.db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in self.HISTORY_TABLES}

    def integrity_ok(self):
        with self.lock:
            return self.db.execute("PRAGMA quick_check").fetchone()[0] == "ok"

    # ------------------------------------------------------------- dashboard
    def query(self, sql, params=()):
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, params).fetchall()]

    def execute(self, sql, params=(), many=False):
        with self.lock:
            cur = (self.db.executemany if many else self.db.execute)(sql, params)
            self.db.commit()
            return cur.rowcount
