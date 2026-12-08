# MR Pilot

Asisten review & merge MR GitLab untuk Tech Lead.

```
MR baru (Anda Reviewer / Assignee) ─► review otomatis ─► kartu di Telegram ─► tap ✅ Merge
                                                                    │
                     pesan "sudah di-merge" ke grup IDAS (akun Teams Anda) ◄─ approve + merge di GitLab
```

- **Cek otomatis** tiap 1 menit semua MR terbuka yang menjadikan Anda **Reviewer atau Assignee** (`gitlab.watch`), termasuk saat Anda baru ditambahkan belakangan. Tanpa webhook, cocok untuk PC kantor. Ketik `/cek` di Telegram untuk cek saat itu juga. MR Draft dikirim begitu statusnya *Ready*.
- **Review** pakai API AI (Claude / OpenAI-compatible) *atau* membaca komentar bot "AI Code Review" yang sudah ada. Mode `bot_then_llm` memakai komentar bot kalau sudah ada; kalau belum, langsung review pakai API AI (menunggu bot hanya jika belum ada provider AI, dan Anda tetap langsung diberi kabar).
- **Source branch tidak dihapus** saat merge (juga kalau centang "Delete source branch" di MR aktif). Kartu punya tombol terpisah **🗑️ Merge + hapus branch** kalau Anda memang ingin menghapusnya. Ubah lewat `MERGE_SOURCE_BRANCH` di `data/.env`: `ask` (bawaan, dua tombol), `keep` (tidak pernah hapus), `delete` (selalu hapus).
- `config.yaml` versi lama diperbarui otomatis saat start (salinan lama: `config.yaml.bak`), hanya baris yang belum pernah Anda ubah.
- **Detail MR** di setiap kartu: 👤 pembuat (nama + username, Jira, waktu), 🎯 masalah yang diselesaikan, 🔧 daftar perubahan, 👍 yang sudah bagus. Sumbernya review AI; kalau AI tidak mengisi, diambil dari deskripsi MR (bagian *Reasons for Change* / *Changes*) dan dari *Highlights* bot review. Kalau terlalu panjang, detail dikirim sebagai pesan terpisah tepat sebelum kartu.
- **Kartu Telegram** berisi verdict, breaking change, temuan, dan cek otomatis (pipeline, conflict, target branch). Tombol: **Merge · Tolak · Review ulang · Buka MR**.
- **Merge aman**: hanya jalan jika pipeline hijau, tidak ada conflict, dan tidak ada commit baru sejak direview. Jika verdict bukan *Approve*, diminta konfirmasi kedua.
- **Tolak**: Anda membalas dengan komentar, lalu diposting ke MR atas nama Anda.
- **Pesan Teams** memakai template kalimat Anda sendiri (dipilih acak), dikirim lewat akun Anda. Tidak ada tanda bot/AI.
- **Code Quality**: standar kode tim (Go, React, React Native, umum) ditulis sendiri. Pelanggaran diberi **warning langsung di commit-nya** (file + baris), diringkas di MR, dan muncul di Telegram serta dashboard.
- **Dashboard realtime**: antrian MR, aktivitas langsung, tren pelanggaran standar, editor standar, dan pengaturan AI.
- **AI multi-provider**: Claude Code (langganan), Anthropic, Gemini, OpenRouter, Groq, OpenAI, dan lokal (Ollama/LM Studio). Ada urutan fallback otomatis dan provider per tugas, semuanya diatur dari dashboard.
- **Jalan di Docker**, satu perintah `setup` untuk PC lokal maupun server, plus **CI/CD** GitHub Actions / GitLab CI yang dikonfigurasi otomatis.
- Perintah Telegram: `/status`, `/cek`, `/digest`, `/kuota`, `/keamanan`, `/dora`, `/delivery`, `/sprint` (sprint Plane yang berjalan), `/help`.

---

## 1. Mulai cepat

### Instalasi satu perintah

**macOS, Linux, dan WSL** - satu baris di terminal:

```bash
curl -fsSL https://raw.githubusercontent.com/NovaAndriana/Mr-Pilot/main/install.sh | bash
```

**Windows** - satu baris di PowerShell (Windows PowerShell 5.1 atau PowerShell 7; tidak perlu "Run as administrator", izin admin diminta sendiri saat Docker Desktop dipasang):

```powershell
irm https://raw.githubusercontent.com/NovaAndriana/Mr-Pilot/main/install.ps1 | iex
```

Dengan opsi (pipe ke `iex` tidak bisa membawa parameter, jadi bungkus sebagai scriptblock): `& ([scriptblock]::Create((irm https://raw.githubusercontent.com/NovaAndriana/Mr-Pilot/main/install.ps1))) -Server -Port 8787`. Opsi: `-Dir`, `-Ref v1.2.0`, `-NoImage`, `-NoOpen`, `-Yes`, `-Uninstall [-Purge]`, ditambah opsi `setup.ps1` (`-Server`, `-Local`, `-Port`, `-WithClaudeCode`, `-WithOllama`). Hapus: `& $HOME\mr-pilot\install.ps1 -Uninstall`.
Di Windows, Docker Desktop yang baru dipasang kadang meminta mengaktifkan WSL 2, menyetujui syarat penggunaan, atau restart. Installer berhenti dengan pesan yang jelas; setelah itu cukup jalankan baris yang sama lagi (aman diulang, tidak mengunduh ulang data Anda).

Yang terjadi: Docker dipasang jika belum ada (Linux lewat skrip resmi Docker, macOS lewat Homebrew), MR Pilot diunduh ke `~/mr-pilot`, image siap pakai diambil dari GHCR (jika tidak bisa, otomatis build dari source), wizard konfigurasi berjalan, MR Pilot menyala, dan dashboard terbuka di browser.

- **Update:** jalankan lagi baris yang sama. Source diperbarui, `data/` (token, config, database) tidak disentuh.
- **Opsi:** tambahkan `bash -s -- --server --port=8787` (opsi `setup.sh` seperti `--with-ollama` juga diteruskan), `--dir=PATH` untuk folder lain, `--ref=v1.2.0` untuk versi rilis tertentu, `--no-image` untuk selalu build dari source.
- **Lebih hati-hati:** unduh dulu, baca, baru jalankan: `curl -fsSLO https://raw.githubusercontent.com/NovaAndriana/Mr-Pilot/main/install.sh && less install.sh && bash install.sh`. Untuk produksi, pasang versi bertag: `--ref=vX.Y.Z`.
- **Hapus:** `bash ~/mr-pilot/install.sh --uninstall` menghentikan container (data tetap); tambah `--purge` untuk menghapus folder beserta data.
- **Tanpa terminal** (CI, otomasi): installer otomatis memakai mode non-interaktif; isi token lewat variabel environment atau `./setup.sh config` sesudahnya.
- **Image GHCR privat?** Pull akan ditolak dan installer otomatis build dari source (lebih lama). Agar cepat: di GitHub buka *Packages → mr-pilot → Package settings → Change visibility → Public*. Image saat ini dibuat untuk CPU `amd64`; di Apple Silicon/ARM pull biasanya ditolak (tidak ada image untuk CPU itu), lalu installer build dari source.

Cara lain, dari folder hasil `git clone`:

Satu perintah memasang Docker (jika belum ada), build, menjalankan wizard konfigurasi, lalu menyalakan MR Pilot.

| Di mana | Perintah |
|---|---|
| **PC Windows** | double-click **`setup.bat`** (atau `setup.bat -Server` agar dashboard bisa dibuka dari HP/laptop lain) |
| **Server Linux** (Ubuntu/Debian/dll.) | `./setup.sh --server` |
| macOS / WSL | `./setup.sh` |

Wizard menanyakan dan **langsung menguji**:
1. **GitLab**: URL + Personal Access Token (scope `api`). Self-signed SSL terdeteksi otomatis.
2. **Telegram**: token bot dari @BotFather. Chat id **terdeteksi otomatis** setelah Anda mengirim pesan ke bot.
3. **AI**: isi satu atau lebih provider (lihat bagian 2). Setiap provider dites.
4. **Teams**: URL flow Power Automate (opsional, lihat 1c).
5. **Code quality** aktif/tidak, dan **password dashboard** dibuat otomatis.

Semua tersimpan di folder **`data/`**: `config.yaml`, `.env` (token), database, log, standar, dan pengaturan AI. Folder ini tidak masuk image maupun git.

### Perintah sehari-hari
```
setup.bat logs        ./setup.sh logs        lihat log
setup.bat status      ./setup.sh status      status container
setup.bat doctor      ./setup.sh doctor      cek koneksi GitLab, Telegram, AI, Teams
setup.bat config      ./setup.sh config      jalankan ulang wizard
setup.bat update      ./setup.sh update      git pull + build + restart
setup.bat stop|start  ./setup.sh stop|start
setup.bat demo        ./setup.sh demo        dashboard dengan data contoh (password: demo)
setup.bat password    ./setup.sh password    lihat password dashboard yang aktif (-Reset / --reset = buat baru)
setup.bat ci          ./setup.sh ci          pasang CI/CD + deploy otomatis (bagian 5)
setup.bat reset       ./setup.sh reset       hapus riwayat MR, aktivitas, statistik & log (minta konfirmasi "RESET")
setup.bat trust-cert  ./setup.sh trust-cert  percayai sertifikat SSL GitLab kantor (error CERTIFICATE_VERIFY_FAILED)
```

**`reset`** cocok setelah masa uji coba. Yang dihapus: riwayat MR, aktivitas, pelanggaran standar, statistik AI, file log, dan riwayat log Docker. Yang **tetap**: `data/.env` (token GitLab/Telegram, API key AI), `config.yaml`, `standards/`, pengaturan AI, dan password dashboard. MR yang masih terbuka dan di-assign ke Anda akan dikirim ulang sebagai kartu baru. Penanda "komentar sudah diposting" sengaja disimpan supaya warning di commit lama tidak diposting dobel ke GitLab; tambahkan `-All` / `--all` kalau ingin benar-benar kosong. `-Yes` / `-y` melewati konfirmasi. Komentar yang sudah ada di GitLab dan pesan lama di Telegram tidak ikut terhapus.
Opsi install: `--with-claude-code` (CLI Claude Code ikut dipasang di image), `--with-ollama[=model]` (AI lokal di Docker), `--port 8787`, `--non-interactive` (semua jawaban dari env, untuk otomasi).

### 1a. Token GitLab (cukup SATU token untuk semua repo)
GitLab → avatar → **Preferences → Access Tokens** → **Add new token** → scope **`api`**, beri tanggal kedaluwarsa.

Ini *Personal* Access Token: berlaku untuk **semua project tempat akun Anda menjadi member** (mis. AkuSign FE, AkuSign Mobile, Backend Suite, akusign/fe), jadi **tidak perlu token per repo**. Jangan pakai *Project Access Token* (token per repo): komentar, approve, dan merge akan tercatat atas nama akun bot project, bukan atas nama Anda.

Mau membatasi ke repo tertentu saja? Isi `gitlab.projects` di `data/config.yaml`, mis. `["akusign/akusign-fe-version-2-0", "idas/backend-suite"]` (path persis seperti di URL GitLab). Kosong = semua repo yang meng-assign Anda.

### 1b. Bot Telegram
Di Telegram chat **@BotFather** → `/newbot` → salin tokennya ke wizard.

### 1c. Flow Teams (supaya pesan tampil atas nama Anda)
1. Buka **make.powerautomate.com** (login akun kantor) → **Create → Instant cloud flow** → *Skip*.
2. Trigger: cari **"When a Teams webhook request is received"**. Who can trigger: *Anyone*.
3. Tambah action **"Post message in a chat or channel"** (Microsoft Teams):
   - **Post as:** `User`
   - **Post in:** `Channel` (pilih Team & channel IDAS) atau `Group chat` (pilih grup IDAS)
   - **Message:** klik *Expression* → `triggerBody()?['text_html']`
4. **Save**, buka lagi trigger-nya, salin URL → tempel di wizard.

> Connection Teams di flow memakai akun Anda, jadi pesan muncul sebagai Anda. Tanpa flow, teks dikirim ke Telegram untuk Anda copy-paste (`TEAMS_MODE=telegram_copy`).

### Tanpa Docker (untuk development)
```
pip install -r requirements.txt
python -m mr_pilot setup        # membuat config.yaml + .env di folder ini
python -m mr_pilot              # jalan
python -m mr_pilot --dry-run    # cek MR tanpa kirim/merge apa pun
```

---

## 1d. Fitur harian

**Pipeline gagal dijelaskan.** Saat pipeline MR yang Anda review merah, MR Pilot membaca log job yang gagal dan mengirim ke Telegram: kategori (test, build, lint, infra, ...), penyebab, lokasi (`file:baris` / nama test), saran perbaikan, dan baris error penting dari log. Token di log disensor. Penjelasan juga diposting di MR untuk developer (`pipeline.comment_on_mr`). Kalau Anda tap Merge saat pipeline masih jalan, MR Pilot mengabari begitu pipeline hijau. Provider AI-nya bisa dipilih sendiri di dashboard > AI > *Jelaskan pipeline gagal*; tanpa AI tetap dikirim baris error dari log.

**Ringkasan pagi.** Setiap hari kerja pukul 08:30 (`digest.time`, `DIGEST_TIME`): MR yang menunggu Anda (paling lama di atas, lengkap verdict & umur), pipeline merah, MR yang menunggu bot, dan hasil 24 jam terakhir. Ketik `/digest` kapan saja.

**Pengingat.** MR yang menunggu keputusan lebih dari 24 jam diingatkan sekali sehari di jam kerja (08:00–20:00), lengkap dengan tombol Merge/Tolak (`reminders.*`).

**Saran yang bisa langsung di-Apply.** Tombol **💬 Kirim saran ke MR** di kartu memposting temuan AI sebagai komentar di baris kodenya. Kalau AI memberi kode pengganti, komentar berisi blok *suggestion* GitLab: developer tinggal klik **Apply suggestion**. Temuan yang tidak terbukti tidak dikirim, dan saran yang sama tidak diposting dua kali. `review.llm.post_findings: auto` = temuan blocker/major langsung diposting tanpa tombol.


**Urutan merge antar-MR.** Setiap MR yang menunggu Anda dibandingkan dengan MR lain yang terbuka ke branch tujuan yang sama, termasuk MR yang bukan untuk Anda. MR Pilot mendeteksi:
- **Branch bertumpuk:** branch MR B dibuat di atas branch MR A.
- **Fungsi atau tipe baru:** MR B memakai fungsi/tipe yang baru dibuat di MR A.
- **Fungsi yang dihapus atau diubah:** MR A menghapus, mengganti nama, atau mengubah signature fungsi yang dipakai kode baru di MR B.
- **Migrasi:** nomor migrasi sama, atau nomornya harus berurutan.
- **Versi dependency:** versi berbeda di `go.mod`/`package.json`, atau file lock berubah di keduanya.
- **Baris yang sama:** perubahan di baris yang sama, yang akan conflict.
- **Ketergantungan tertulis:** "depends on !12" atau "setelah !12" di deskripsi MR.

Hasilnya:
- **Kartu Telegram:** ada bagian *Urutan merge*, misalnya "Merge !12 dulu, baru !13".
- **Tombol Merge:** meminta konfirmasi kalau urutannya salah (`merge.confirm_if_order`).
- **Setelah ada MR yang di-merge:** Anda mendapat daftar MR yang kemungkinan error atau conflict, dan author-nya mendapat satu komentar untuk rebase (`merge_order.comment_on_affected`).
- **Merge yang gagal:** pesan gagalnya menyebut MR mana yang masuk duluan dan apa yang berubah.
- **Tindak lanjut:** begitu author menyesuaikan kodenya, komentar itu ditutup otomatis.

Analisisnya hanya membaca data GitLab dan disimpan per commit, jadi tiap MR cukup dibaca sekali.
## 2. AI: provider, fallback, dan per tugas

### Cara AI mereview (lebih teliti, lebih sedikit temuan palsu)
1. **Konteks lengkap**: diff dengan nomor baris asli, isi lengkap file yang berubah (diambil dari commit MR), pesan commit, deskripsi MR, dan dokumen standar tim (`standards/*.md`). File kode direview lebih dulu daripada test/dokumen.
2. **Checklist per stack**: kontrak API, security (authz/IDOR, injection, secret di log), Go (error diabaikan, nil, goroutine, transaksi), React/RN (hooks, promise, XSS), DB (migrasi, N+1, index), test.
3. **Wajib bukti**: setiap temuan harus mengutip baris kodenya. Kutipan yang tidak ada di MR dianggap halusinasi: severity diturunkan dan ditandai *belum terbukti*. Nomor baris yang salah dikoreksi otomatis.
4. **Second opinion**: temuan blocker/major dicek ulang oleh AI kedua yang skeptis; yang tidak terbukti dibuang (`review.llm.verify`, 1 panggilan AI tambahan hanya jika ada temuan berat).
5. Kartu Telegram menampilkan risiko, `file:baris`, saran perbaikan (💡), penilaian test, dan pertanyaan untuk author. Logika yang berubah tanpa file test ikut ditandai.

Model besar memberi hasil terbaik (Claude Sonnet, Gemini Pro/Flash). Model kecil/gratis tetap terbantu oleh pengecekan bukti di atas.

Atur di **dashboard → AI**, atau lewat `.env` (wizard mengisinya).

| Provider | Kredensial di `data/.env` | Catatan |
|---|---|---|
| **Claude Code** | `CLAUDE_CODE_OAUTH_TOKEN` | Memakai **langganan** Pro/Max/Team lewat CLI `claude -p`. Di Docker: install dengan `--with-claude-code`, lalu jalankan `claude setup-token` sekali di PC yang sudah login dan tempel token-nya. Di PC tanpa Docker yang sudah login Claude Code, token tidak perlu. |
| **Anthropic API** | `ANTHROPIC_API_KEY` | Default `claude-sonnet-5-5` |
| **Google Gemini** | `GEMINI_API_KEY` | Default `gemini-3.8-flash` |
| **OpenRouter** | `OPENROUTER_API_KEY` | Default `anthropic/claude-sonnet-5.5`; ratusan model lain |
| **Groq** | `GROQ_API_KEY` | Default `openai/gpt-oss-120b`, sangat cepat dan murah untuk cek standar |
| **OpenAI / kompatibel** | `OPENAI_API_KEY` | `base_url` bisa diarahkan ke gateway internal |
| **Lokal** | tanpa key | Ollama (`http://localhost:11434/v1`), LM Studio (`:1234/v1`), vLLM. Dari Docker otomatis lewat `host.docker.internal`; atau `--with-ollama` untuk Ollama di dalam Docker. |

- **Urutan fallback**: provider dicoba dari atas. Jika error, timeout, atau kena rate limit, otomatis pindah ke berikutnya. Atur dengan tombol ▲▼ di dashboard.
- **Provider per tugas**: misalnya *Review MR* memakai Claude Code, *Cek standar kode* memakai Groq.
- **Tes** mengecek koneksi dengan satu panggilan kecil. **Ambil daftar model** membaca model yang tersedia langsung dari provider.
- Bisa **menambah provider** sendiri, misalnya akun OpenRouter kedua atau server Ollama lain.
- API key yang diisi lewat dashboard disimpan di `data/ai_overrides.json` (izin file 600) dan tidak pernah dikirim balik ke browser (hanya 4 karakter terakhir).
- Statistik 7 hari (jumlah request, persentase sukses, token, rata-rata waktu) dan error terakhir tampil di tab yang sama.

> Kode (diff) dikirim ke provider yang dipakai. Pastikan sesuai kebijakan perusahaan. Kalau tidak boleh keluar jaringan, pakai provider **Lokal**.

### Pemakaian & batas AI gratis
Setiap panggilan AI dicatat (jumlah request dan token), lalu dihitung per 24 jam terakhir per provider.

- **Dashboard → AI**: di bawah tiap provider tampil `request · token (24 jam)` dan bar sisa kuota. Isi batasnya di **Atur → Batas pemakaian** (request/hari, token/hari, request/menit). Kosong = batas bawaan paket gratis, `0` = tanpa batas.
- **Telegram `/kuota`**: ringkasan pemakaian semua provider, plus sisa kuota yang dilaporkan provider sendiri (header rate-limit).
- **Batas bawaan paket gratis**: Groq 1.000 request + 200rb token/hari, 30 request/menit; model OpenRouter `:free` 50 request/hari, 20 request/menit. Gemini, Claude Code, dan lainnya: isi sendiri sesuai paket Anda.
- **Mode hemat (≥ 80%)**: pengecekan tambahan dilewati dulu (second opinion, analisis pipeline, cek standar oleh AI). Review utama tetap jalan. Anda dapat notifikasi Telegram sekali.
- **Habis (100%) atau provider membalas 429/kuota habis**: provider itu dilewati sampai pulih (mengikuti `retry-after` dari provider) dan provider berikutnya yang dipakai. Notifikasi dikirim sekali per hari. Kalau semua habis, review tetap jalan dengan cek otomatis (aturan regex) saja.

Tips agar tidak kena limit: pasang 2-3 provider gratis berurutan (mis. Gemini → Groq → OpenRouter `:free`), dan arahkan *Cek standar kode* ke Groq yang kuotanya besar.

### Komentar di GitLab: sedikit, penting, dan ditindaklanjuti
MR Pilot hanya berkomentar di GitLab untuk dua hal:
- **Error:** sesuatu yang pasti bermasalah sekarang. Contohnya aturan level `error` (SQL injection, secret di kode, dan sejenisnya), atau bug, celah keamanan, dan kontrak API yang rusak yang ditemukan AI.
- **Risiko ke depan:** belum error hari ini, tapi diprediksi jadi masalah. Contohnya error yang tidak ditangani, request tanpa autentikasi, atau query yang akan lambat saat data besar. AI menuliskan kapan dan bagaimana masalahnya akan muncul.

Penamaan, gaya, panjang file, `console.log`, `any`, key index, dan sejenisnya **tidak** dikomentari di GitLab. Semua itu tetap terlihat di kartu Telegram dan dashboard. Saran review level minor juga tidak dikirim. Maksimal ada 3 thread terbuka per MR (`max_open_threads`), dan tidak ada komentar ringkasan (`mr_summary_note: false`).

**Migrasi database (golang-migrate dan sql-migrate).** Yang dikomentari di GitLab hanya yang membuat job migration gagal atau perubahannya tidak masuk ke database:
- migration baru yang **tidak aman dijalankan ulang**: `ADD COLUMN` / `CREATE TABLE` / `CREATE INDEX` tanpa `IF NOT EXISTS`, `DROP` tanpa `IF EXISTS`, `INSERT` tanpa `ON CONFLICT`, `CREATE TYPE` di luar blok `DO`. Kalau perubahannya sudah ada di staging (misalnya ditambah manual), migration gagal dan status DB jadi *dirty*. Satu komentar per file, berisi daftar barisnya;
- golang-migrate: versi **lebih kecil** dari migration terakhir di branch tujuan (dilewati diam-diam), file `.up` tanpa pasangan `.down`, dan nomor versi ganda (termasuk yang sudah ada di branch tujuan);
- sql-migrate: file tanpa `-- +migrate Up`, blok `$$` tanpa `StatementBegin`/`StatementEnd`, dan `CREATE INDEX CONCURRENTLY` di dalam transaksi.

Komentarnya ditutup otomatis setelah file diperbaiki. Yang lain cukup jadi catatan di kartu Telegram Anda:
- migrasi yang dinomori ulang (cek apakah versi lamanya sudah pernah jalan);
- migrasi lama yang isinya diubah (tidak akan jalan lagi di environment yang sudah menjalankannya);
- `DROP` kolom/tabel (merusak pod versi lama saat rolling deploy).

**Merge ditahan sebentar** (minta konfirmasi) kalau masih ada komentar error/risiko dari MR Pilot yang belum diperbaiki atau di-resolve (`merge.confirm_if_open_threads`). Verdict bot review format baru (`FINAL VERDICT: REJECT`) juga dibaca sebagai *Request changes*.

**Tindak lanjut otomatis setiap ada commit baru dari tim:**
- **Sudah diperbaiki:** MR Pilot membalas singkat, misalnya "Sudah diperbaiki di `abc12345`, thanks!", lalu menutup (*resolve*) thread-nya. Kartu Telegram menampilkan "✅ N catatan sudah diperbaiki".
- **Developer membalas "sudah" tapi kodenya masih sama:** MR Pilot membalas sekali per commit bahwa bagian itu masih sama.
- **Thread ditutup manual oleh orang:** dibiarkan, dan tidak dikomentari ulang.
- **Temuan yang sama:** tidak diposting ulang selama thread-nya masih terbuka.
- **Temuan dari AI:** hanya dianggap beres kalau baris kode yang dikomentari memang berubah. Jadi jawaban AI yang berubah-ubah tidak membuat thread tertutup sendiri.
- **Thread lama:** thread terbuka di baris kode dari akun Anda, termasuk komentar dari versi MR Pilot sebelumnya, ikut dipantau dan ditutup saat barisnya diperbaiki (`follow_up_existing`).

Gaya tulisannya seperti reviewer manusia: tanpa label bot, id aturan, tabel, emoji, atau footer "otomatis". Kalau tetap mau ada footer, isi `code_quality.report.comment_footer`.

---

## 3. Code Quality (standar kode)

Aktifkan di `config.yaml`:
```yaml
code_quality:
  enabled: true
```

### Menulis standar
Semua ada di folder **`standards/`**. Bisa diedit langsung, atau lewat **dashboard → Standar** (ada validasi dan backup `.bak` otomatis).

| File | Isi | Dipakai oleh |
|---|---|---|
| `general.md` | Standar umum: naming, error handling, logging, secret, git convention | AI |
| `go.md`, `react.md`, `react-native.md` | Standar per stack | AI, sesuai stack file yang diubah |
| `pr-checklist.md` | Checklist PR yang wajib ada di deskripsi MR | Cek otomatis |
| `merge_request_template.md` | Template deskripsi MR tim. Salin ke `.gitlab/merge_request_templates/Default.md` di tiap repo, lalu jadikan default di *Settings → Merge requests* | Cek checklist & urutan merge (`Harus di-merge setelah: !123`) |
| `rules.yaml` | Aturan regex yang dicek di **setiap baris yang ditambahkan** | Cek otomatis per commit |
| `ci/gitlab-ci-quality.yml` | Contoh job CI untuk gofmt, go vet, golangci-lint, ESLint, dan tsc | Salin ke repo |
| `ci/gitlab-ci-security.yml` | GitLab SAST + Secret Detection (lihat bagian 3a) | Salin ke repo |

Isi file ini mengikuti dokumen *Standar Kode & Template MR AkuSign*: aturan **Wajib** memblokir merge, **Disarankan** dibahas saat review.

Saat `setup.bat update`, file di `data/standards/` yang **belum pernah diubah** otomatis diganti versi terbaru (salinan lama disimpan sebagai `.bak`), file baru ditambahkan, dan file yang sudah diedit tim **tidak disentuh**.

Konvensi tambahan di `code_quality.conventions` (dicatat sebagai info di Telegram/dashboard, tidak dikomentari di GitLab):
- `branch_name_pattern`: nama branch `type/TIKET-deskripsi` atau `TIKET/deskripsi`.
- `max_mr_lines`: MR yang mengubah lebih banyak baris dari ini (di luar lock file, mock, dan file generate). Default 2500, sama dengan template MR tim saat ini.

Stack ditentukan dari path file (`code_quality.stacks`). Sesuaikan `paths` dengan struktur repo Anda, misalnya `web/**` untuk FE.

Contoh menambah aturan di `rules.yaml`:
```yaml
  - id: go-no-time-sleep
    stacks: [go]
    severity: warning          # error | warning | info
    pattern: '\btime\.Sleep\('
    message: time.Sleep di sini bisa menahan request lebih lama dari yang perlu.
    why: Kalau dipanggil di handler, setiap request ikut tertahan dan tidak bisa dibatalkan saat client sudah pergi.
    fix: Pakai ticker atau `select` dengan `ctx.Done()` supaya bisa dihentikan.
    exclude_paths: ["*_test.go"]
```
Uji aturan sebelum dipakai lewat dashboard (**Uji aturan otomatis**) atau dari command line:
```
python -m mr_pilot --check-standards internal/workflow/usecase.go
```

### Apa yang terjadi saat ada MR baru/commit baru
1. **Setiap commit baru** dicek dengan `rules.yaml` dan konvensi pesan commit. Hasilnya dicatat untuk dashboard dan statistik.
2. **Kondisi MR keseluruhan** dicek: aturan, judul MR, dan PR checklist. Jika `ai_check: true`, AI juga membandingkan diff dengan dokumen `.md`, tapi hanya melaporkan error dan risiko ke depan dengan keyakinan tinggi.
3. **Komentar di GitLab** hanya untuk error dan risiko, sebagai thread di baris kodenya, dan ditutup otomatis saat tim memperbaikinya (lihat *Komentar di GitLab* di atas). Status commit `code-standard` tetap diisi.
4. Kartu Telegram menampilkan jumlah error/warning beserta catatan yang sudah diperbaiki. Jika ada **error**, tombol Merge meminta konfirmasi kedua.

> Komentar diposting dari akun GitLab Anda. Coba dulu dengan `python -m mr_pilot --dry-run` (atau `docker compose run --rm mr-pilot --dry-run`), yang hanya mencetak tanpa posting. Mau warning ikut dikomentari? Ubah `report.min_severity_to_post` ke `warning`. Mau tanpa komentar sama sekali? Matikan `report.commit_comments`.

`status_fail_on: error` membuat status commit merah jika ada error. Kalau project memakai "Pipelines must succeed", ini **ikut menahan merge**. Default-nya `none` (hanya informasi).

## 3a. Keamanan: GitLab SAST + Secret Detection

Scanner bawaan GitLab berjalan di pipeline repo tim. MR Pilot membaca hasilnya lalu menampilkannya di **dashboard Keamanan** (`/security`) dan Telegram. Ini bisa dipakai di semua tier GitLab: laporan JSON tersedia di Free/Premium, sedangkan security dashboard bawaan GitLab hanya ada di Ultimate.

**1. Pasang konfigurasi CI di tiap repo.** Isinya ada di `standards/ci/gitlab-ci-security.yml` (juga bisa disalin dari dashboard Keamanan → *Cara memasang*). Tempel ke `.gitlab-ci.yml` repo lewat MR biasa:
```yaml
include:
  - template: Jobs/SAST.gitlab-ci.yml               # Semgrep: Go, JavaScript/TypeScript, React
  - template: Jobs/Secret-Detection.gitlab-ci.yml   # token, password, private key yang ter-commit
variables:
  AST_ENABLE_MR_PIPELINES: "true"                   # GitLab 18.0+: ikut jalan di pipeline MR
sast:
  artifacts: { paths: [gl-sast-report.json] }       # agar laporan bisa diunduh lewat API
secret_detection:
  artifacts: { paths: [gl-secret-detection-report.json] }
```
- Job memakai stage `test`, jadi pastikan `test` ada di `stages` repo.
- Runner butuh executor Docker/Kubernetes dan akses ke `registry.gitlab.com`. Kalau tidak ada akses, isi `SECURE_ANALYZERS_PREFIX` dengan mirror internal.
- Job-nya hanya membaca kode dan `allow_failure`, jadi tidak menahan pipeline. MR Pilot sendiri tidak mengubah repo apa pun.
- Setelah dipasang, jalankan sekali pipeline manual dengan `SECRET_DETECTION_HISTORIC_SCAN=true` untuk memeriksa riwayat commit lama.

**2. Yang dilakukan MR Pilot** (`security.*` di config):
- **Pemindaian rutin:** tiap 30 menit, MR Pilot membaca laporan dari pipeline terbaru di branch utama tiap project. Daftar project diambil dari MR yang masuk ke Anda, atau dari `security.projects`.
- **Status temuan:** MR Pilot mencatat temuan yang masih terbuka dan yang sudah beres, lengkap dengan kapan ditemukan dan berapa lama sampai diperbaiki.
- **Notifikasi:**
  - Temuan baru level **high** ke atas, dan **setiap secret**, dikirim ke Telegram.
  - Pemindaian pertama hanya dijadikan patokan, jadi tidak memicu notifikasi.
- **Pengecekan MR:** untuk MR yang menunggu keputusan Anda, MR Pilot membandingkan hasil pipeline MR dengan branch utama. Kalau MR itu membawa secret atau temuan high/critical baru, Anda dapat notifikasi. Tombol Merge juga meminta konfirmasi dulu (`merge.confirm_if_security`).
- **Nilai secret tidak pernah disimpan atau ditampilkan.** Yang tersimpan hanya jenis, lokasi, dan aturannya.
- **Perintah Telegram:** `/keamanan` menampilkan ringkasan temuan terbuka per project.

## 3b. DORA: performa delivery tim

**Dashboard DORA** (`/dora`) menghitung empat metrik DORA dari data GitLab, tanpa perlu Ultimate:

| Metrik | Cara MR Pilot menghitung |
|---|---|
| Deployment frequency | Jumlah deployment sukses ke environment produksi (environment dengan tier production, atau bernama `production`/`prod`). Kalau tim belum memakai environment, dipakai pipeline sukses di branch produksi. |
| Lead time for changes | Median waktu dari commit sampai berjalan di produksi. Daftar commit tiap deployment diambil dengan membandingkan deployment itu dengan deployment sebelumnya. |
| Change failure rate | Porsi deployment yang bermasalah, yaitu yang diikuti hotfix, revert, atau rollback, atau dalam 7 hari setelahnya muncul incident (issue tipe *Incident* atau berlabel `incident`). |
| Waktu pemulihan | Median waktu dari incident dibuka sampai ditutup, atau dari deployment bermasalah sampai deployment perbaikannya. |

- **Level Elite/High/Medium/Low:** mengacu ke klaster *State of DevOps 2024*. Di dashboard ada tren mingguan, tabel per project, daftar deployment (yang bermasalah ditandai beserta alasannya), dan daftar incident.
- **Salin ringkasan:** tombol ini menyalin teks siap tempel ke Teams.
- **Telegram:** `/dora` menampilkan ringkasan 30 hari, dan setiap Senin (jam `digest.time`) laporan mingguan dikirim otomatis (`dora.weekly_report`).
- **Pengaturan:** semuanya ada di `dora.*`, misalnya `source` (auto | deployments | pipelines | merges), `environment`, `production_branch`, `incident_labels`, dan `fix_pattern`.

> Supaya angkanya akurat, deployment produksi sebaiknya memakai `environment: { name: production }` di job deploy GitLab CI. Kalau deploy dilakukan di luar GitLab (mis. ArgoCD), atur `dora.source: pipelines` dan `dora.production_branch`.

---

## 4. Dashboard

Jalan otomatis bersama MR Pilot di **http://127.0.0.1:8787** (atau IP server jika memakai `--server`). Password ada di `data/.env` (`DASHBOARD_PASSWORD`). Dashboard Keamanan ada di `/security` dan dashboard DORA di `/dora`, masing-masing di halaman terpisah dengan login yang sama.

- **Antrian**: MR yang menunggu keputusan, dengan bar umur (penuh = 24 jam), verdict, error/warning standar, dan pipeline. Klik baris untuk detail lengkap: masalah yang diselesaikan, perubahan, poin bagus, temuan, dan riwayat.
- **Aktivitas langsung**: MR baru, review selesai, warning diposting, merge, dan tolak. Muncul seketika tanpa refresh (Server-Sent Events).
- **Code quality**: tren pelanggaran per hari, aturan paling sering dilanggar, pelanggaran terbuka di MR aktif, per developer (untuk bahan coaching 1:1), dan file paling sering kena.
- **Standar**: edit dokumen dan `rules.yaml`, simpan (divalidasi dulu), lalu uji aturan dengan potongan kode.

Ingin lihat tampilannya dulu tanpa GitLab? Jalankan **`setup.bat demo`** / `./setup.sh demo` (data contoh, nama fiktif, password `demo`).

Membuka dari HP atau laptop lain di jaringan kantor: install dengan `setup.bat -Server` / `./setup.sh --server`. Dashboard selalu memakai password.

---

## 5. CI/CD (GitHub Actions / GitLab CI)

Sudah tersedia **`.github/workflows/mr-pilot.yml`** dan **`.gitlab-ci.yml`**. Setiap push ke `main`/`master`:

```
test (lint, unit, validasi rules.yaml, end-to-end) → build image → end-to-end pada image Docker → push (GHCR) → deploy via SSH
```
Image hanya di-push kalau sudah lulus test end-to-end. Pull request / MR hanya menjalankan test.

### Konfigurasi otomatis: `setup.bat ci` / `./setup.sh ci`
Jalankan dari PC Anda, di folder repo yang sudah di-push ke GitHub atau GitLab:
1. **Mendeteksi** GitHub atau GitLab dari `git remote origin`.
2. Menanyakan **server tujuan** (host, user, port, folder; default `/opt/mr-pilot`).
3. Membuat **SSH deploy key** khusus, lalu memasangnya di server. Password SSH server ditanya **sekali**.
4. **Menyiapkan server**: memasang Docker jika belum ada, membuat folder, mengunggah `docker-compose.yml` + skrip deploy, dan menyalin `data/config.yaml`, `.env`, standar, serta pengaturan AI dari PC Anda.
5. **Mengisi secrets/variables CI** lewat API: `DEPLOY_HOST`, `DEPLOY_USER`, `DEPLOY_PORT`, `DEPLOY_PATH`, `DEPLOY_SSH_KEY`, `DEPLOY_KNOWN_HOSTS`.
   - GitHub: butuh token (fine-grained PAT untuk repo ini, izin **Secrets: read & write**). Secret dienkripsi sesuai API GitHub.
   - GitLab: memakai `GITLAB_TOKEN` jika repo di GitLab yang sama, butuh role **Maintainer**.
6. Lalu `git push`, dan pipeline berjalan.

Deploy di server menjalankan `deploy/remote-deploy.sh`: login registry (token dikirim lewat stdin, tidak terlihat di daftar proses server), `docker compose pull`, `up -d`, lalu menunggu status **healthy** dari Docker. Kalau image baru tidak sehat dalam 3 menit, skrip otomatis **kembali ke image sebelumnya**, menampilkan 80 baris log terakhir, dan job ditandai gagal.

> GitLab Runner butuh executor Docker dengan *privileged* untuk `docker:dind`. Jika runner kantor tidak mengizinkan, ganti job `build` ke Kaniko.

---

## 6. Keamanan

- Hanya `chat_id` / `allowed_user_ids` yang bisa menekan tombol. Pakai **chat pribadi** dengan bot, jangan grup.
- Token ada di `data/.env`. Jangan di-commit, jangan dibagikan. Token GitLab sama dengan akses penuh akun Anda.
- Container berjalan sebagai user biasa (bukan root). Dashboard di Docker selalu memakai password.
- Deploy key CI hanya dipakai untuk server MR Pilot. Cabut dengan menghapus barisnya di `~/.ssh/authorized_keys` server.
- Mode `llm` mengirim diff kode ke provider AI. Pastikan sesuai kebijakan perusahaan (atau pakai LLM internal).
- Dashboard hanya bisa diakses dari PC itu sendiri, kecuali Anda membukanya ke jaringan dengan password.
- Semua aksi tercatat di `logs/mr-pilot.log`. Status MR tersimpan di `mr_pilot.db` (hapus file ini untuk reset).
- Token (Telegram, GitLab, API key AI, URL flow Teams) **disensor otomatis** dari log, dashboard, dan pesan error.
- Tombol **Keluar** (ikon pintu, kanan atas dashboard) mencabut sesi di server, bukan sekadar menghapus cookie.
- Login dashboard dikunci 15 menit setelah 10 kali salah dari alamat yang sama. Header CSP/anti-iframe aktif.

## 6a. Ketahanan (production)

- **Tidak ada kartu MR yang hilang**: kalau Telegram sedang gangguan, MR ditandai `notify_failed` dan dikirim ulang otomatis.
- **Merge aman**: tap dua kali, commit baru sesaat sebelum merge (SHA dicek), conflict, Draft, pipeline belum selesai, dan koneksi putus saat merge (status asli dicek ulang ke GitLab) semuanya ditangani.
- **Berhenti dengan aman**: `docker stop` / Ctrl+C menunggu merge yang sedang berjalan selesai (`stop_grace_period: 75s`). Kalau proses mati paksa di tengah merge, saat menyala lagi status MR dicocokkan ke GitLab.
- **Gangguan jaringan**: GitLab GET di-retry otomatis (bukan merge/komentar, agar tidak dobel); Telegram 429/5xx di-retry, gangguan panjang memakai backoff 5–60 detik dan hanya dicatat sekali.
- **Dua instance memakai bot yang sama** (mis. PC dan server): diberi peringatan jelas sekali, tidak spam.
- **AI**: jawaban AI yang rusak/bukan JSON dianggap gagal dan otomatis pindah ke provider berikutnya.
- **Health**: `python -m mr_pilot health` (dipakai Docker HEALTHCHECK) mengecek loop utama masih hidup; `GET /healthz` mengembalikan 503 sampai bot benar-benar berjalan.
- Data lama dibersihkan otomatis setiap hari (aktivitas & log AI 90 hari, pelanggaran standar 365 hari).
- Debug proses yang macet: `docker compose kill -s USR1 mr-pilot` menulis stack semua thread ke log.

## 7. Troubleshooting

| Gejala | Solusi |
|---|---|
| `CERTIFICATE_VERIFY_FAILED` / "Sertifikat SSL ... tidak dipercaya" | GitLab kantor memakai CA internal, SSL inspection, atau intermediate tidak lengkap. Jalankan **`setup.bat trust-cert`** (Windows mengambil rantai sertifikat yang ia percaya dan menyimpannya ke `data\certs`, lalu MR Pilot di-restart). Di Linux: `./setup.sh trust-cert`. Bisa juga taruh file CA dari tim IT (`.crt`/`.cer`/`.pem`) di `data/certs/`. Darurat saja: `GITLAB_VERIFY_SSL=false` di `data/.env` |
| Telegram timeout | Jaringan kantor memblokir Telegram, isi `telegram.proxy` |
| Selalu "menunggu komentar bot" | Cek `review.bot.usernames` / `marker` sesuai akun bot di MR |
| Teams `gagal: HTTP 4xx` | URL flow salah/kedaluwarsa, atau flow nonaktif. Cek *Run history* di Power Automate |
| Merge gagal 405/406 | MR belum mergeable (approval wajib, conflict, discussion belum resolved) |
| Warning tidak muncul di baris commit | Baris tersebut bukan bagian diff commit itu. Ringkasan tetap ada di MR |
| Login dashboard selalu "password salah" | Password diambil dari `DASHBOARD_PASSWORD` di **`data/.env`** (bukan `.env` di folder utama) dan dibaca **saat MR Pilot dinyalakan**. Setelah mengubah, jalankan `setup.bat restart`. Cek password aktif dengan `setup.bat password`. Hapus juga password lama yang tersimpan otomatis di browser. |
| `setup.bat`: "Docker belum berjalan" | Buka Docker Desktop, tunggu status *running*, ulangi |
| Linux: `permission denied ... docker.sock` | Logout/login (grup docker baru aktif), atau jalankan lagi; skrip memakai sudo otomatis |
| Claude Code: "CLI belum terpasang di image Docker" / "CLI `claude` tidak ditemukan" | Image dibuat tanpa CLI Claude Code. Jalankan `setup.bat update` (otomatis dipasang kalau provider Claude Code aktif/tokennya tersimpan) atau `setup.bat update -WithClaudeCode` |
| Claude Code: "belum login" | Jalankan `claude setup-token` di PC yang sudah login, tempel token di dashboard > AI |
| AI lokal tidak terhubung dari Docker | Pastikan Ollama listen di `0.0.0.0` (`OLLAMA_HOST=0.0.0.0`) atau pakai `--with-ollama` |
| Deploy CI gagal "config.yaml belum ada" | Jalankan `setup.bat ci` lagi dan pilih salin config ke server |
| Dashboard tidak bisa dibuka dari HP | `dashboard.host: 0.0.0.0`, isi password, dan izinkan port 8787 di Windows Firewall |

| Log: "Bot Telegram yang sama sedang dipakai MR Pilot lain (409)" | MR Pilot jalan di dua tempat dengan bot yang sama (PC dan server). Matikan salah satu |
| Bot diam, `/status` tidak dibalas | Cek dashboard: tulisan **Telegram terhubung** (hijau) atau **Telegram putus sejak ...** (merah). Merah = MR Pilot tidak berjalan (komputer sleep, Docker/WSL berhenti) atau ada instance kedua (409). Pesan yang tertunda dibalas sekaligus begitu MR Pilot hidup lagi (Telegram menyimpan sampai 24 jam) |
| Tombol Merge terasa lambat saat ada review | Telegram punya thread sendiri: `/status` dibalas langsung dan tombol langsung dikonfirmasi. Aksi berat (merge, review ulang, `/cek`) mengantre dan jalan di antara review MR; bot memberi tahu "sedang mereview !N, dijalankan setelah selesai" |
| Log: "Dashboard tidak bisa memakai port 8787" | Port dipakai aplikasi lain. Ganti `MRP_PORT` (Docker) / `DASHBOARD_PORT` |

### Menguji

```bash
pip install -r requirements.txt pytest
python -m pytest -q --ignore=tests/e2e     # unit test (detik)
python -m pytest -q tests/e2e              # end-to-end ±3 menit: proses MR Pilot asli melawan
                                           # GitLab/Telegram/AI/Teams palsu (26 skenario)
E2E_MODE=docker E2E_IMAGE=mr-pilot:local python -m pytest -q tests/e2e   # sama, terhadap image Docker
```

Skenario end-to-end mencakup: kartu MR + fallback AI, tidak ada duplikat, merge menunggu pipeline, tap ganda, konfirmasi verdict/standar, tolak dengan/ tanpa komentar, commit baru mengganti kartu, SHA basi, conflict/Draft/HTTP 405, koneksi putus saat merge, user tak berizin, Telegram mati/429/HTML ditolak, kartu sangat panjang, GitLab 502, MR ditutup di luar, Teams gagal, lockout login, API dashboard + SSE + CSP, sensor rahasia di log, SIGTERM saat merge, restart & `kill -9` saat merge, konflik bot 409, config tidak valid, simpan standar/AI dari dashboard, dan tombol palsu.


## Laporan delivery tim

Dashboard → **Delivery tim** menunjukkan apa saja yang dikerjakan setiap orang, untuk dilaporkan ke atasan:
**tim (BE/FE/Mobile/QA) → orang → fitur → MR-nya**, plus daftar "Fitur yang dikerjakan" beserta siapa saja yang terlibat.

- **Sumber** (`delivery.source`): `assignee` (default) = semua MR yang di-assign ke anggota tim, dibaca langsung dari GitLab, **siapa pun reviewernya** (tidak harus lewat Anda). Yang dicari adalah username anggota di daftar tim, jadi daftar itu harus terisi. Hasilnya disimpan sebentar (2 menit); kalau GitLab tidak terjangkau, laporan memakai data yang tersimpan di MR Pilot dan memberi catatan. `mrpilot` = cara lama, hanya MR yang pernah masuk ke Anda. MR merged di periode itu dihitung *selesai*; MR yang masih terbuka ditampilkan sebagai *berjalan* (`delivery.include_open`).
- **Jenis pekerjaan** dari judul/branch: `feat` = Fitur, `fix`/`hotfix` = Bug fixing, `refactor`/`perf` = Perbaikan teknis, lainnya = Lainnya. Kalau judulnya tidak ikut format, AI yang menentukan.
- **Pengelompokan per fitur** (`delivery.group_by`, bisa diganti di halaman): `ai` (AI mengelompokkan MR yang berkaitan, termasuk bug fixing dari fitur yang sama), `label` (label GitLab, opsional hanya label berawalan `label_prefix`, mis. `feature::`), `milestone`, atau `ticket` (nomor tiket). Hasil AI disimpan per MR, jadi tidak dihitung ulang kecuali Anda menekan *Kelompokkan ulang*.
- **Edit:** tombol *Edit pengelompokan* untuk memindahkan MR ke grup lain atau mengganti jenisnya, dan *Ganti nama* untuk nama grup. Edit manual selalu menang dan tetap berlaku di periode berikutnya.
- **Dihitung ke siapa** (`delivery.credit_by`, bisa diganti di halaman): `assignee` (default) = MR dikreditkan ke **Assignee**-nya, sesuai username GitLab tiap anggota. Kalau Assignee-nya lebih dari satu, semuanya mendapat kredit (di total MR tetap dihitung sekali). Kalau MR tidak punya Assignee, atau Assignee-nya hanya Anda, MR dihitung ke pembuatnya dan halaman memberi catatan MR mana saja. `author` = selalu ke pembuat MR. MR lama yang belum punya data Assignee diisi sekali dari GitLab.
- **Anggota tim:** isi di bagian bawah halaman (username GitLab → nama di laporan → tim) atau di `delivery.team`. Username yang belum terdaftar muncul di *Belum terdaftar* dengan tombol tambah.
- **Bentuk laporan:** *Unduh Word* (.docx siap kirim), *Cetak / PDF*, *Salin teks* (untuk Teams), dan ringkasan Telegram mingguan (`weekly_day`, `weekly_time`, default Jumat 16:00). Perintah Telegram: `/delivery` (minggu ini), `/delivery lalu`, `/delivery bulan`, `/delivery bulanlalu`.

## Daily task (review jam 9)

Dashboard → **Daily task** untuk review pekerjaan tim setiap pagi, dengan format yang sama seperti pesan Daily Check di Teams.

- **Tempel teks Teams** (boleh beberapa tim sekaligus): tim, tanggal, group, versi, PIC, tiket, subtask, item tanpa tiket, dan scope analisis terbaca otomatis. Sebelum disimpan, ditunjukkan apa saja yang dirapikan: nama status (`In Progres` → `In Progress`), salah ketik umum (`bvelum`, `pemyesuaian`, `pengherjaan`, ...), link yang kosong dibuat dari nomor tiket, variasi "belum ada blocker", dan persentase dari teks progress. Centang *Rapikan ejaan dengan AI* untuk koreksi ejaan yang lebih luas (perubahan yang mengubah makna ditolak).
- **Isi manual**: setiap kolom bisa diedit langsung dan tersimpan otomatis. Di setiap PIC ada **+ Tambah task untuk <PIC>** (tim, group, dan PIC terisi otomatis), dan di setiap group ada tombol untuk menambah task PIC lain. *Ubah* untuk tiket, judul, link, atau memindahkan task ke PIC lain.
- **Auto-correct saat mengedit**: setiap isian dirapikan saat disimpan (status, salah ketik umum, titik di akhir, persentase dari progress) dan muncul pemberitahuan apa yang dirapikan. Centang **Auto-correct AI** di toolbar untuk koreksi ejaan yang lebih luas.
- **Lanjutkan dari kemarin**: task yang belum Done dibawa ke hari baru, jadi yang tidak di-update terlihat *sama dengan kemarin*.
- **Perlu ditanyakan** (dicek otomatis): status bertentangan dengan progress, next action hasil salin dari task lain, link mengarah ke tiket lain, tanggal "besok" yang sudah lewat, progress tidak berubah 3 hari, blocker yang sama 3 hari (perlu eskalasi), status Code Review tanpa MR, MR sudah merged tapi status masih In Progress, pipeline MR gagal. Bukti GitLab diambil dari MR yang masuk ke Anda.
- **Daftar status** bisa ditambah atau dihapus di halaman (`daily.statuses`).
- **Salin untuk Teams**: semua tim atau satu tim, format sama dengan yang biasa Anda kirim, sudah dirapikan.

## Tracker task: Jira atau Plane

MR Pilot bisa membaca task tim dari **Jira** atau **Plane** (hanya dibaca, tidak mengubah apa pun di sana). Satu pengaturan memilih yang aktif, jadi pindah dari Jira ke Plane cukup mengganti satu nilai.

- **Memilih tracker:** `tracker.provider: jira | plane | none` di `config.yaml` (atau `TRACKER_PROVIDER` di `.env`). Di halaman **Daily task** ada pilihan yang sama di toolbar; pilihan di halaman menang dan langsung berlaku tanpa restart.
- **Pengaturan Plane:** `tracker.plane.url` (alamat API; cloud `https://api.plane.so`), `workspace` (slug dari URL Plane), `api_key` (Profile Settings → Personal Access Tokens), dan opsional `projects` (id / identifier / nama; kosong = semua). Isi lewat `.env`: `PLANE_URL`, `PLANE_WORKSPACE`, `PLANE_API_KEY`.
- **Pengaturan Jira:** `tracker.jira.url`, `token`, opsional `email` (Jira Cloud memakai email + API token; Server/DC memakai Personal Access Token), `projects`, dan `jql` kalau ingin menggantikan JQL bawaan. `flavor` dan `auth` otomatis terdeteksi. `.env`: `JIRA_URL`, `JIRA_EMAIL`, `JIRA_TOKEN`.
- **Tes koneksi:** tombol *Tes koneksi* di halaman Daily task memeriksa alamat dan kunci, dengan pesan yang jelas kalau gagal (kunci ditolak, alamat salah, rate limit).
- **Tarik task:** tombol *Tarik dari Plane/Jira* membuat task Daily untuk setiap task milik anggota tim, per PIC, dengan status dari tracker dan progress "Belum ada update" yang tinggal Anda tanyakan. Task yang sudah ada di Daily tidak diubah dan tidak digandakan. Task yang dibatalkan dan yang sudah lama selesai dilewati.
- **Siapa pemilik task:** dicocokkan dari daftar anggota tim (halaman Delivery tim): username GitLab, bagian depan email, atau nama (tanpa "Mas/Mbak"). Kalau nama di Jira/Plane berbeda, isi kolom **Di Jira/Plane** pada anggota itu (login, email, atau nama; boleh beberapa dipisah koma).
- **Pengecekan tambahan di Daily:** "Di Plane sudah Done, di Daily masih In Progress", "Di Daily sudah Done, di Plane masih In Progress", dan "Assignee di Plane berbeda dengan PIC di Daily".
- **Menulis ke Plane (opsional, mati secara default):** isi `tracker.plane.write: true` lalu mulai ulang. Di halaman **Planning** muncul panel *Tulis ke Plane*: buat sprint berikutnya, masukkan tiket pilihan ke sprint, dan pindahkan sisa sprint berjalan. Setiap aksi dua langkah: pratinjau (hanya membaca Plane), lalu tombol **Terapkan** yang ditekan manusia (pratinjau berlaku 10 menit, sekali pakai, dan ditolak bila keadaan Plane berubah). Tiket yang sudah ada di sprint lain tidak pernah dipindahkan diam-diam, hasil dibaca ulang dari Plane, dan semuanya tercatat di Aktivitas. API key perlu izin tulis cycle (`projects.cycles:write`). **Coba dulu di project percobaan.**
- **Batas:** Plane membatasi 60 request/menit per API key, jadi hasil disimpan `cache_minutes` (default 5 menit). Task yang sudah selesai ikut ditarik sejauh `lookback_days` (default 7).
