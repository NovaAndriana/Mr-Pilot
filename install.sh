#!/usr/bin/env bash
# MR Pilot — instalasi satu perintah untuk macOS, Linux, dan WSL.
#
#   curl -fsSL https://raw.githubusercontent.com/NovaAndriana/Mr-Pilot/main/install.sh | bash
#   curl -fsSL https://raw.githubusercontent.com/NovaAndriana/Mr-Pilot/main/install.sh | bash -s -- --server --port=8787
#
# Yang dikerjakan: cek Docker (dipasang jika belum ada) -> unduh MR Pilot ke ~/mr-pilot -> ambil image siap pakai
# (jika tidak bisa, build dari source) -> wizard konfigurasi -> jalan -> buka dashboard.
# Menjalankan perintah yang sama lagi = update ke versi terbaru; data (token, config, database) tidak disentuh.
#
# Opsi installer:
#   --dir=PATH        folder instalasi (default ~/mr-pilot, atau env MRP_DIR)
#   --ref=VERSI       tag rilis (mis. v1.2.0) atau branch; default rilis terbaru, jika belum ada rilis: main
#   --no-image        jangan ambil image dari GHCR, selalu build dari source
#   --no-open         jangan buka browser di akhir
#   --uninstall       hentikan container (data tetap ada); tambah --purge untuk menghapus folder + data
#   -y, --yes, --non-interactive   tanpa pertanyaan (wizard memakai nilai dari environment)
# Opsi lain diteruskan ke setup.sh: --server --local --port=N --with-claude-code --with-ollama[=model]
#
# Seluruh skrip dibungkus fungsi main() supaya aman dijalankan lewat pipe: bash sudah membaca habis skripnya
# sebelum stdin dialihkan ke terminal untuk wizard.
set -euo pipefail

say() { echo "==> $*"; }
die() { echo "GAGAL: $*" >&2; exit 1; }

# Tulis KEY=VAL ke file .env (ganti baris yang ada, atau tambahkan).
env_set() { # env_set file KEY VAL
  touch "$1"
  if grep -q "^$2=" "$1"; then sed -i.bak "s|^$2=.*|$2=$3|" "$1" && rm -f "$1.bak"; else echo "$2=$3" >> "$1"; fi
}
env_get() { { grep -E "^$2=" "$1" 2>/dev/null || true; } | tail -1 | cut -d= -f2- | tr -d '"'; }

main() {
  local REPO="${MRP_REPO:-NovaAndriana/Mr-Pilot}" DIR="${MRP_DIR:-$HOME/mr-pilot}" REF="${MRP_REF:-}"
  local SRC_URL="${MRP_SOURCE_URL:-}"   # tes / mirror internal: alamat tarball (boleh file://)
  local USE_IMAGE=1 UNINSTALL=0 PURGE=0 YES=0 ASSUME=0 OPEN=1 arg
  local ARGS=()
  for arg in "$@"; do
    case "$arg" in
      --dir=*) DIR=${arg#*=} ;;
      --ref=*) REF=${arg#*=} ;;
      --no-image) USE_IMAGE=0 ;;
      --no-open) OPEN=0 ;;
      --uninstall) UNINSTALL=1 ;;
      --purge) PURGE=1 ;;
      -y|--yes|--non-interactive) YES=1; ASSUME=1; ARGS+=("$arg") ;;   # ASSUME: jawaban "ya" yang diminta pengguna
      -h|--help) sed -n '2,22p' "${BASH_SOURCE[0]:-$0}" 2>/dev/null || echo "Lihat https://github.com/$REPO#instalasi-satu-perintah"; exit 0 ;;
      *) ARGS+=("$arg") ;;
    esac
  done

  # ---- sistem operasi
  local os; os=$(uname -s)
  case "$os" in
    Linux|Darwin) ;;
    *) die "Sistem $os tidak didukung oleh install.sh. Windows: pakai install.ps1 (PowerShell), atau jalankan ini di WSL." ;;
  esac
  command -v curl >/dev/null 2>&1 || die "Butuh curl. Linux: sudo apt install curl (atau dnf/yum). macOS: sudah bawaan."
  command -v tar >/dev/null 2>&1 || die "Butuh tar."
  [ -n "${HOME:-}" ] || die "Variabel HOME kosong."
  case "$DIR" in /|"$HOME"|"") die "Folder instalasi tidak valid: '$DIR'" ;; esac

  # ---- terminal: dengan 'curl | bash' stdin adalah pipe, wizard butuh terminal sungguhan
  if [ ! -t 0 ]; then
    if [ -r /dev/tty ] && (: < /dev/tty) 2>/dev/null; then
      exec < /dev/tty
    elif [ "$YES" = 0 ]; then
      YES=1; ARGS+=("--non-interactive")
      echo "Catatan: tidak ada terminal interaktif, memakai mode non-interaktif (nilai default / environment)."
      echo "         Isi token dengan: cd $DIR && ./setup.sh config"
    fi
  fi

  # ---- uninstall
  if [ "$UNINSTALL" = 1 ]; then
    [ -f "$DIR/setup.sh" ] && [ -f "$DIR/docker-compose.yml" ] || die "MR Pilot tidak ditemukan di $DIR."
    if command -v docker >/dev/null 2>&1; then
      say "Menghentikan MR Pilot"
      (cd "$DIR" && ./setup.sh stop) || echo "    (container sudah berhenti / Docker tidak berjalan)"
    fi
    if [ "$PURGE" = 1 ]; then
      if [ "$ASSUME" = 0 ]; then
        [ -t 0 ] || die "Konfirmasi penghapusan butuh terminal. Tambahkan -y jika benar-benar ingin menghapus $DIR."
        local a=""
        read -r -p "    HAPUS $DIR beserta data (token, config, database)? ketik 'hapus': " a || true
        [ "$a" = hapus ] || die "Dibatalkan."
      fi
      rm -rf "$DIR"
      say "Dihapus: $DIR"
    else
      say "Selesai. Data tetap ada di $DIR/data. Hapus semuanya: install.sh --uninstall --purge"
    fi
    return 0
  fi

  # ---- versi yang dipasang
  local tarball_url="" image_tag=""
  if [ -z "$SRC_URL" ] && [ -z "$REF" ]; then
    REF=$(curl -fsS "https://api.github.com/repos/$REPO/releases/latest" 2>/dev/null \
          | sed -n 's/.*"tag_name"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' | head -1 || true)
  fi
  REF=${REF:-main}
  case "$REF" in
    [vV][0-9]*|[0-9]*) tarball_url="https://github.com/$REPO/archive/refs/tags/$REF.tar.gz"; image_tag=$REF ;;
    main)              tarball_url="https://github.com/$REPO/archive/refs/heads/main.tar.gz"; image_tag=latest ;;
    *)                 tarball_url="https://github.com/$REPO/archive/refs/heads/$REF.tar.gz" ;;   # branch lain: tanpa image
  esac
  [ -z "$SRC_URL" ] || tarball_url=$SRC_URL

  # ---- source
  if [ -d "$DIR/.git" ]; then
    say "Folder $DIR adalah clone git: update dengan git pull"
    command -v git >/dev/null 2>&1 || die "Butuh git untuk memperbarui clone di $DIR."
    git -C "$DIR" pull --ff-only || echo "    (git pull gagal; memakai versi yang ada)"
  else
    if [ -e "$DIR" ] && [ -n "$(ls -A "$DIR" 2>/dev/null)" ] && [ ! -f "$DIR/setup.sh" ]; then
      die "Folder $DIR sudah ada dan bukan instalasi MR Pilot. Pilih folder lain: --dir=PATH"
    fi
    local tmp; tmp=$(mktemp -d "${TMPDIR:-/tmp}/mrpilot.XXXXXX")
    # shellcheck disable=SC2064
    trap "rm -rf '$tmp'" EXIT
    say "Mengunduh MR Pilot ($REF)"
    curl -fsSL --retry 3 --connect-timeout 20 "$tarball_url" -o "$tmp/src.tgz" \
      || die "Tidak bisa mengunduh $tarball_url. Cek koneksi/proxy, atau unduh manual lalu: MRP_SOURCE_URL=file:///path/src.tgz"
    mkdir -p "$tmp/src"
    tar -xzf "$tmp/src.tgz" -C "$tmp/src" --strip-components=1 || die "File unduhan rusak."
    [ -f "$tmp/src/setup.sh" ] && [ -f "$tmp/src/docker-compose.yml" ] || die "Isi unduhan bukan MR Pilot."
    mkdir -p "$DIR"
    cp -R "$tmp/src/." "$DIR/"      # data/ dan .env tidak ada di arsip, jadi tidak tertimpa
    chmod +x "$DIR/setup.sh" "$DIR/install.sh" 2>/dev/null || true
  fi
  echo "$REF" > "$DIR/.mrp-ref"

  # ---- image siap pakai (setup.sh mencoba pull, jika gagal build dari source)
  if [ "$USE_IMAGE" = 1 ] && [ -n "$image_tag" ] && [ -z "$(env_get "$DIR/.env" MRP_IMAGE)" ]; then
    local img; img=$(echo "$REPO" | tr '[:upper:]' '[:lower:]')
    env_set "$DIR/.env" MRP_IMAGE "ghcr.io/$img:$image_tag"
  fi

  # ---- jalankan setup.sh: install baru, atau update bila sudah pernah dikonfigurasi
  local cmd=install
  [ -f "$DIR/data/config.yaml" ] && cmd=update
  say "Menjalankan setup ($cmd)"
  cd "$DIR"
  ./setup.sh "$cmd" ${ARGS[@]+"${ARGS[@]}"} || die "setup.sh gagal. Lihat pesan di atas; ulangi dengan menjalankan perintah yang sama."

  # ---- buka dashboard
  local port bind host=127.0.0.1
  port=$(env_get .env MRP_PORT); port=${port:-8787}; bind=$(env_get .env MRP_BIND)
  [ "$bind" = 0.0.0.0 ] || bind=127.0.0.1
  if [ "$OPEN" = 1 ] && [ "$YES" = 0 ]; then
    if [ "$os" = Darwin ]; then open "http://$host:$port" >/dev/null 2>&1 || true
    elif command -v xdg-open >/dev/null 2>&1 && [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then
      xdg-open "http://$host:$port" >/dev/null 2>&1 || true
    fi
  fi
  echo
  say "Selesai. Folder: $DIR"
  echo "    Kelola    : cd $DIR && ./setup.sh logs | status | doctor | config | stop"
  echo "    Update    : jalankan lagi perintah instalasi yang sama"
  echo "    Hapus     : bash $DIR/install.sh --uninstall   (data tetap; tambah --purge untuk hapus semua)"
}

main "$@"
