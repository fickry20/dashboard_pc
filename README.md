# PC Dashboard (Windows Monitor & Remote Control)

Dashboard web ringan untuk mengubah HP Android bekas menjadi **layar pemantau sistem dan remote kontrol laptop Windows** lewat jaringan Wi-Fi lokal. Seluruh tampilan berjalan *offline* tanpa CDN eksternal dan tidak memerlukan aplikasi monitoring tambahan seperti Libre Hardware Monitor maupun driver NVIDIA.

## Fitur Utama

- **Pemantauan Real-Time (Tiap 1 Detik)**
  - **CPU:** Persentase beban total, *arc gauge* dinamis, grafik area (*sparkline*), frekuensi (`GHz`), bar beban per thread/core, serta suhu CPU via ACPI Thermal Zone *(otomatis tampil bila didukung BIOS)*.
  - **GPU (Integrated / Non-NVIDIA):** Membaca nama grafis bawaan Windows (Intel UHD/Iris Xe, AMD Radeon) dan persentase beban kerja langsung lewat Windows PDH (`pdh.dll`).
  - **RAM:** Persentase penggunaan, kapasitas terpakai/total, dan memori tersedia (`GB`).
  - **I/O & Jaringan:** Kecepatan Download/Upload (`KB/s` atau `MB/s`) dan Read/Write disk (`MB/s`) dengan bar skala logaritmik.
  - **Penyimpanan:** Deteksi otomatis seluruh partisi aktif, termasuk hardisk atau SSD eksternal.
  - **Info Sistem:** Nama host, *uptime*, status & persentase baterai laptop, jam digital, dan indikator koneksi live.
- **Kontrol Jarak Jauh dari Layar Sentuh**
  - **Media:** Previous, Play/Pause, Next.
  - **Volume:** Mute/Unmute, Volume −, Volume +.
  - **Sistem:** Lock layar Windows dan Sleep (dilengkapi dialog konfirmasi ganda).
- **Keamanan Kontrol**
  - Akses tombol kontrol dikunci di balik **PIN** dengan *numpad* layar sentuh (tanpa memunculkan keyboard HP).
  - Verifikasi *constant-time* menggunakan `hmac.compare_digest`.
  - Cookie sesi `HttpOnly` & `SameSite=Lax` dengan masa aktif otomatis **15 menit** (terkunci ulang otomatis saat sesi habis atau laptop masuk Sleep).
  - Proteksi *brute-force*: salah PIN **5 kali** berturut-turut membekukan akses dari IP tersebut selama **60 detik**.
- **Antarmuka Modern & Full Screen**
  - Gaya Bento *glassmorphic* mode gelap dengan tata letak **1 layar penuh (`100dvh`, tanpa scroll)** untuk orientasi *landscape* HP, serta responsif saat *portrait*.
  - Tombol **Fullscreen** satu ketuk (Fullscreen API) untuk menyembunyikan bilah alamat browser.
  - Mendukung `manifest.json` dan ikon vektor SVG.

## Tech Stack

- **Backend:** Python 3, [Flask](https://flask.palletsprojects.com/), [psutil](https://github.com/giampaolo/psutil)
- **Integrasi Windows (bawaan Python):** `ctypes` (`user32.dll`, `powrprof.dll`, `pdh.dll`), `subprocess` (PowerShell CIM/WMI), `hmac`, `secrets`
- **Frontend:** HTML, CSS, JavaScript murni, dan grafik SVG (tanpa framework & tanpa CDN)

## Struktur Folder

```text
dashboard-pc/
├── app.py
├── templates/
│   └── index.html
├── .gitignore
└── README.md
```

## Persyaratan

- Laptop/PC dengan **Windows 10 / 11**
- **Python 3** (pastikan opsi *Add python.exe to PATH* dicentang saat instalasi)
- HP Android (atau perangkat lain) yang terhubung ke **jaringan Wi-Fi lokal yang sama**

## Cara Instalasi & Menjalankan

1. **Clone repositori**

   ```bash
   git clone [https://github.com/fickry20/dashboard_pc.git](https://github.com/fickry20/dashboard_pc.git)
   cd dashboard_pc
   ```

2. **Install dependency**

   ```bash
   pip install flask psutil
   ```

3. **Atur PIN dan jalankan server**

   Contoh menggunakan PIN `582910`:

   - **Command Prompt (CMD):**

     ```cmd
     set DASHBOARD_PIN=582910
     python app.py
     ```

   - **PowerShell:**

     ```powershell
     $env:DASHBOARD_PIN="582910"
     python app.py
     ```

   *(Saat pertama kali dijalankan, jika muncul jendela **Windows Defender Firewall**, centang **Private networks** lalu klik **Allow access**.)*

4. **Cek alamat IP lokal laptop**

   Jalankan perintah berikut di terminal lain, lalu catat **IPv4 Address** pada adapter Wi-Fi/Ethernet:

   ```cmd
   ipconfig
   ```

5. **Buka dari browser HP Android**

   Akses `http://IP-LAPTOP:5000` (contoh: `http://192.168.1.12:5000`), putar HP ke posisi *landscape*, lalu ketuk ikon **Fullscreen** di pojok kanan atas bilah header.

## Konfigurasi Environment Variable

| Variabel | Default | Keterangan |
| :--- | :--- | :--- |
| `DASHBOARD_PIN` | `1234` | PIN untuk membuka akses tombol kontrol. **Wajib diganti** sebelum pemakaian rutin. |
| `DASHBOARD_SECRET` | Acak setiap start | *Secret key* cookie sesi Flask. Jika dibiarkan kosong, sesi otomatis direset tiap server dijalankan ulang. |

## Endpoint API

| Method | Endpoint | Keterangan |
| :--- | :--- | :--- |
| `GET` | `/` | Halaman utama dashboard (`templates/index.html`) |
| `GET` | `/api/stats` | Data telemetri *real-time* (CPU, GPU, RAM, jaringan, disk I/O, partisi, baterai, uptime) |
| `GET` | `/api/control/status` | Status kunci kontrol, sisa waktu sesi, dan status *lockout* |
| `POST` | `/api/control/unlock` | Verifikasi PIN (`{"pin": "..."}`) untuk membuka akses kontrol |
| `POST` | `/api/control/lock` | Mengunci ulang sesi kontrol secara manual |
| `POST` | `/api/control/action` | Menjalankan aksi kontrol (`media_prev`, `media_play_pause`, `media_next`, `vol_mute`, `vol_down`, `vol_up`, `lock`, `sleep`) |
| `GET` | `/manifest.json` | Web App Manifest (mode *fullscreen* & orientasi *landscape*) |
| `GET` | `/icon.svg` | Ikon aplikasi vektor SVG |

## Tips Pemakaian di HP Android

- **Layar tetap menyala:** Karena akses lokal memakai `http://` biasa (bukan HTTPS), API *Wake Lock* browser tidak aktif. Gunakan opsi **Stay awake** (*Tetap aktif saat mengisi daya*) di **Developer Options** Android dan atur kecerahan layar ke kisaran **30–50%** agar perangkat tetap adem.
- **Auto-fullscreen tanpa mengetuk tombol:** Jika ingin dashboard langsung terbuka dalam mode *kiosk* penuh, kamu bisa membukanya menggunakan aplikasi kiosk browser Android.
- **Lompatan volume:** Satu ketukan tombol `Vol +` / `Vol −` mengirim satu sinyal tombol volume Windows. Ubah nilai pengali (`1`) pada `MEDIA_VOLUME_MAP` di `app.py` menjadi `2` atau `3` jika perubahan volume dirasa terlalu pelan.

## Keterbatasan & Catatan Keamanan

- **Sensor suhu GPU bawaan:** Windows secara bawaan tidak menyediakan API untuk membaca suhu iGPU Intel/AMD tanpa driver kernel pihak ketiga, sehingga kartu GPU menampilkan **beban kerja (`%`)** dan nama adapter grafis.
- **Sensor suhu CPU ACPI:** Pembacaan suhu CPU bergantung pada dukungan ACPI Thermal Zone dari BIOS laptop. Jika tidak tersedia, *pill* suhu otomatis disembunyikan agar tampilan tetap bersih.
- **Mode Sleep vs Hibernate:** Pada beberapa laptop Windows dengan *Hibernate* aktif, perintah `SetSuspendState` dapat memicu Hibernate alih-alih Sleep.
- **Khusus jaringan lokal privat:** Server berjalan di HTTP biasa tanpa enkripsi TLS. Jangan ekspos port `5000` langsung ke internet publik via *port forwarding* router tanpa lapisan HTTPS atau VPN privat (seperti Tailscale).

## Ide Pengembangan

- Menambahkan `requirements.txt` untuk memudahkan instalasi ulang.
- Menjalankan server otomatis di latar belakang tanpa jendela terminal saat Windows menyala (`pythonw.exe` + `shell:startup`).
- Menambahkan tombol pintas untuk mematikan layar laptop saja dan membuka aplikasi favorit.

## Lisensi

Proyek ini dibuat untuk penggunaan pribadi dan bebas dimodifikasi sesuai kebutuhan. Tambahkan file `LICENSE` (misalnya MIT) jika ingin menentukan ketentuan distribusi ulang di GitHub.
