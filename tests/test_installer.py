"""install.sh dan perubahan di setup.sh, dijalankan dengan `docker` tiruan (tanpa Docker daemon).

Yang diuji: alur instalasi baru, update yang tidak menyentuh data, fallback build bila image tidak bisa diambil,
mode 'curl | bash' tanpa terminal, uninstall, dan penjagaan terhadap folder yang salah.
"""
import http.server
import io
import os
import shutil
import subprocess
import tarfile
import threading

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASH = shutil.which("bash")
pytestmark = pytest.mark.skipif(not BASH or os.name == "nt", reason="butuh bash")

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


def build_tarball(path, extra=None):
    skip = {".git", "data", "__pycache__", ".pytest_cache", ".venv", "node_modules"}
    with tarfile.open(path, "w:gz") as tf:
        for base, dirs, files in os.walk(ROOT):
            dirs[:] = [d for d in dirs if d not in skip]
            for f in files:
                if f in (".env",) or f.endswith((".pyc", ".bak", ".zip")):
                    continue
                full = os.path.join(base, f)
                tf.add(full, arcname="Mr-Pilot-main/" + os.path.relpath(full, ROOT))
        for name, content in (extra or {}).items():
            ti = tarfile.TarInfo("Mr-Pilot-main/" + name)
            ti.size = len(content)
            tf.addfile(ti, io.BytesIO(content))


class Health(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, *a):
        pass


@pytest.fixture
def env(tmp_path):
    srv = http.server.HTTPServer(("127.0.0.1", 0), Health)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    shim = tmp_path / "bin"
    shim.mkdir()
    (shim / "docker").write_text(SHIM)
    (shim / "docker").chmod(0o755)
    tgz = tmp_path / "src.tgz"
    build_tarball(str(tgz))
    home = tmp_path / "home"
    home.mkdir()
    e = dict(os.environ, HOME=str(home), PATH=f"{shim}:{os.environ['PATH']}", SHIM_LOG=str(tmp_path / "docker.log"),
             MRP_DIR=str(home / "mr-pilot"), MRP_SOURCE_URL=f"file://{tgz}", TMPDIR=str(tmp_path),
             SHIM_PW="x" + os.urandom(6).hex())   # nilai acak per tes, bukan rahasia sungguhan
    e.pop("MRP_IMAGE", None)
    e["_port"] = str(srv.server_address[1])
    yield e, tmp_path
    srv.shutdown()


def run(env, *args, script=None, check=True, shim_dir=None):
    e, tmp = env
    e = dict(e)
    port = e.pop("_port")
    argv = [BASH, script or os.path.join(ROOT, "install.sh"), *args]
    kw = dict(env=e, capture_output=True, text=True, timeout=120, start_new_session=True)   # tanpa terminal
    if script == "-s":
        argv = [BASH, "-s", "--", *args]
        kw["input"] = open(os.path.join(ROOT, "install.sh")).read()
    else:
        kw["stdin"] = subprocess.DEVNULL
    if "--uninstall" not in args and not any(a.startswith("--port=") for a in args):
        argv.append(f"--port={port}")
    r = subprocess.run(argv, **kw)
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


def test_fresh_install_pulls_image_and_configures(env):
    e, tmp = env
    r = run(env, "--no-open")
    d = tmp / "home" / "mr-pilot"
    assert (d / "setup.sh").exists() and (d / "docker-compose.yml").exists() and (d / "install.sh").exists()
    conf = dotenv(d / ".env")
    assert conf["MRP_IMAGE"] == "ghcr.io/novaandriana/mr-pilot:latest"
    assert conf["MRP_BIND"] == "127.0.0.1" and conf["MRP_PORT"] == e["_port"], "wizard Docker tetap mengisi .env"
    log = calls(tmp)
    assert any(c.startswith("docker compose pull") for c in log)
    assert not any(c.startswith("docker compose build") for c in log), "image ada, tidak perlu build"
    assert any(" run " in c and " setup" in c for c in log) and any(c.startswith("docker compose up") for c in log)
    assert "Dashboard" in r.stdout and e["SHIM_PW"] in r.stdout and "Selesai" in r.stdout


def test_falls_back_to_build_when_image_cannot_be_pulled(env):
    e, tmp = env
    env[0]["SHIM_PULL_FAIL"] = "1"
    r = run(env, "--no-open")
    log = calls(tmp)
    assert any(c.startswith("docker compose pull") for c in log) and any(c.startswith("docker compose build") for c in log)
    assert "build dari source" in r.stdout


def test_no_image_flag_builds_from_source(env):
    e, tmp = env
    run(env, "--no-open", "--no-image")
    d = tmp / "home" / "mr-pilot"
    assert "MRP_IMAGE" not in dotenv(d / ".env")
    log = calls(tmp)
    assert not any(c.startswith("docker compose pull") for c in log) and any(c.startswith("docker compose build") for c in log)


def test_release_tag_pins_image_and_other_branch_has_no_image(env):
    e, tmp = env
    run(env, "--no-open", "--ref=v1.2.0")
    assert dotenv(tmp / "home" / "mr-pilot" / ".env")["MRP_IMAGE"] == "ghcr.io/novaandriana/mr-pilot:v1.2.0"
    shutil.rmtree(tmp / "home" / "mr-pilot")
    run(env, "--no-open", "--ref=feature-x")
    assert "MRP_IMAGE" not in dotenv(tmp / "home" / "mr-pilot" / ".env"), "branch lain tidak punya image di GHCR"


def test_rerun_updates_source_but_never_touches_data(env):
    e, tmp = env
    run(env, "--no-open")
    d = tmp / "home" / "mr-pilot"
    (d / "data" / ".env").write_text("CATATAN_SAYA=jangan-hilang\n")
    (d / "data" / "config.yaml").write_text("gitlab:\n  url: https://gl.example\n")
    (d / ".env").write_text((d / ".env").read_text() + "MRP_IMAGE_NOTE=ubahan-saya\n")
    new = tmp / "new.tgz"
    build_tarball(str(new), extra={"FILE_BARU.txt": b"v2"})
    e["MRP_SOURCE_URL"] = f"file://{new}"
    (tmp / "docker.log").unlink()
    r = run(env, "--no-open")
    assert (d / "FILE_BARU.txt").read_text() == "v2", "source diperbarui"
    assert "CATATAN_SAYA=jangan-hilang" in (d / "data" / ".env").read_text()
    assert "gl.example" in (d / "data" / "config.yaml").read_text()
    assert "MRP_IMAGE_NOTE=ubahan-saya" in (d / ".env").read_text()
    log = calls(tmp)
    assert not any(" run " in c and " setup" in c for c in log), "sudah terkonfigurasi: wizard tidak diulang"
    assert any(c.startswith("docker compose pull") for c in log) and any(c.startswith("docker compose up") for c in log)
    assert "setup (update)" in r.stdout


def test_existing_custom_image_is_kept(env):
    e, tmp = env
    run(env, "--no-open")
    d = tmp / "home" / "mr-pilot"
    text = (d / ".env").read_text().replace("MRP_IMAGE=ghcr.io/novaandriana/mr-pilot:latest",
                                            "MRP_IMAGE=registry.kantor.id/mrp:1.0")
    (d / ".env").write_text(text)
    run(env, "--no-open")
    assert dotenv(d / ".env")["MRP_IMAGE"] == "registry.kantor.id/mrp:1.0", "image buatan sendiri tidak ditimpa"


def test_piped_mode_without_terminal_is_non_interactive(env):
    e, tmp = env
    r = run(env, "--no-open", script="-s")
    log = calls(tmp)
    assert any(" run " in c and "setup --non-interactive" in c for c in log), "tanpa terminal: wizard non-interaktif"
    assert "tidak ada terminal interaktif" in r.stdout
    assert (tmp / "home" / "mr-pilot" / "setup.sh").exists()


def test_refuses_foreign_folder(env):
    e, tmp = env
    d = tmp / "home" / "mr-pilot"
    d.mkdir(parents=True)
    (d / "dokumen-penting.txt").write_text("jangan ditimpa")
    r = run(env, "--no-open", check=False)
    assert r.returncode != 0 and "bukan instalasi MR Pilot" in (r.stdout + r.stderr)
    assert (d / "dokumen-penting.txt").read_text() == "jangan ditimpa" and not (d / "setup.sh").exists()


def test_bad_download_and_bad_archive_fail_cleanly(env):
    e, tmp = env
    e["MRP_SOURCE_URL"] = f"file://{tmp}/tidak-ada.tgz"
    r = run(env, "--no-open", check=False)
    assert r.returncode != 0 and "Tidak bisa mengunduh" in (r.stdout + r.stderr)
    junk = tmp / "junk.tgz"
    with tarfile.open(junk, "w:gz") as tf:
        ti = tarfile.TarInfo("x/readme.txt")
        ti.size = 2
        tf.addfile(ti, io.BytesIO(b"hi"))
    e["MRP_SOURCE_URL"] = f"file://{junk}"
    r = run(env, "--no-open", check=False)
    assert r.returncode != 0 and "bukan MR Pilot" in (r.stdout + r.stderr)
    assert not (tmp / "home" / "mr-pilot" / "setup.sh").exists()


def test_unsupported_os(env):
    e, tmp = env
    shim = tmp / "bin"
    (shim / "uname").write_text("#!/bin/sh\necho FreeBSD\n")
    (shim / "uname").chmod(0o755)
    r = run(env, "--no-open", check=False)
    assert r.returncode != 0 and "install.ps1" in (r.stdout + r.stderr)


def test_uninstall_keeps_data_unless_purged(env):
    e, tmp = env
    run(env, "--no-open")
    d = tmp / "home" / "mr-pilot"
    r = run(env, "--uninstall")
    assert d.exists() and (d / "data" / ".env").exists() and "Data tetap ada" in r.stdout
    assert any(c.startswith("docker compose down") for c in calls(tmp))
    r = run(env, "--uninstall", "--purge", check=False)
    assert r.returncode != 0 and d.exists(), "tanpa terminal dan tanpa -y: tidak boleh menghapus"
    run(env, "--uninstall", "--purge", "-y")
    assert not d.exists()
    r = run(env, "--uninstall", check=False)
    assert r.returncode != 0 and "tidak ditemukan" in (r.stdout + r.stderr)


def test_dangerous_dirs_are_rejected(env):
    e, tmp = env
    for bad in ("/", e["HOME"]):
        e["MRP_DIR"] = bad
        r = run(env, "--no-open", "--uninstall", "--purge", "-y", check=False)
        assert r.returncode != 0 and "tidak valid" in (r.stdout + r.stderr)
    assert os.path.isdir(e["HOME"])


@pytest.mark.parametrize("name", ["install.sh", "setup.sh"])
def test_scripts_are_bash32_safe_and_parse(name):
    """macOS memakai bash 3.2: tanpa array asosiatif, ${x,,}, mapfile, &>>, dan ${arr[@]} kosong di bawah set -u."""
    path = os.path.join(ROOT, name)
    assert subprocess.run([BASH, "-n", path], capture_output=True).returncode == 0
    src = open(path).read()
    for bad in ("declare -A", "mapfile", "readarray", "&>>", ",,}", "^^}", "${!"):
        assert bad not in src, f"{name} memakai {bad} yang tidak ada di bash 3.2"
    assert "\r" not in src, "baris baru Windows (CRLF) merusak skrip di Linux/macOS"


def test_shellcheck_install_if_available():
    sc = shutil.which("shellcheck")
    if not sc:
        pytest.skip("shellcheck tidak terpasang")
    r = subprocess.run([sc, "-S", "warning", os.path.join(ROOT, "install.sh")], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout
