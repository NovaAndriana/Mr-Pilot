"""install.ps1 + perubahan setup.ps1, dijalankan dengan `docker` tiruan (butuh pwsh; tanpa Docker daemon)."""
import http.server
import os
import re
import shutil
import subprocess
import threading
import zipfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PWSH = shutil.which("pwsh") or os.environ.get("PWSH")

# ---------------------------------------------------------------- statis (selalu jalan)


def _read(name):
    with open(os.path.join(ROOT, name), "rb") as f:
        return f.read()


def test_install_ps1_is_ascii_only():
    # Windows PowerShell 5.1 membaca file tanpa BOM sebagai ANSI; teks non-ASCII jadi rusak.
    bad = [i for i, ln in enumerate(_read("install.ps1").decode("utf-8").splitlines(), 1) if not ln.isascii()]
    assert not bad, f"karakter non-ASCII di baris {bad}"


def test_install_ps1_has_no_exit_outside_file_mode():
    # `irm | iex` berjalan di sesi pengguna: exit akan menutup jendela PowerShell mereka.
    src = _read("install.ps1").decode("utf-8")
    code = [ln for ln in src.splitlines() if not ln.lstrip().startswith("#")]
    exits = [ln.strip() for ln in code if re.search(r"\bexit\b", ln)]
    assert len(exits) == 1 and exits[0].endswith("{ exit $global:MrpExitCode }") and "MyCommand.Path" in exits[0], exits
    assert "MyInvocation.MyCommand.Path" in src


def test_install_ps1_avoids_syntax_powershell_5_does_not_have():
    src = "\n".join(ln for ln in _read("install.ps1").decode("utf-8").splitlines() if not ln.lstrip().startswith("#"))
    assert "??" not in src and "?." not in src and "&&" not in src and "||" not in src
    assert not re.search(r"\$\w+\s*\?\s", src), "operator ternary tidak ada di PowerShell 5.1"


def test_setup_ps1_keeps_bom_and_crlf_policy():
    b = _read("setup.ps1")
    assert b.startswith(b"\xef\xbb\xbf"), "setup.ps1 berisi karakter non-ASCII: harus tetap ber-BOM untuk PS 5.1"
    assert b"-NonInteractive" in b and b"Fetch-Image" in b


# ---------------------------------------------------------------- dinamis (pwsh + docker tiruan)
SHIM = r'''#!/usr/bin/env bash
echo "docker $*" >> "$SHIM_LOG"
case "$1" in
  info) exit 0 ;;
  compose)
    shift
    case "$1" in
      version) echo "Docker Compose version v2"; exit 0 ;;
      pull) [ "${SHIM_PULL_FAIL:-0}" = 1 ] && { echo "denied: pull access denied" >&2; exit 1; }; exit 0 ;;
      run) case " $* " in *" setup "*) mkdir -p data; : > data/config.yaml; echo "DASHBOARD_PASSWORD=$SHIM_PW" > data/.env ;; esac; exit 0 ;;
      *) exit 0 ;;
    esac ;;
esac
exit 0
'''


def build_zip(path, root="Mr-Pilot-main"):
    skip = {".git", "data", "__pycache__", ".pytest_cache", ".venv", "node_modules"}
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for base, dirs, files in os.walk(ROOT):
            dirs[:] = [d for d in dirs if d not in skip]
            for f in files:
                if f == ".env" or f.endswith((".pyc", ".bak", ".zip")):
                    continue
                full = os.path.join(base, f)
                z.write(full, f"{root}/{os.path.relpath(full, ROOT)}")


class Health(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


needs_pwsh = pytest.mark.skipif(not PWSH or os.name == "nt", reason="pwsh (Linux/macOS) tidak ada")


@pytest.fixture
def env(tmp_path):
    srv = http.server.HTTPServer(("127.0.0.1", 0), Health)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    shim = tmp_path / "bin"
    shim.mkdir()
    (shim / "docker").write_text(SHIM)
    (shim / "docker").chmod(0o755)
    z = tmp_path / "src.zip"
    build_zip(str(z))
    home = tmp_path / "home"
    home.mkdir()
    e = dict(os.environ, HOME=str(home), PATH=f"{shim}:{os.environ['PATH']}", SHIM_LOG=str(tmp_path / "docker.log"),
             MRP_DIR=str(home / "mr-pilot"), MRP_SOURCE_URL=str(z), MRP_ALLOW_ANY_OS="1", TMPDIR=str(tmp_path),
             MRP_DOCKER_WAIT_TRIES="1", SHIM_PW="x" + os.urandom(6).hex())
    for k in ("MRP_IMAGE", "MRP_REF", "MRP_YES", "MRP_SERVER", "MRP_REPO"):
        e.pop(k, None)
    e["_port"] = str(srv.server_address[1])
    yield e, tmp_path
    srv.shutdown()


def run(env, *args, check=True, port=True, stdin=subprocess.DEVNULL):
    e, tmp = env
    e = dict(e)
    p = e.pop("_port")
    argv = [PWSH, "-NoProfile", "-File", os.path.join(ROOT, "install.ps1"), *args]
    if port and "-Uninstall" not in args and "-Port" not in args:
        argv += ["-Port", p]
    r = subprocess.run(argv, env=e, capture_output=True, text=True, timeout=180, stdin=stdin)
    if check:
        assert r.returncode == 0, r.stdout + r.stderr
    return r


def calls(tmp):
    p = tmp / "docker.log"
    return p.read_text().splitlines() if p.exists() else []


def dotenv(path):
    out = {}
    for line in path.read_text().splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            out[k] = v
    return out


@needs_pwsh
def test_fresh_install_pulls_image_and_configures(env):
    e, tmp = env
    r = run(env, "-NoOpen")
    d = tmp / "home" / "mr-pilot"
    assert (d / "setup.ps1").exists() and (d / "docker-compose.yml").exists() and (d / "install.ps1").exists()
    assert (d / ".env.example").exists() or (d / ".github").exists(), "file berawalan titik ikut tersalin"
    conf = dotenv(d / ".env")
    assert conf["MRP_IMAGE"] == "ghcr.io/novaandriana/mr-pilot:latest"
    assert conf["MRP_BIND"] == "127.0.0.1" and conf["MRP_PORT"] == e["_port"]
    log = calls(tmp)
    assert any(c.startswith("docker compose pull") for c in log)
    assert not any(c.startswith("docker compose build") for c in log)
    assert any(" run " in c and " setup" in c and "--non-interactive" in c for c in log), "tanpa terminal -> non-interaktif"
    assert any(c.startswith("docker compose up") for c in log)
    assert "Selesai" in r.stdout and (d / ".mrp-ref").read_text().strip() == "main"


@needs_pwsh
def test_falls_back_to_build_when_image_cannot_be_pulled(env):
    env[0]["SHIM_PULL_FAIL"] = "1"
    r = run(env, "-NoOpen")
    log = calls(env[1])
    assert any(c.startswith("docker compose pull") for c in log) and any(c.startswith("docker compose build") for c in log)
    assert "build dari source" in r.stdout


@needs_pwsh
def test_no_image_flag_builds_without_pull(env):
    run(env, "-NoOpen", "-NoImage")
    log = calls(env[1])
    d = env[1] / "home" / "mr-pilot"
    assert not any(c.startswith("docker compose pull") for c in log) and any(c.startswith("docker compose build") for c in log)
    assert "MRP_IMAGE" not in dotenv(d / ".env")


@needs_pwsh
def test_pinned_ref_sets_image_tag(env):
    run(env, "-NoOpen", "-Ref", "v1.2.3")
    d = env[1] / "home" / "mr-pilot"
    assert dotenv(d / ".env")["MRP_IMAGE"] == "ghcr.io/novaandriana/mr-pilot:v1.2.3"


@needs_pwsh
def test_rerun_updates_and_keeps_data(env):
    run(env, "-NoOpen")
    d = env[1] / "home" / "mr-pilot"
    (d / "data" / "keep.txt").write_text("jangan hilang")
    conf_before = (d / "data" / "config.yaml").read_text()
    (env[1] / "docker.log").unlink()
    r = run(env, "-NoOpen")
    assert (d / "data" / "keep.txt").read_text() == "jangan hilang"
    assert (d / "data" / "config.yaml").read_text() == conf_before
    log = calls(env[1])
    assert not any(" run " in c and " setup" in c for c in log), "update tidak menjalankan wizard lagi"
    assert any(c.startswith("docker compose up") for c in log) and "update" in r.stdout


@needs_pwsh
def test_custom_image_is_kept(env):
    d = env[1] / "home" / "mr-pilot"
    d.mkdir(parents=True)
    (d / ".env").write_text("MRP_IMAGE=registry.local/mrp:7\n")
    # folder berisi hanya .env bukan instalasi MRP: lakukan instal dulu, lalu ganti image
    shutil.rmtree(d)
    run(env, "-NoOpen")
    (d / ".env").write_text((d / ".env").read_text() + "MRP_IMAGE=registry.local/mrp:7\n")
    run(env, "-NoOpen")
    assert dotenv(d / ".env")["MRP_IMAGE"] == "registry.local/mrp:7"


@needs_pwsh
def test_refuses_foreign_folder(env):
    d = env[1] / "home" / "mr-pilot"
    d.mkdir(parents=True)
    (d / "dokumen.txt").write_text("punya orang lain")
    r = run(env, "-NoOpen", check=False)
    assert r.returncode != 0 and "bukan instalasi MR Pilot" in r.stdout + r.stderr
    assert [p.name for p in d.iterdir()] == ["dokumen.txt"]


@needs_pwsh
@pytest.mark.parametrize("bad", ["/", "HOME"])
def test_refuses_dangerous_dirs(env, bad):
    target = env[0]["HOME"] if bad == "HOME" else bad
    r = run(env, "-NoOpen", "-Dir", target, check=False)
    assert r.returncode != 0 and "tidak valid" in r.stdout + r.stderr


@needs_pwsh
def test_bad_archive_is_rejected(env):
    bad = env[1] / "bad.zip"
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("Other/readme.txt", "bukan MR Pilot")
    env[0]["MRP_SOURCE_URL"] = str(bad)
    r = run(env, "-NoOpen", check=False)
    assert r.returncode != 0 and "bukan MR Pilot" in r.stdout + r.stderr
    assert not (env[1] / "home" / "mr-pilot" / "setup.ps1").exists()


@needs_pwsh
def test_missing_archive_reports_download_failure(env):
    env[0]["MRP_SOURCE_URL"] = "http://127.0.0.1:1/tidak-ada.zip"
    r = run(env, "-NoOpen", check=False)
    assert r.returncode != 0 and "Tidak bisa mengunduh" in r.stdout + r.stderr


@needs_pwsh
def test_docker_not_running_gives_actionable_message(env):
    (env[1] / "bin" / "docker").write_text("#!/usr/bin/env bash\nexit 1\n")
    r = run(env, "-NoOpen", check=False)
    out = r.stdout + r.stderr
    assert r.returncode != 0 and "Docker belum berjalan" in out and "perintah instalasi yang sama" in out
    assert not (env[1] / "home" / "mr-pilot").exists(), "Docker dicek sebelum mengunduh apa pun"


@needs_pwsh
def test_refuses_non_windows_without_override(env):
    env[0].pop("MRP_ALLOW_ANY_OS")
    r = run(env, "-NoOpen", check=False)
    assert r.returncode != 0 and "install.sh" in r.stdout + r.stderr


@needs_pwsh
def test_flags_are_forwarded_to_setup(env):
    run(env, "-NoOpen", "-Server", "-WithClaudeCode")
    d = env[1] / "home" / "mr-pilot"
    conf = dotenv(d / ".env")
    assert conf["MRP_BIND"] == "0.0.0.0" and conf["INSTALL_CLAUDE_CODE"] == "true"


@needs_pwsh
def test_env_vars_work_for_iex_mode(env):
    env[0]["MRP_SERVER"] = "1"
    env[0]["MRP_YES"] = "1"
    run(env, "-NoOpen")
    assert dotenv(env[1] / "home" / "mr-pilot" / ".env")["MRP_BIND"] == "0.0.0.0"


@needs_pwsh
def test_iex_style_invocation_with_scriptblock(env):
    """Cara pakai yang didokumentasikan: [scriptblock]::Create(<isi skrip>) dengan parameter, tanpa file."""
    e, tmp = env
    e = dict(e)
    port = e.pop("_port")
    code = (f"& ([scriptblock]::Create((Get-Content -Raw '{os.path.join(ROOT, 'install.ps1')}'))) -NoOpen -Port {port}; "
            "'RC=' + $global:MrpExitCode")
    r = subprocess.run([PWSH, "-NoProfile", "-Command", code], env=e, capture_output=True, text=True, timeout=180,
                       stdin=subprocess.DEVNULL)
    assert r.returncode == 0 and "RC=0" in r.stdout, r.stdout + r.stderr
    assert (tmp / "home" / "mr-pilot" / "setup.ps1").exists()


@needs_pwsh
def test_iex_pipe_does_not_close_session_on_failure(env):
    e, tmp = env
    e = dict(e)
    e.pop("_port")
    e["MRP_SOURCE_URL"] = str(tmp / "tidak-ada.zip")
    code = f"Get-Content -Raw '{os.path.join(ROOT, 'install.ps1')}' | Invoke-Expression; 'MASIH-HIDUP rc=' + $global:MrpExitCode"
    r = subprocess.run([PWSH, "-NoProfile", "-Command", code], env=e, capture_output=True, text=True, timeout=180,
                       stdin=subprocess.DEVNULL)
    assert "MASIH-HIDUP rc=1" in r.stdout, r.stdout + r.stderr


@needs_pwsh
def test_uninstall_keeps_data_then_purge_removes(env):
    run(env, "-NoOpen")
    d = env[1] / "home" / "mr-pilot"
    r = run(env, "-Uninstall")
    assert d.exists() and (d / "data" / "config.yaml").exists() and "Data tetap ada" in r.stdout
    assert any(c.startswith("docker compose down") for c in calls(env[1]))
    r = run(env, "-Uninstall", "-Purge", check=False)
    assert r.returncode != 0 and d.exists(), "purge tanpa terminal dan tanpa -Yes harus ditolak"
    run(env, "-Uninstall", "-Purge", "-Yes")
    assert not d.exists()


@needs_pwsh
def test_uninstall_without_install_fails(env):
    r = run(env, "-Uninstall", check=False)
    assert r.returncode != 0 and "tidak ditemukan" in r.stdout + r.stderr


@needs_pwsh
def test_setup_ps1_syntax_parses_cleanly():
    for name in ("setup.ps1", "install.ps1"):
        code = ("$e=$null;[void][System.Management.Automation.Language.Parser]::ParseFile("
                f"'{os.path.join(ROOT, name)}',[ref]$null,[ref]$e);$e.Count")
        r = subprocess.run([PWSH, "-NoProfile", "-Command", code], capture_output=True, text=True, timeout=60)
        assert r.stdout.strip() == "0", f"{name}: {r.stdout}{r.stderr}"
