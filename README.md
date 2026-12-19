# HiOSO EPON Multi-OLT Monitoring Dashboard (Database-less)

Aplikasi web monitoring multi-OLT HiOSO EPON (HA7304, HA7308, dll.) yang ringan, modern, dan **tanpa database** (menyimpan konfigurasi, kredensial SNMPv2c/v3, dan snapshot ONU dalam file JSON terenkripsi **AES-256-GCM**).

## Fitur Utama
- **Database-less & Terenkripsi**: Semua data disimpan di `data/` menggunakan enkripsi AES-256-GCM dengan *atomic write* (`.tmp` -> `os.replace`) dan *file locking*.
- **Multi-OLT & Multi-Site**: Mendukung SNMPv2c dan SNMPv3 (`MD5`/`SHA`, `DES`/`AES`, `noAuthNoPriv`/`authNoPriv`/`authPriv`).
- **Async SNMP Poller**: Menggunakan `net-snmp` (`snmpbulkwalk`/`snmpget`) secara paralel agar satu OLT yang timeout tidak mengganggu OLT lain.
- **Dashboard Web Modern**: Dark/Light mode, ringkasan global, filter & pencarian cepat (OLT, PON, Status, MAC/Nama), deteksi redaman buruk, riwayat perubahan status (ring buffer), dan export CSV/JSON.

---

## 1. Setup Environment & Generate Encryption Key

Salin `.env.example` menjadi `.env`:
```bash
cp .env.example .env
```

Generate `ENCRYPTION_KEY` (32-byte base64) dan `APP_SECRET_KEY`:
```bash
python3 -c "import os, base64; print('ENCRYPTION_KEY=' + base64.urlsafe_b64encode(os.urandom(32)).decode())"
python3 -c "import secrets; print('APP_SECRET_KEY=' + secrets.token_hex(32))"
```
Masukkan kedua key tersebut ke dalam file `.env`, lalu ubah `ADMIN_USERNAME` dan `ADMIN_PASSWORD`.

---

## 2. Memasukkan File MIB HiOSO & Verifikasi OID

1. Letakkan file MIB resmi pabrikan HiOSO ke dalam folder `mibs/`.
2. Jalankan CLI helper `scripts/test_snmp.py` untuk menguji `snmpwalk` ke OLT Anda:
   ```bash
   # Contoh SNMPv2c
   python3 scripts/test_snmp.py --host 192.168.0.88 --version 2c --community SNMPREAD --oid 1.3.6.1.4.1.17409

   # Contoh SNMPv3
   python3 scripts/test_snmp.py --host 192.168.0.88 --version 3 --user v3read --auth-proto MD5 --auth-pass v3read2017 --priv-proto DES --priv-pass v3read2017 --oid 1.3.6.1.4.1.17409
   ```
3. Sesuaikan OID pada `config/hioso_oids.py` berdasarkan hasil `snmpwalk` dan file MIB Anda.

---

## 3. Menjalankan Aplikasi

### Opsi A: Docker Compose (Direkomendasikan)
```bash
docker compose up -d --build
```
*(Jika OLT berada di jaringan WireGuard/VPN pada host Ubuntu, uncomment `network_mode: host` di `docker-compose.yml`.)*

### Opsi B: Ubuntu Linux Langsung (systemd / PM2)
Pastikan `snmp` (`net-snmp`) terpasang:
```bash
sudo apt update && sudo apt install -y snmp python3-venv
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Buka browser dan akses `http://<IP-SERVER>:8000`.
"# omina" 
