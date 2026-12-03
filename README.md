# termux-bridge

Jembatan perintah antara chat AI (lewat GitHub) dan HP Android (lewat Termux).
Dirancang supaya perintah bisa dikirim dari mana saja (chat, komputer lain, dll)
tanpa perlu copy-paste manual di HP, dengan lapisan keamanan bawaan.

Ini repo **template/distribusi** — generik, tidak berisi data atau riwayat
perintah siapa pun. Tiap orang yang pakai akan membuat repo **privat sendiri**
untuk data `inbox`/`outbox` mereka (lihat langkah 4 di bawah).

## Cara kerja

1. File `.cmd` ditaruh di `inbox/` repo privat kamu (satu perintah per baris).
2. Pelari (`termux-bridge-runner.py`) di HP polling repo itu tiap 20 detik.
3. Perintah yang ada di **daftar aman** dijalankan otomatis:
   - baca-saja: `uname`, `date`, `whoami`, `df`, `free`, `uptime`, `pgrep`, `ps`, dll
   - baca file (`ls`/`cat`/`head`/`tail`/`grep`/dll), asal path di dalam `$HOME`
     dan bukan `.env`/`.ssh`/token/kredensial
   - `pkg install`/`pip install` dengan nama paket sederhana
   - `git clone` dari `github.com`
   - `pkg list-installed`, `git status/log/diff/branch`, dll (daftar tetap,
     bisa diperluas di `EXACT`/`VERSION_FLAGS` dalam skrip)
   - `mkdir`
4. Perintah di luar daftar itu (termasuk apa pun yang pakai `&&`, `source`, `rm`,
   `su`, dll) **ditahan** dan hanya bisa dieksekusi lewat `approve NAMA` langsung
   di HP — sengaja tidak bisa di-approve lewat repo, supaya kalau repo bocor,
   penyusup tetap tidak bisa menyetujui sendiri.
5. Hasil ditulis ke `outbox/NAMA.out` dan di-push balik ke repo privat (token/secret
   di output otomatis di-redact).

## Pemasangan di HP baru (dari nol)

**1. Termux** — install dari **F-Droid**, bukan Play Store (versi Play Store
sudah dihentikan dan tidak dapat update).

**2. Paket dasar**
```
pkg update -y
pkg install -y python git gh termux-api
```

**3. Login GitHub CLI** (pakai akun GitHub kamu sendiri)
```
gh auth login
```
Pilih: GitHub.com → HTTPS → Login with a web browser → ikuti kode yang muncul.

**4. Ambil skrip pelari dan buat repo privat sendiri**
```
git clone https://github.com/danielmaude28/termux-bridge-public ~/termux-bridge-public
cp ~/termux-bridge-public/termux-bridge-runner.py ~/
python ~/termux-bridge-runner.py setup
```
`setup` otomatis membuat repo **privat baru** lewat `gh repo create` (nama
default `termux-bridge`, bisa diubah lewat variabel `REPO_NAME` di bagian atas
skrip sebelum dijalankan) — di situlah `inbox`/`outbox` dan riwayat perintahmu
tersimpan, terpisah dari repo publik ini.

**5. Set identitas Git** (wajib — kalau tidak, commit otomatis gagal diam-diam)
```
git config --global user.email "USERNAME@users.noreply.github.com"
git config --global user.name "USERNAME"
```

**6. Jalankan**
```
termux-wake-lock
nohup python ~/termux-bridge-runner.py run > ~/bridge.log 2>&1 &
```
Cek hidup: `pgrep -f "termux-bridge-runner.py run"`

**7. Stabilitas** (lihat bagian di bawah) — tanpa ini, Android akan membunuh
proses di atas setelah beberapa saat.

## Stabilitas (watchdog)

Beberapa skin Android (XOS/Transsion, MIUI, ColorOS, dll) suka membunuh
proses background. Tidak butuh root:

- **Battery**: Settings → Aplikasi → Termux → Baterai → *Tanpa batasan* + Autostart aktif
- **Watchdog** lewat Android JobScheduler, mengecek tiap ≤15 menit dan
  menghidupkan ulang pelari kalau mati:
  ```
  cat > ~/bridge-watchdog.sh << 'EOF'
  #!/data/data/com.termux/files/usr/bin/sh
  if ! pgrep -f "termux-bridge-runner.py run" > /dev/null; then
    termux-wake-lock
    nohup python ~/termux-bridge-runner.py run > ~/bridge.log 2>&1 &
  fi
  EOF
  chmod +x ~/bridge-watchdog.sh
  termux-job-scheduler --job-id 2001 --period-ms 900000 \
    --script ~/bridge-watchdog.sh --persisted true
  ```
  Catatan: opsi `--network-type` tidak selalu dikenali (tergantung versi
  Termux:API) — kalau error "unrecognized option", hapus saja opsi itu.
- **Termux:Boot** (dari F-Droid) — auto-start pelari saat HP reboot:
  ```
  mkdir -p ~/.termux/boot
  cat > ~/.termux/boot/start-bridge.sh << 'EOF'
  #!/data/data/com.termux/files/usr/bin/sh
  termux-wake-lock
  nohup python ~/termux-bridge-runner.py run > ~/bridge.log 2>&1 &
  EOF
  chmod +x ~/.termux/boot/start-bridge.sh
  ```

## Masalah yang umum terjadi

- **Commit gagal diam-diam**: `git commit` butuh `user.email`/`user.name` ter-set
  (langkah 5 di atas); kalau belum, skrip gagal commit tanpa pesan error apa pun
  (skrip belum punya pengecekan hasil commit/push — lihat TODO).
- **Jangan jalankan `run` dua kali** di HP yang sama — dua proses rebutan git
  lock bisa bikin commit gagal.
- **Perintah tanpa shell tidak expand `~`** — kalau mengirim `.cmd` dari luar
  HP, pakai path absolut (mis. `/data/data/com.termux/files/home/...`), bukan
  `~/...`, untuk perintah yang lewat jalur aman (non-shell).
- `find` **tidak ada di daftar aman** (akan ditahan, butuh approve manual di HP).

## TODO

- Tambahkan logging eksplisit kalau `git commit`/`push` gagal di `commit_push()`.
