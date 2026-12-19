# Omina — OLT Monitoring Administration

![Python](https://img.shields.io/badge/Python-3.11+-2563eb?style=flat-square&logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-Async-059669?style=flat-square&logo=fastapi&logoColor=white)
![Storage](https://img.shields.io/badge/Storage-Encrypted%20JSON%20(AES--256--GCM)-4f46e5?style=flat-square)
![Protocol](https://img.shields.io/badge/SNMP-v2c%20%2F%20v3-0284c7?style=flat-square)
![Docker](https://img.shields.io/badge/Deploy-Docker%20Compose%20%7C%20Ubuntu-0f172a?style=flat-square&logo=docker&logoColor=white)

**Omina (OLT Monitoring Administration)** adalah aplikasi web dashboard monitoring **multi-OLT EPON** (teruji langsung pada HiOSO HA7304 / HA7302 dan siap dikembangkan multi-vendor) yang ringan, modern, responsif, dan **100% tanpa database (*database-less*)**.

Seluruh konfigurasi OLT, kredensial SNMP, snapshot data ONU, dan riwayat status disimpan dalam file JSON terenkripsi **AES-256-GCM** dengan mekanisme *atomic write* dan *file locking*.

---

## Pratinjau Tampilan

### 1. Ringkasan Global & Chart Analitik
![Dashboard Overview & Analytics](docs/assets/dashboard-overview.png)

### 2. Grouping Daerah, Ilustrasi Panel Depan OLT & Indikator Kapasitas PON
![OLT Hardware Chassis & Region Grouping](docs/assets/olt-chassis-grouping.png)

### 3. Pencarian & Filter ONU Global, Redaman Optik & Export Data
![Global ONU Search & Optical Power Table](docs/assets/onu-global-table.png)

---

## Fitur yang Tersedia

### 1. Dashboard Minimalis Modern (Light & Dark Mode)
- Desain elegan minimalis bertone putih (*default*) dengan aksen highlight warna untuk status jaringan, ditambah tombol **Dark Mode** untuk kenyamanan NOC malam hari.
- **6 Kartu KPI Global**: Total OLT (Up/Down & jumlah area), Total ONU, ONU Online (dengan persentase ketersediaan), Offline/LOS, Redaman Buruk (`< -25 dBm` / kritis `< -27 dBm`), serta indikator **PON Padat / Penuh**.
- **3 Chart Analitik Global** (*Chart.js*):
  - *Ketersediaan ONU* (Doughnut Chart Online vs Offline/LOS/Dying Gasp)
  - *Distribusi Redaman Optik Rx* (Bar Chart Excellent / Normal / Warning / Critical / N/A)
  - *Beban ONU per OLT* (Stacked Bar Chart perbandingan antar site)

### 2. Grouping Monitoring per Daerah / Area (Multi-Site)
- Kelola banyak OLT yang tersebar di berbagai lokasi dengan pengelompokan **Daerah / Area** (1 daerah dapat berisi beberapa OLT).
- **Tab Filter Cepat per Daerah** di bagian atas beserta ringkasan jumlah OLT, total ONU, dan persentase kapasitas area.
- Mendukung tampilan **Visual OLT** (kartu simetris dengan ilustrasi perangkat) maupun tampilan **Tabel** ringkas, plus fitur *collapse/expand* tiap daerah.

### 3. Ilustrasi UI Panel Depan OLT Interaktif
- Ilustrasi panel depan perangkat bergaya *brushed-metal* yang otomatis menyesuaikan model & jumlah port (**2-PON / HA7302**, **4-PON / HA7304**, **8-PON**, **16-PON**) lengkap dengan lampu LED `PWR`/`SYS`/`ALM`, port **PON SFP**, dan port **Uplink GE/SFP**.
- Setiap port PON menampilkan jumlah ONU terhadap batas kapasitas dan rata-rata redaman, serta **dapat diklik langsung** untuk memfilter tabel ONU ke port PON tersebut.
- Menampilkan **Uptime perangkat** real-time (misal `10d 21h 11m`) di setiap kartu OLT dan halaman detail.

### 4. Penanda Kapasitas Maksimal PON (Anti-Latensi Tinggi)
- Membantu NOC menjaga latensi tetap rendah dengan batas kapasitas default otomatis per model OLT:
  - **OLT 4-PON (atau 8/16-PON)**: default **`60 ONU / PON`** (240 ONU untuk 4-PON).
  - **OLT 2-PON**: default **`80 ONU / PON`** (160 ONU untuk 2-PON).
  - Nilai default global dapat diubah kapan saja lewat tombol **`⚙ Pengaturan`** di header dashboard, dan setiap OLT juga dapat diset **1 angka batas maksimal** khusus yang berlaku seragam untuk semua port PON pada OLT tersebut.
- Dilengkapi **progress bar kapasitas** di setiap port PON:
  - **Hijau (`< 80%`)**: Aman / latensi rendah.
  - **Kuning (`80% – 94%`)**: Padat, perlu pemantauan.
  - **Merah berkedip (`≥ 95%` / penuh)**: Rawan latensi tinggi — muncul peringatan di kartu OLT dan KPI global.
- Grafik **Distribusi ONU per PON Port** di halaman Detail OLT dilengkapi garis putus-putus batas maksimal (`60` / `80`).

### 5. Async SNMP Collector, Global Sync & Optimasi CPU OLT Embedded
- **Pengaturan Waktu Sinkronisasi Global (`⚙ Pengaturan`)**: Atur jadwal polling otomatis sekali untuk seluruh OLT (dengan preset cepat `1m` / `3m` / `5m` / `10m` atau detik kustom), lengkap dengan tombol **`⚡ Force Sync`** di header untuk memaksa sinkronisasi instan ke seluruh OLT aktif kapan saja.
- Mendukung **SNMPv2c** dan **SNMPv3** (`MD5`/`SHA`, `DES`/`AES`, `noAuthNoPriv`/`authNoPriv`/`authPriv`).
- Polling paralel antar-OLT (timeout 1 OLT tidak mengganggu OLT lain), namun **terjadwal berurutan (*sequential*)** pada 1 OLT dengan lock anti-overlap agar CPU kecil OLT HiOSO tetap stabil.
- **Smart Split Polling**:
  - Tabel RAM OLT (`MAC`, `Status`, `Nama Pelanggan`, `Jarak/RTT`) dibaca cepat dengan `snmpbulkwalk -Cr10` (fallback otomatis ke `snmpwalk`).
  - Tabel OAM DDM (`Rx Power` dibaca tiap siklus; `Tx Power`, `Voltage`, `Temperature` dibaca tiap 5 siklus atau saat klik **Poll**) sehingga memangkas beban OAM ke CPU OLT hingga 75%.
  - **Cache Preservation**: Nilai terakhir (seperti MAC Address / Nama) tetap dipertahankan bila salah satu walk sempat timeout sesaat.

### 6. Integrasi API Pelanggan (Manual Sync) & Pelacakan Last Disconnect
- **Solusi Reset Nama ONU HiOSO**: Saat OLT HiOSO mati/reboot, nama ONU di perangkat sering kembali ke default (`ONU-1.1.1`). Omina dapat mencocokkan MAC Address ONU (`AA:BB:CC:DD:EE:FF`) dengan API Billing/Customer Anda (misal `http://127.0.0.1:3001/api/integrations/omina/customers?onlyWithCallerId=true`) melalui **tombol manual `👥 Sync Customer`** (tidak membebani API saat polling otomatis).
- Data nama pelanggan, PPPoE, paket, alamat, dan *last disconnect* disimpan terenkripsi di `data/customers.enc.json` (fetch dilakukan dari backend Python sehingga aman dari isu CORS & *mixed-content*).
- **Pelacakan Last Time Disconnect**: Omina secara otomatis merekam waktu *disconnect* ketika ONU berpindah status dari `Online → Offline/LOS` dan menampilkannya bersama data *last disconnect* dari API Customer.

### 7. Keamanan, Enkripsi & Export Data
- **Tanpa Database**: Seluruh file konfigurasi (`data/olts.enc.json`) dan snapshot (`data/snapshots/<id>.enc.json`) dienkripsi **AES-256-GCM** menggunakan master key dari `.env`.
- **Atomic Write & File Locking**: Penulisan melewati file sementara `.tmp` + `fsync` + `os.replace()` + `fcntl.flock` agar data tidak korup saat server mati mendadak.
- **Autentikasi Admin**: Halaman login terproteksi signed session cookie (`itsdangerous`).
- **Riwayat Perubahan Status**: *Ring buffer* otomatis mencatat perpindahan status ONU (`Online → Offline`, dll.).
- **Export CSV & JSON**: Unduh data ONU global maupun per OLT (terdekripsi hanya untuk user yang login).

---

## Panduan Instalasi (Ubuntu Linux)

### Prasyarat
- Server **Ubuntu Linux** (20.04 / 22.04 / 24.04) dengan akses jaringan ke OLT (LAN / VPN WireGuard / Routing MikroTik).
- **Docker** & **Docker Compose** *(direkomendasikan)*, atau Python 3.11+ & `snmp` (`net-snmp`).

---

### Opsi A: Instalasi via Docker Compose (Direkomendasikan)

#### 1. Clone Repository
```bash
git clone https://github.com/openminded/omina.git /opt/omina
cd /opt/omina
```

#### 2. Buat & Konfigurasi File `.env`
Salin template `.env.example` menjadi `.env`:
```bash
cp .env.example .env
```

Generate `ENCRYPTION_KEY` (32-byte base64) dan `APP_SECRET_KEY`:
```bash
python3 -c "import os, base64; print('ENCRYPTION_KEY=' + base64.urlsafe_b64encode(os.urandom(32)).decode())"
python3 -c "import secrets; print('APP_SECRET_KEY=' + secrets.token_hex(32))"
```

Edit `.env` (`nano .env`) dan masukkan key yang baru dibuat, ubah kredensial admin, serta sesuaikan port (misal `8181` jika port `8000` sudah terpakai):
```env
APP_NAME="Omina"
APP_SUBTITLE="OLT Monitoring Administration"
APP_PORT=8181

ENCRYPTION_KEY=<HASIL_GENERATE_ENCRYPTION_KEY>
APP_SECRET_KEY=<HASIL_GENERATE_APP_SECRET_KEY>

ADMIN_USERNAME=admin
ADMIN_PASSWORD=PasswordKuatAnda123

RX_POWER_WARNING=-25.0
RX_POWER_CRITICAL=-27.0
```

#### 3. Build & Jalankan Container
```bash
docker compose up -d --build
```

> **Catatan jika jaringan server tidak memiliki IPv6** (muncul error `dial tcp [2606:...]:443: network is unreachable`):
> ```bash
> sudo sysctl -w net.ipv6.conf.all.disable_ipv6=1
> sudo sysctl -w net.ipv6.conf.default.disable_ipv6=1
> DOCKER_BUILDKIT=0 docker compose up -d --build
> ```

#### 4. Buka Port di Firewall Ubuntu / aaPanel
Karena `docker-compose.yml` menggunakan `network_mode: host` (agar mudah menjangkau OLT lintas subnet / WireGuard VPN), pastikan port `APP_PORT` diizinkan di firewall:
```bash
sudo ufw allow 8181/tcp
sudo ss -tulpn | grep :8181
```
*(Jika menggunakan **aaPanel**, tambahkan juga rule port TCP `8181` di menu **Security → Firewall**.)*

#### 5. Akses Dashboard
Buka browser dan kunjungi:
```
http://<IP-SERVER-UBUNTU>:8181
```
Login menggunakan `ADMIN_USERNAME` dan `ADMIN_PASSWORD` yang Anda atur di `.env`.

---

### Opsi B: Instalasi Native Ubuntu (Tanpa Docker / `systemd`)

```bash
sudo apt update && sudo apt install -y snmp python3-venv python3-pip
git clone https://github.com/openminded/omina.git /opt/omina
cd /opt/omina
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Edit .env (isi ENCRYPTION_KEY, APP_SECRET_KEY, ADMIN_PASSWORD, APP_PORT)
uvicorn app.main:app --host 0.0.0.0 --port 8181
```

---

## Konfigurasi OLT HiOSO & Jaringan Multi-Site

### 1. Aktivasi SNMP di Web UI OLT HiOSO (HA7304 / HA7302)
1. Buka menu **SNMP Config → SNMP Global**, catat **Read Community** (default biasanya `SNMPREAD`) atau user SNMPv3 (`v3read`).
2. Buka menu **SNMP Config → SNMP Server**, lalu **wajib klik `Restart SNMP Server`** agar layanan `snmpd` di OLT aktif merespons permintaan SNMP.
3. **Rekomendasi Setting Stabil di Omina**:
   - Gunakan **SNMPv2c** (jika lewat LAN/WireGuard VPN) karena jauh lebih ringan di CPU OLT dibanding SNMPv3.
   - Atur **Interval Polling** ke **`180` – `300` detik** untuk OLT dengan 100+ ONU.

### 2. Monitoring OLT di Bawah MikroTik Cabang (IP Publik)
- **Cara Terbaik (WireGuard VPN)**: Hubungkan MikroTik cabang ke pusat/server Ubuntu via WireGuard, lalu tambah OLT menggunakan IP lokal/tunnel dengan SNMPv2c.
- **Cara Cepat (Port Forwarding DST-NAT)**: Di MikroTik cabang, forward port UDP unik (misal `16101` → `192.168.0.88:161`) dan **kunci `src-address` ke IP publik server Omina Anda**, plus tambahkan `srcnat masquerade` ke IP OLT:
  ```rsc
  /ip firewall nat add chain=dstnat protocol=udp dst-port=16101 src-address=<IP_PUBLIK_SERVER> action=dst-nat to-addresses=<IP_LOKAL_OLT> to-ports=161 comment="SNMP-OLT-Cabang"
  /ip firewall nat add chain=srcnat protocol=udp dst-address=<IP_LOKAL_OLT> dst-port=161 action=masquerade comment="SNAT-OLT-Cabang"
  ```
  Lalu di Omina masukkan `<IP_PUBLIK_MIKROTIK_CABANG>` dengan port `16101`.

### 3. Verifikasi & Penyesuaian OID (CLI Helper)
File mapping OID berada di [`config/hioso_oids.py`](config/hioso_oids.py) (sudah terverifikasi untuk enterprise HiOSO `1.3.6.1.4.1.25355`). Untuk menguji OID pada OLT baru / vendor lain, jalankan CLI helper:
```bash
docker compose exec -T hioso-monitor python scripts/test_snmp.py \
  --host 192.168.0.88 --version 2c --community SNMPREAD --oid 1.3.6.1.2.1.1.5.0 --get
```

---

## Cara Update Aplikasi

```bash
cd /opt/omina   # atau /www/wwwroot/omina
git fetch origin
git reset --hard origin/main
DOCKER_BUILDKIT=0 docker compose up -d --build
```
*(File `.env` dan folder `data/` yang berisi data OLT terenkripsi **tidak akan terhapus** saat update.)*

---

## Struktur Proyek

```text
omina/
├── app/
│   ├── auth.py                  # Autentikasi sesi berbasis signed cookie
│   ├── config.py                # Loader konfigurasi .env (Pydantic)
│   ├── main.py                  # FastAPI server, API CRUD, grouping & export
│   ├── poller/
│   │   ├── snmp_client.py       # Async wrapper net-snmp (v2c/v3, bulk fallback)
│   │   └── worker.py            # Background worker paralel antar-OLT & sequential per-OLT
│   ├── storage/
│   │   └── crypto_storage.py    # Modul JSON terenkripsi AES-256-GCM + atomic write + lock
│   └── templates/
│       ├── login.html           # Halaman login Omina
│       ├── dashboard.html       # Dashboard global, chart, region grouping & chassis OLT
│       └── olt_detail.html      # Detail OLT, ilustrasi port interaktif & riwayat status
├── config/
│   └── hioso_oids.py            # Mapping OID HiOSO modular & tuning polling
├── docs/
│   └── assets/                  # Aset gambar dokumentasi dashboard
├── mibs/                        # Folder opsional file MIB pabrikan
├── scripts/
│   └── test_snmp.py             # CLI helper untuk verifikasi snmpget/snmpwalk
├── Dockerfile
├── docker-compose.yml
├── requirements.txt
└── .env.example
```
