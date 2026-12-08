"""Load config.yaml + .env, with ${ENV_VAR} expansion and sane defaults."""
import copy
import os
import re

import yaml

_ENV = re.compile(r"\$\{([A-Za-z0-9_]+)(?::-([^}]*))?\}")

DEFAULTS = {
    "gitlab": {
        "url": "",
        "token": "",
        "username": "",
        "verify_ssl": True,
        "poll_interval_seconds": 60,
        "skip_draft": True,
        "watch": ["reviewer", "assignee"],  # MR masuk Telegram kalau Anda reviewer DAN/ATAU assignee
        "also_assigned_to_me": None,        # lama, digantikan `watch`
        "projects": [],
    },
    "telegram": {
        "bot_token": "",
        "chat_id": 0,
        "allowed_user_ids": [],
        "proxy": "",
        "startup_message": True,
        "api_base": "https://api.telegram.org",
    },
    "review": {
        "mode": "bot_then_llm",  # llm | bot | bot_then_llm
        "bot": {"usernames": ["system"], "marker": "AI Code Review", "wait_minutes": 15},
        "llm": {
            "provider": "anthropic",  # anthropic | openai
            "api_key": "",
            "model": "claude-sonnet-5-5",
            "base_url": "",
            "max_diff_chars": 120000,
            "context_chars": 60000,   # isi lengkap file yang berubah, untuk konteks (0 = mati)
            "standards_chars": 8000,  # dokumen standar tim yang ikut dikirim ke AI review
            "verify": True,           # cek ulang temuan blocker/major (1 panggilan AI tambahan)
            "post_findings": "manual",  # manual = tombol di kartu | auto = blocker/major langsung | off
            "language": "Indonesia",
            "extra_rules": "",
        },
        "ignore_files": ["*.lock", "go.sum", "package-lock.json", "yarn.lock",
                         "pnpm-lock.yaml", "vendor/*", "*.min.js", "*.snap"],
    },
    "pipeline": {"enabled": True, "comment_on_mr": True, "log_chars": 20000},
    "digest": {"enabled": True, "time": "08:30", "weekdays_only": True},
    "reminders": {"enabled": True, "after_hours": 24, "repeat_hours": 24, "active_from": "08:00",
                  "active_until": "20:00", "weekdays_only": True},
    "merge": {
        "require_pipeline_success": True,
        "allow_no_pipeline": True,
        "approve_before_merge": True,
        "source_branch": "ask",       # ask = 2 tombol (Merge / Merge + hapus branch) | keep | delete
        "remove_source_branch": None,  # lama, digantikan source_branch
        "squash": False,
        "confirm_if_not_approved": True,
        "confirm_if_quality_errors": True,
        "confirm_if_security": True,
        "confirm_if_order": True,
        "confirm_if_open_threads": True,
    },
    "merge_order": {"enabled": True, "max_mrs": 30, "comment_on_affected": True},
    "daily": {
        "enabled": True,
        "statuses": ["Open", "In Progress", "Code Review", "Ready for QA", "SIT", "UAT", "Done", "Blocked",
                     "On Hold", "Belum dikonfirmasi"],   # bisa ditambah dari dashboard
        "link_base": "",             # mis. https://idas.atlassian.net/browse/ (otomatis dari teks yang ditempel)
    },
    "delivery": {
        "enabled": True,
        "group_by": "ai",            # ai | label | milestone | ticket
        "source": "assignee",        # assignee = semua MR milik anggota tim (dari GitLab) | mrpilot = hanya yang masuk ke Anda
        "credit_by": "assignee",     # assignee = kredit ke Assignee MR | author = ke pembuat MR
        "label_prefix": "",          # group_by label: hanya label berawalan ini, mis. "feature::"
        "include_open": True,        # tampilkan juga MR yang masih berjalan
        "weekly_telegram": True,
        "weekly_day": "fri",         # mon..sun
        "weekly_time": "16:00",
        "team": [],                  # [{username, name, team}]; bisa juga diisi dari dashboard → Delivery tim
        "teams_order": ["BE", "FE", "Mobile", "QA"],
    },
    "tracker": {
        "provider": "jira",          # jira | plane | none; bisa diganti dari halaman Daily task
        "lookback_days": 7,          # task yang sudah selesai ikut ditarik sejauh ini
        "cache_minutes": 5,
        "jira": {"url": "", "flavor": "auto", "auth": "auto", "email": "", "token": "", "projects": [],
                 "jql": "", "verify_ssl": True},
        "plane": {"url": "", "web_url": "", "workspace": "", "api_key": "", "projects": [], "verify_ssl": True,
                  "write": False,   # izinkan MR Pilot menulis ke Plane (buat sprint, isi sprint); tiap perubahan tetap harus dikonfirmasi
                  "cycles": {"enabled": True, "history": 5, "view": "", "capacity": {}, "days_off": {},
                             "max_estimate": 0}},   # sprint (Cycles): jumlah cycle riwayat, filter cycle_view
    },
    "teamboard": {                   # halaman Pantau Tim
        "weights": {"todo": 0.0, "doing": 0.5, "review": 0.8, "qa": 0.9, "done": 1.0},   # bobot progres per status
        "period_days": 30,           # periode default (hari)
        "stuck_days": 3,             # tiket dianggap macet jika tidak berubah selama N hari
        "overload_ratio": 1.5,       # beban kerja > N kali median tim ditandai
    },
    "security": {"enabled": True, "projects": [], "branch": "", "interval_minutes": 30, "mr_check": True,
                 "alert_min_severity": "high", "auto_project_days": 120},
    "dora": {"enabled": True, "projects": [], "source": "auto", "environment": "auto", "production_branch": "",
             "incident_labels": ["incident"], "fix_pattern": "", "lookback_days": 90, "interval_minutes": 60,
             "weekly_report": True, "auto_project_days": 120},
    "code_quality": {
        "enabled": False,
        "standards_dir": "standards",
        "general_document": "general.md",
        "rules_file": "rules.yaml",
        "stacks": {
            "go": {"name": "Backend Go", "paths": ["**/*.go"], "document": "go.md"},
            "react": {"name": "Frontend React", "paths": ["**/*.ts", "**/*.tsx", "**/*.js", "**/*.jsx"],
                      "exclude": ["mobile/**", "**/node_modules/**"], "document": "react.md"},
            "react-native": {"name": "Mobile React Native", "paths": ["mobile/**/*.ts", "mobile/**/*.tsx"],
                             "document": "react-native.md"},
        },
        "conventions": {
            "mr_title_pattern": r"^(feat|fix|refactor|perf|test|docs|chore|ci|build|revert)(\([A-Z][A-Z0-9]+-\d+\))?!?: .+",
            "commit_message_pattern": r"^(feat|fix|refactor|perf|test|docs|chore|ci|build|revert)(\(.+\))?!?: .+",
            "commit_message_severity": "info",
            "pr_checklist": "pr-checklist.md",
            "require_pr_checklist": "warn_unchecked",
            "branch_name_pattern": r"^((feat|fix|refactor|perf|test|docs|chore|ci|build|revert|hotfix|release)/[A-Za-z][A-Za-z0-9]+-\d+|[A-Za-z][A-Za-z0-9]+-\d+/)",
            "max_mr_lines": 2500,      # info di Telegram/dashboard kalau MR lebih besar (0 = mati)
            "size_exclude": ["*.lock", "go.sum", "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "**/mocks/**",
                             "**/mock_*.go", "*.pb.go", "*_gen.go", "**/generated/**", "*.snap", "*.svg"],
        },
        "ai_check": True,
        "migration_checks": True,     # golang-migrate checks (pair, duplicate version, rename, seed, DROP)
        "ai_min_confidence": "high",
        "ai_max_violations": 8,
        "ai_max_diff_chars": 60000,
        "report": {
            "commit_comments": True,       # post findings to GitLab at all
            "post_on": "mr",               # mr = resolvable MR threads (followed up) | commit = old commit comments
            "min_severity_to_post": "error",
            "max_comments_per_commit": 10,
            "max_open_threads": 3,
            "ai_inline_comments": True,
            "ai_post_risks": True,         # AI "risk" findings (predicted future problems) are posted too
            "mr_summary_note": False,
            "follow_up_existing": True,    # older open line threads from this account are followed up too
            "commit_status": True,
            "status_name": "code-standard",
            "status_fail_on": "none",
            "comment_footer": "",
        },
    },
    "ai": {
        # enabled: auto = aktif otomatis jika API key / login tersedia
        "providers": {
            "claude_code": {"type": "claude_code", "enabled": "auto"},
            "anthropic": {"type": "anthropic", "enabled": "auto"},
            "gemini": {"type": "gemini", "enabled": "auto"},
            "openrouter": {"type": "openrouter", "enabled": "auto"},
            "groq": {"type": "groq", "enabled": "auto"},
            "openai": {"type": "openai", "enabled": "auto"},
            "local": {"type": "local", "enabled": "auto"},
        },
        "order": ["claude_code", "anthropic", "gemini", "openrouter", "groq", "openai", "local"],
        "tasks": {},
        "timeout": 300,
        "overrides_file": "ai_overrides.json",
    },
    "dashboard": {
        "enabled": True,
        "host": "127.0.0.1",
        "port": 8787,
        "password": "",
        "public_url": "",
    },
    "teams": {
        "mode": "power_automate",  # power_automate | telegram_copy | off
        "webhook_url": "",
        "templates": [
            "Halo tim, MR {ref} ({title}) sudah saya merge ke {target_branch}. Thanks {author_first}",
        ],
    },
    "storage": {"db_path": "mr_pilot.db", "log_file": "logs/mr-pilot.log"},
}


def _coerce(s):
    low = s.strip().lower()
    if low in ("true", "yes", "on"):
        return True
    if low in ("false", "no", "off"):
        return False
    if re.fullmatch(r"-?(0|[1-9]\d*)", s.strip()):  # "007" tetap string
        return int(s)
    return s


# Nilai rahasia/teks bebas: jangan pernah diubah jadi bool/int (password "007007" atau "yes" tetap utuh)
NO_COERCE = {("dashboard", "password"), ("gitlab", "token"), ("telegram", "bot_token"), ("teams", "webhook_url"),
             ("gitlab", "url"), ("dashboard", "public_url")}


def _expand(v, coerce=True, path=()):
    if isinstance(v, str):
        whole = _ENV.fullmatch(v.strip())
        out = _ENV.sub(lambda m: os.environ.get(m.group(1)) or (m.group(2) or ""), v)
        # "${X}" sendirian -> boleh jadi bool/int (mis. enabled: ${CODE_QUALITY_ENABLED:-true})
        return _coerce(out) if coerce and whole and out != "" and tuple(path[-2:]) not in NO_COERCE else out
    if isinstance(v, dict):
        return {k: _expand(x, coerce, path + (k,)) for k, x in v.items()}
    if isinstance(v, list):
        return [_expand(x, coerce, path) for x in v]
    return v


def _merge(base, over):
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def parse_env_line(line):
    """KEY=VALUE -> (key, value) or None. Mendukung `export`, kutip, dan komentar di akhir baris
    (`PASSWORD=abc123  # catatan` -> abc123). Di dalam kutip, # dianggap bagian dari nilai."""
    line = line.strip().lstrip("\ufeff")
    if not line or line.startswith("#") or "=" not in line:
        return None
    k, v = line.split("=", 1)
    k = k.strip()
    if k.startswith("export "):
        k = k[7:].strip()
    v = v.strip()
    if v[:1] in ('"', "'"):
        q = v[0]
        end = v.find(q, 1)
        v = v[1:end] if end > 0 else v[1:]
    else:
        v = re.split(r"\s+#", v, maxsplit=1)[0].strip()
    return k, v


def read_env_file(path):
    data = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8-sig") as f:  # -sig: aman untuk file dari Notepad (BOM)
            for line in f:
                kv = parse_env_line(line)
                if kv:
                    data[kv[0]] = kv[1]
    return data


def load_dotenv(path):
    """Isi os.environ dari .env. Variabel environment yang sudah terisi tetap menang;
    yang kosong ditimpa nilai dari file."""
    for k, v in read_env_file(path).items():
        if not os.environ.get(k):
            os.environ[k] = v


_TRACKER_ENV = (
    (("jira", "url"), "JIRA_URL"),
    (("jira", "email"), "JIRA_EMAIL"),
    (("jira", "token"), "JIRA_TOKEN"),
    (("plane", "url"), "PLANE_URL"),
    (("plane", "workspace"), "PLANE_WORKSPACE"),
    (("plane", "api_key"), "PLANE_API_KEY"),
)


def _tracker_env(cfg, raw):
    """config.yaml lama (dibuat sebelum ada blok tracker) tidak meneruskan .env ke tracker.
    Isi nilai yang masih kosong dari environment; nilai yang ditulis di config.yaml tetap menang."""
    tk = cfg["tracker"]
    prov = (os.environ.get("TRACKER_PROVIDER") or "").strip().lower()
    if prov and not (raw.get("tracker") or {}).get("provider"):
        tk["provider"] = prov
    for (group, key), name in _TRACKER_ENV:
        val = (os.environ.get(name) or "").strip()
        if val and not tk[group].get(key):
            tk[group][key] = val
    # Dua pengaturan Plane yang sering diubah bisa diisi dari .env, jadi config.yaml lama tidak perlu diedit.
    # Nilai yang ditulis di config.yaml tetap menang.
    rplane = ((raw.get("tracker") or {}).get("plane") or {})
    projs = (os.environ.get("PLANE_PROJECTS") or "").strip()
    if projs and not rplane.get("projects"):
        tk["plane"]["projects"] = [x.strip() for x in projs.split(",") if x.strip()]
    wr = (os.environ.get("PLANE_WRITE") or "").strip().lower()
    if wr and "write" not in rplane:
        tk["plane"]["write"] = wr in ("true", "1", "yes", "on")


def load_config(path="config.yaml"):
    base_dir = os.path.dirname(os.path.abspath(path))
    load_dotenv(os.path.join(base_dir, ".env"))
    with open(path, encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    cfg = _merge(DEFAULTS, _expand(raw))
    _tracker_env(cfg, raw)
    cfg["_config_path"] = os.path.abspath(path)

    # paths relative to config folder
    for k in ("db_path", "log_file"):
        p = cfg["storage"][k]
        if not os.path.isabs(p):
            cfg["storage"][k] = os.path.join(base_dir, p)

    cfg["_base_dir"] = base_dir
    sd = cfg["code_quality"]["standards_dir"]
    if not os.path.isabs(sd):
        cfg["code_quality"]["standards_dir"] = os.path.join(base_dir, sd)

    validate(cfg)
    return cfg


class ConfigError(ValueError):
    pass


def _int(cfg, dotted, lo=None, hi=None):
    node, parts = cfg, dotted.split(".")
    for p in parts[:-1]:
        node = node[p]
    v = node.get(parts[-1])
    try:
        v = int(str(v).strip() or 0) if not isinstance(v, bool) else int(v)
    except (TypeError, ValueError):
        raise ConfigError(f"{dotted} harus angka, sekarang: {v!r}") from None
    if lo is not None and v < lo:
        v = lo
    if hi is not None and v > hi:
        v = hi
    node[parts[-1]] = v
    return v


def validate(cfg):
    """Normalise types and reject values that would only fail later at runtime."""
    t = cfg["telegram"]
    try:
        t["chat_id"] = int(str(t["chat_id"] or 0).strip())
        t["allowed_user_ids"] = [int(str(x).strip()) for x in (t["allowed_user_ids"] or [t["chat_id"]]) if x]
    except ValueError:
        raise ConfigError("TELEGRAM_CHAT_ID / allowed_user_ids harus angka (chat id pribadi Anda). "
                          "Jalankan `setup` untuk mendeteksinya otomatis.") from None
    _int(cfg, "gitlab.poll_interval_seconds", lo=30, hi=3600)
    _int(cfg, "dashboard.port", lo=1, hi=65535)
    _int(cfg, "review.bot.wait_minutes", lo=0, hi=1440)
    _int(cfg, "review.llm.max_diff_chars", lo=2000, hi=2_000_000)
    _int(cfg, "ai.timeout", lo=10, hi=3600)
    url = str(cfg["gitlab"].get("url") or "").strip().rstrip("/")
    if url and not re.match(r"^https?://", url):
        raise ConfigError(f"gitlab.url harus diawali https:// atau http://, sekarang: {url!r}")
    if url.endswith("/api/v4"):
        url = url[: -len("/api/v4")]
    cfg["gitlab"]["url"] = url
    if cfg["review"]["mode"] not in ("llm", "bot", "bot_then_llm"):
        raise ConfigError("review.mode harus llm | bot | bot_then_llm")
    pf = str(cfg["review"]["llm"].get("post_findings") or "manual").strip().lower()
    if pf not in ("manual", "auto", "off"):
        raise ConfigError("review.llm.post_findings harus manual | auto | off")
    cfg["review"]["llm"]["post_findings"] = pf
    sb = str(cfg["merge"].get("source_branch") or "ask").strip().lower()
    if sb not in ("ask", "keep", "delete"):
        raise ConfigError("merge.source_branch harus ask | keep | delete")
    cfg["merge"]["source_branch"] = sb
    if cfg["teams"]["mode"] not in ("power_automate", "telegram_copy", "off"):
        raise ConfigError("teams.mode harus power_automate | telegram_copy | off")
    if cfg["code_quality"]["report"].get("status_fail_on", "none") not in ("none", "error", "warning"):
        raise ConfigError("code_quality.report.status_fail_on harus none | error | warning")
    _int(cfg, "security.interval_minutes", lo=5, hi=1440)
    _int(cfg, "dora.interval_minutes", lo=10, hi=1440)
    _int(cfg, "dora.lookback_days", lo=7, hi=365)
    if str(cfg["security"].get("alert_min_severity", "high")).lower() not in ("critical", "high", "medium", "low", "info"):
        raise ConfigError("security.alert_min_severity harus critical | high | medium | low | info")
    cfg["security"]["alert_min_severity"] = str(cfg["security"].get("alert_min_severity", "high")).lower()
    if str(cfg["dora"].get("source", "auto")).lower() not in ("auto", "deployments", "pipelines", "merges"):
        raise ConfigError("dora.source harus auto | deployments | pipelines | merges")
    cfg["dora"]["source"] = str(cfg["dora"].get("source") or "auto").lower()
    if cfg["dora"].get("fix_pattern"):
        try:
            re.compile(cfg["dora"]["fix_pattern"])
        except re.error as ex:
            raise ConfigError(f"dora.fix_pattern bukan regex yang valid: {ex}") from None
    tb = cfg["teamboard"]
    _int(cfg, "teamboard.period_days", lo=7, hi=365)
    _int(cfg, "teamboard.stuck_days", lo=1, hi=60)
    try:
        tb["overload_ratio"] = max(1.0, float(tb.get("overload_ratio") or 1.5))
        w = {**DEFAULTS["teamboard"]["weights"], **(tb.get("weights") or {})}
        tb["weights"] = {k: min(1.0, max(0.0, float(w[k]))) for k in DEFAULTS["teamboard"]["weights"]}
    except (TypeError, ValueError):
        raise ConfigError("teamboard.weights dan overload_ratio harus angka") from None
    tk = cfg["tracker"]
    tk["provider"] = str(tk.get("provider") or "jira").strip().lower()
    if tk["provider"] not in ("jira", "plane", "none"):
        raise ConfigError("tracker.provider harus jira | plane | none")
    for sec in ("jira", "plane"):
        node = tk.setdefault(sec, {})
        for k in ("projects",):
            v = node.get(k) or []
            if isinstance(v, str):
                v = [x.strip() for x in v.split(",") if x.strip()]
            node[k] = v
        if isinstance(node.get("verify_ssl"), str):
            node["verify_ssl"] = node["verify_ssl"].strip().lower() in ("true", "1", "yes", "on")
    w = tk["plane"].get("write", False)
    tk["plane"]["write"] = (w.strip().lower() in ("true", "1", "yes", "on")) if isinstance(w, str) else bool(w)
    pc = tk["plane"].get("cycles")
    pc = pc if isinstance(pc, dict) else {}
    pc = {**DEFAULTS["tracker"]["plane"]["cycles"], **pc}
    if isinstance(pc["enabled"], str):
        pc["enabled"] = pc["enabled"].strip().lower() in ("true", "1", "yes", "on")
    try:
        pc["history"] = min(12, max(1, int(pc["history"])))
    except (TypeError, ValueError):
        raise ConfigError("tracker.plane.cycles.history harus angka 1 sampai 12") from None
    pc["view"] = str(pc.get("view") or "").strip().lower()
    for fld in ("capacity", "days_off"):
        raw = pc.get(fld)
        raw = raw if isinstance(raw, dict) else {}
        clean = {}
        for k, v in raw.items():
            try:
                n = float(v)
                if n < 0:
                    raise ValueError
            except (TypeError, ValueError):
                raise ConfigError(f"tracker.plane.cycles.{fld}: nilai untuk '{k}' harus angka 0 atau lebih") from None
            clean[str(k).strip()] = int(n) if n == int(n) else n
        pc[fld] = clean
    try:
        pc["max_estimate"] = max(0.0, float(pc.get("max_estimate") or 0))
    except (TypeError, ValueError):
        raise ConfigError("tracker.plane.cycles.max_estimate harus angka 0 atau lebih") from None
    tk["plane"]["cycles"] = pc
    if str(tk["jira"].get("flavor") or "auto").lower() not in ("auto", "server", "cloud"):
        raise ConfigError("tracker.jira.flavor harus auto | server | cloud")
    if str(tk["jira"].get("auth") or "auto").lower() not in ("auto", "bearer", "basic"):
        raise ConfigError("tracker.jira.auth harus auto | bearer | basic")
    dl = cfg["delivery"]
    dl["group_by"] = str(dl.get("group_by") or "ai").strip().lower()
    if dl["group_by"] not in ("ai", "label", "milestone", "ticket"):
        raise ConfigError("delivery.group_by harus ai | label | milestone | ticket")
    dl["source"] = str(dl.get("source") or "assignee").strip().lower()
    if dl["source"] not in ("assignee", "mrpilot"):
        raise ConfigError("delivery.source harus assignee | mrpilot")
    dl["credit_by"] = str(dl.get("credit_by") or "assignee").strip().lower()
    if dl["credit_by"] not in ("assignee", "author"):
        raise ConfigError("delivery.credit_by harus assignee | author")
    if str(dl.get("weekly_day") or "fri").lower()[:3] not in ("mon", "tue", "wed", "thu", "fri", "sat", "sun"):
        raise ConfigError("delivery.weekly_day harus mon | tue | wed | thu | fri | sat | sun")
    if not isinstance(dl.get("team") or [], list):
        raise ConfigError("delivery.team harus daftar, mis. [{username: budi, name: Mas Budi, team: BE}]")
    for sec in ("security", "dora"):
        if not isinstance(cfg[sec].get("projects") or [], list):
            raise ConfigError(f"{sec}.projects harus daftar, mis. [\"grup/repo\"]")
    if isinstance(cfg["dora"].get("incident_labels"), str):
        cfg["dora"]["incident_labels"] = [x.strip() for x in cfg["dora"]["incident_labels"].split(",") if x.strip()]
    for k in ("gitlab.verify_ssl", "code_quality.enabled", "dashboard.enabled", "security.enabled", "dora.enabled",
              "security.mr_check", "dora.weekly_report", "delivery.enabled", "delivery.weekly_telegram",
              "delivery.include_open"):
        a, b = k.split(".")
        v = cfg[a][b]
        if isinstance(v, str):
            cfg[a][b] = v.strip().lower() in ("true", "1", "yes", "on")
    w = cfg["gitlab"].get("watch")
    if isinstance(w, str):
        w = [x.strip() for x in w.split(",")]
    w = [str(x).strip().lower() for x in (w or []) if str(x).strip()]
    if not w or any(x not in ("reviewer", "assignee") for x in w):
        raise ConfigError("gitlab.watch harus berisi reviewer dan/atau assignee, mis. [reviewer, assignee]")
    cfg["gitlab"]["watch"] = w
    if not isinstance(cfg["gitlab"].get("projects") or [], list):
        raise ConfigError("gitlab.projects harus daftar, mis. [\"grup/repo\"]")


def require(cfg, *keys):
    """Raise a readable error if required settings are empty."""
    missing = []
    for dotted in keys:
        node = cfg
        for part in dotted.split("."):
            node = node.get(part) if isinstance(node, dict) else None
        if not node:
            missing.append(dotted)
    if missing:
        raise ValueError("Config belum diisi: " + ", ".join(missing))
