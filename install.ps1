<#
MR Pilot - instalasi satu perintah untuk Windows (PowerShell 5.1 atau 7).

  irm https://raw.githubusercontent.com/NovaAndriana/Mr-Pilot/main/install.ps1 | iex

Dengan opsi (pipe ke iex tidak bisa membawa parameter, jadi bungkus sebagai scriptblock):

  & ([scriptblock]::Create((irm https://raw.githubusercontent.com/NovaAndriana/Mr-Pilot/main/install.ps1))) -Server -Port 8787

Yang dikerjakan: cek Docker Desktop (dipasang lewat winget jika belum ada, lalu dinyalakan) -> unduh MR Pilot ke
%USERPROFILE%\mr-pilot -> ambil image siap pakai (jika tidak bisa, build dari source) -> wizard konfigurasi -> jalan ->
buka dashboard. Menjalankan perintah yang sama lagi = update ke versi terbaru; data (token, config, database) tidak disentuh.
Jika Docker Desktop baru dipasang dan Windows minta restart, restart lalu jalankan perintah yang sama lagi (aman diulang).

Opsi installer:
  -Dir PATH          folder instalasi (default %USERPROFILE%\mr-pilot, atau env MRP_DIR)
  -Ref VERSI         tag rilis (mis. v1.2.0) atau branch; default rilis terbaru, jika belum ada rilis: main
  -NoImage           jangan ambil image dari GHCR, selalu build dari source
  -NoOpen            jangan buka browser di akhir
  -Uninstall         hentikan container (data tetap ada); tambah -Purge untuk menghapus folder + data
  -Yes               tanpa pertanyaan (wizard memakai nilai dari environment); alias: -NonInteractive
  -Server -Local -Port N -WithClaudeCode -WithOllama -OllamaModel M    diteruskan ke setup.ps1
Environment (untuk mode pipe ke iex): MRP_DIR, MRP_REF, MRP_REPO, MRP_SOURCE_URL, MRP_SERVER=1, MRP_YES=1
#>

function Install-MrPilot {
  [CmdletBinding()]
  param(
    [string]$Dir = $(if ($env:MRP_DIR) { $env:MRP_DIR } else { Join-Path $HOME "mr-pilot" }),
    [string]$Ref = $env:MRP_REF,
    [switch]$NoImage,
    [switch]$NoOpen,
    [switch]$Uninstall,
    [switch]$Purge,
    [Alias("NonInteractive", "y")][switch]$Yes,
    [switch]$Server,
    [switch]$Local,
    [int]$Port = 0,
    [switch]$WithClaudeCode,
    [switch]$WithOllama,
    [string]$OllamaModel = ""
  )
  $ErrorActionPreference = "Stop"
  $ProgressPreference = "SilentlyContinue"   # Invoke-WebRequest di PowerShell 5.1 sangat lambat jika progress ditampilkan
  $global:MrpExitCode = 0
  $Repo = if ($env:MRP_REPO) { $env:MRP_REPO } else { "NovaAndriana/Mr-Pilot" }
  $SrcUrl = $env:MRP_SOURCE_URL   # tes / mirror internal: alamat zip (boleh file://)
  if ($env:MRP_SERVER -eq "1") { $Server = [switch]$true }
  if ($env:MRP_YES -eq "1") { $Yes = [switch]$true }
  $IsWin = ($env:OS -eq "Windows_NT")
  $assume = [bool]$Yes   # jawaban "ya" yang diminta pengguna sendiri (untuk -Purge)

  function Say($m) { Write-Host "==> $m" -ForegroundColor Cyan }
  function Get-EnvKv($file, $key) {
    if (-not (Test-Path -LiteralPath $file)) { return "" }
    $line = Get-Content -LiteralPath $file | Where-Object { $_ -match "^$key=" } | Select-Object -Last 1
    if ($line) { return ($line -split "=", 2)[1].Trim('"') } else { return "" }
  }
  function Set-EnvKv($file, $key, $value) {
    # List (bukan array pipeline) supaya 1 baris tidak berubah jadi string.
    $lines = [System.Collections.Generic.List[string]]::new()
    if (Test-Path -LiteralPath $file) { foreach ($l in [IO.File]::ReadAllLines($file)) { $lines.Add($l) } }
    $found = $false
    for ($i = 0; $i -lt $lines.Count; $i++) { if ($lines[$i] -match "^$key=") { $lines[$i] = "$key=$value"; $found = $true } }
    if (-not $found) { $lines.Add("$key=$value") }
    [IO.File]::WriteAllLines($file, $lines.ToArray(), (New-Object System.Text.UTF8Encoding($false)))
  }
  function Test-DockerUp {
    # Docker menulis progres ke stderr; di PowerShell 5.1 + Stop itu jadi error. Nilai dinilai dari exit code saja.
    $old = $ErrorActionPreference; $ErrorActionPreference = "Continue"
    try { & docker info *> $null } catch { return $false } finally { $ErrorActionPreference = $old }
    return ($LASTEXITCODE -eq 0)
  }
  function Update-SessionPath {
    # PATH sesi ini tidak ikut berubah setelah instalasi program baru; muat ulang dari registry + lokasi Docker Desktop.
    if (-not $IsWin) { return }
    $m = [Environment]::GetEnvironmentVariable("Path", "Machine"); $u = [Environment]::GetEnvironmentVariable("Path", "User")
    $env:Path = (@($m, $u, $env:Path) | Where-Object { $_ }) -join ";"
    $bin = Join-Path $env:ProgramFiles "Docker\Docker\resources\bin"
    if ((Test-Path $bin) -and ($env:Path -notlike "*$bin*")) { $env:Path += ";$bin" }
  }
  function Ensure-Docker {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) { Update-SessionPath }
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
      Say "Docker Desktop belum terpasang."
      if (-not $IsWin) { throw "Docker belum terpasang. Pasang Docker lalu ulangi." }
      if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        throw "winget tidak ditemukan (butuh Windows 10 1809+/11 dengan App Installer). Pasang Docker Desktop manual dari https://www.docker.com/products/docker-desktop/ lalu jalankan perintah instalasi ini lagi."
      }
      Say "Memasang Docker Desktop lewat winget (akan muncul permintaan izin administrator)"
      & winget install -e --id Docker.DockerDesktop --accept-package-agreements --accept-source-agreements
      $wc = $LASTEXITCODE
      Update-SessionPath
      if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        throw "Docker Desktop belum bisa dipakai setelah instalasi (winget kode $wc). Restart Windows bila diminta, lalu jalankan perintah instalasi ini lagi."
      }
    }
    if (-not (Test-DockerUp)) {
      $exe = if ($IsWin) { Join-Path $env:ProgramFiles "Docker\Docker\Docker Desktop.exe" } else { "" }
      if ($exe -and (Test-Path $exe)) { Say "Menyalakan Docker Desktop"; Start-Process $exe }
      $tries = if ($env:MRP_DOCKER_WAIT_TRIES) { [int]$env:MRP_DOCKER_WAIT_TRIES } else { 90 }
      Write-Host -NoNewline "    menunggu Docker siap "
      for ($i = 0; $i -lt $tries; $i++) {
        if (Test-DockerUp) { break }
        Write-Host -NoNewline "."; Start-Sleep 2
      }
      Write-Host ""
      if (-not (Test-DockerUp)) {
        throw ("Docker belum berjalan. Pertama kali: buka Docker Desktop, setujui syarat penggunaan, dan tunggu status 'running'. " +
               "Jika diminta mengaktifkan WSL 2 / restart, lakukan itu. Setelah itu jalankan perintah instalasi yang sama lagi (aman diulang).")
      }
    }
  }
  function Get-ChildPowerShell { return (Get-Process -Id $PID).Path }
  function Invoke-Setup([string[]]$SetupArgs) {
    # setup.ps1 dijalankan sebagai proses sendiri: ia memakai exit, Set-Location, dan membaca input terminal.
    $setup = Join-Path $Dir "setup.ps1"
    $argline = ('-NoProfile -ExecutionPolicy Bypass -File "{0}" {1}' -f $setup, ($SetupArgs -join " ")).Trim()
    $p = Start-Process -FilePath (Get-ChildPowerShell) -ArgumentList $argline -NoNewWindow -Wait -PassThru -WorkingDirectory $Dir
    return $p.ExitCode
  }

  try {
    # ---- sistem operasi & folder
    if (-not $IsWin -and $env:MRP_ALLOW_ANY_OS -ne "1") {
      throw "install.ps1 untuk Windows. macOS/Linux/WSL: curl -fsSL https://raw.githubusercontent.com/$Repo/main/install.sh | bash"
    }
    if ($IsWin) { [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12 }
    if (-not $Dir) { throw "Folder instalasi kosong." }
    $full = [IO.Path]::GetFullPath($Dir).TrimEnd("\", "/")
    $home_ = [IO.Path]::GetFullPath($HOME).TrimEnd("\", "/")
    if (-not $full -or $full -eq $home_ -or ([IO.Path]::GetPathRoot($full).TrimEnd("\", "/") -eq $full)) {
      throw "Folder instalasi tidak valid: '$Dir'"
    }
    $Dir = $full

    # ---- terminal: tanpa input interaktif (mis. dijalankan dari pipeline otomatis) wizard tidak bisa bertanya
    $nonInt = [bool]$Yes
    if (-not $nonInt -and [Console]::IsInputRedirected) {
      $nonInt = $true
      Write-Host "Catatan: tidak ada terminal interaktif, memakai mode non-interaktif (nilai default / environment)."
      Write-Host "         Isi token dengan: cd $Dir; .\setup.bat config"
    }

    # ---- uninstall
    if ($Uninstall) {
      if (-not ((Test-Path (Join-Path $Dir "setup.ps1")) -and (Test-Path (Join-Path $Dir "docker-compose.yml")))) {
        throw "MR Pilot tidak ditemukan di $Dir."
      }
      if (Get-Command docker -ErrorAction SilentlyContinue) {
        Say "Menghentikan MR Pilot"
        $rc = Invoke-Setup @("stop")
        if ($rc -ne 0) { Write-Host "    (container sudah berhenti / Docker tidak berjalan)" }
      }
      if ($Purge) {
        if (-not $assume) {
          if ([Console]::IsInputRedirected) { throw "Konfirmasi penghapusan butuh terminal. Tambahkan -Yes jika benar-benar ingin menghapus $Dir." }
          $a = Read-Host "    HAPUS $Dir beserta data (token, config, database)? ketik 'hapus'"
          if ($a -ne "hapus") { throw "Dibatalkan." }
        }
        Set-Location -Path $HOME
        Remove-Item -LiteralPath $Dir -Recurse -Force
        Say "Dihapus: $Dir"
      } else {
        Say "Selesai. Data tetap ada di $Dir\data. Hapus semuanya: install.ps1 -Uninstall -Purge"
      }
      return
    }

    # ---- Docker lebih dulu (setup.ps1 berhenti jika Docker baru dipasang, jadi dipastikan di sini)
    Ensure-Docker

    # ---- versi yang dipasang
    $imageTag = ""
    if (-not $SrcUrl -and -not $Ref) {
      try {
        $rel = Invoke-RestMethod -Uri "https://api.github.com/repos/$Repo/releases/latest" -Headers @{ "User-Agent" = "mr-pilot-installer" } -TimeoutSec 20
        $Ref = [string]$rel.tag_name
      } catch { $Ref = "" }   # belum ada rilis (404) atau offline: pakai main
    }
    if (-not $Ref) { $Ref = "main" }
    if ($Ref -match "^[vV]?[0-9]") {
      $zipUrl = "https://github.com/$Repo/archive/refs/tags/$Ref.zip"; $imageTag = $Ref
    } elseif ($Ref -eq "main") {
      $zipUrl = "https://github.com/$Repo/archive/refs/heads/main.zip"; $imageTag = "latest"
    } else {
      $zipUrl = "https://github.com/$Repo/archive/refs/heads/$Ref.zip"   # branch lain: tanpa image
    }
    if ($SrcUrl) { $zipUrl = $SrcUrl }

    # ---- source
    if (Test-Path (Join-Path $Dir ".git")) {
      Say "Folder $Dir adalah clone git: update dengan git pull"
      if (-not (Get-Command git -ErrorAction SilentlyContinue)) { throw "Butuh git untuk memperbarui clone di $Dir." }
      & git -C $Dir pull --ff-only
      if ($LASTEXITCODE -ne 0) { Write-Host "    (git pull gagal; memakai versi yang ada)" }
    } else {
      if ((Test-Path $Dir) -and (@(Get-ChildItem -LiteralPath $Dir -Force).Count -gt 0) -and -not (Test-Path (Join-Path $Dir "setup.ps1"))) {
        throw "Folder $Dir sudah ada dan bukan instalasi MR Pilot. Pilih folder lain: -Dir PATH"
      }
      $tmp = Join-Path ([IO.Path]::GetTempPath()) ("mrpilot." + [Guid]::NewGuid().ToString("N").Substring(0, 8))
      New-Item -ItemType Directory -Force -Path $tmp | Out-Null
      try {
        $zip = Join-Path $tmp "src.zip"
        Say "Mengunduh MR Pilot ($Ref)"
        if ($zipUrl -match "^file://") { Copy-Item -LiteralPath ([Uri]$zipUrl).LocalPath -Destination $zip }
        elseif (Test-Path -LiteralPath $zipUrl) { Copy-Item -LiteralPath $zipUrl -Destination $zip }
        else {
          $ok = $false
          for ($i = 1; $i -le 3 -and -not $ok; $i++) {
            try { Invoke-WebRequest -Uri $zipUrl -OutFile $zip -UseBasicParsing -TimeoutSec 120; $ok = $true }
            catch { if ($i -lt 3) { Start-Sleep 3 } else { $lastErr = $_.Exception.Message } }
          }
          if (-not $ok) { throw "Tidak bisa mengunduh $zipUrl ($lastErr). Cek koneksi/proxy, atau unduh manual lalu: `$env:MRP_SOURCE_URL='C:\path\src.zip'" }
        }
        $x = Join-Path $tmp "x"
        try { Expand-Archive -LiteralPath $zip -DestinationPath $x -Force } catch { throw "File unduhan rusak." }
        $root = $x
        if (-not (Test-Path (Join-Path $root "setup.ps1"))) {
          $kids = @(Get-ChildItem -LiteralPath $x -Directory)
          if ($kids.Count -eq 1) { $root = $kids[0].FullName }
        }
        if (-not ((Test-Path (Join-Path $root "setup.ps1")) -and (Test-Path (Join-Path $root "docker-compose.yml")))) {
          throw "Isi unduhan bukan MR Pilot."
        }
        New-Item -ItemType Directory -Force -Path $Dir | Out-Null
        # data\ dan .env tidak ada di arsip, jadi tidak tertimpa
        Get-ChildItem -LiteralPath $root -Force | Copy-Item -Destination $Dir -Recurse -Force
      } finally {
        Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
      }
    }
    [IO.File]::WriteAllText((Join-Path $Dir ".mrp-ref"), "$Ref`n", (New-Object System.Text.UTF8Encoding($false)))

    # ---- image siap pakai (setup.ps1 mencoba pull, jika gagal build dari source)
    $envFile = Join-Path $Dir ".env"
    if (-not $NoImage -and $imageTag -and -not (Get-EnvKv $envFile "MRP_IMAGE")) {
      Set-EnvKv $envFile "MRP_IMAGE" ("ghcr.io/{0}:{1}" -f $Repo.ToLower(), $imageTag)
    }

    # ---- jalankan setup.ps1: install baru, atau update bila sudah pernah dikonfigurasi
    $cmd = "install"
    if (Test-Path (Join-Path $Dir "data\config.yaml")) { $cmd = "update" }
    $a = @($cmd)
    if ($Server) { $a += "-Server" }
    if ($Local) { $a += "-Local" }
    if ($Port -gt 0) { $a += @("-Port", "$Port") }
    if ($WithClaudeCode) { $a += "-WithClaudeCode" }
    if ($WithOllama) { $a += "-WithOllama" }
    if ($OllamaModel) { $a += @("-OllamaModel", $OllamaModel) }
    if ($nonInt) { $a += "-NonInteractive" }
    Say "Menjalankan setup ($cmd)"
    $rc = Invoke-Setup $a
    if ($rc -ne 0) { throw "setup.ps1 gagal (kode $rc). Lihat pesan di atas; ulangi dengan menjalankan perintah yang sama." }

    # ---- buka dashboard
    $p = Get-EnvKv $envFile "MRP_PORT"; if (-not $p) { $p = "8787" }
    if (-not $NoOpen -and -not $nonInt -and $IsWin) { try { Start-Process "http://127.0.0.1:$p" } catch { } }
    Write-Host ""
    Say "Selesai. Folder: $Dir"
    Write-Host "    Kelola    : cd $Dir; .\setup.bat logs | status | doctor | config | stop"
    Write-Host "    Update    : jalankan lagi perintah instalasi yang sama"
    Write-Host "    Hapus     : & `"$Dir\install.ps1`" -Uninstall   (data tetap; tambah -Purge untuk hapus semua)"
  } catch {
    Write-Host "GAGAL: $($_.Exception.Message)" -ForegroundColor Red
    $global:MrpExitCode = 1
  }
}

Install-MrPilot @args
# Dijalankan sebagai file (bukan lewat iex): beri exit code. Lewat iex tidak memakai exit supaya jendela PowerShell pengguna tidak tertutup.
if ($MyInvocation.MyCommand.Path -and $global:MrpExitCode) { exit $global:MrpExitCode }
