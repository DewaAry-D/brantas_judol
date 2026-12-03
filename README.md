# Brantas Web Ilegal — Sistem Terdistribusi 4 Laptop (Hackathon IMPHNEN)

Pipeline otomatis 24 jam untuk menemukan, memverifikasi, dan melaporkan situs ilegal (**judol, pinjol ilegal, phishing, dan defacement**) menggunakan **4 laptop tim** yang terhubung ke **1 Cloud PostgreSQL pusat** dan **DeepSeek Uncensored**.

---

## 1. Arsitektur Ringkas

1. **Stage 1 (Discovery):**
   - `certstream.py` — Listener sertifikat SSL baru (CT Logs, khusus Laptop 1).
   - `dorker.py` — Pencarian berkala per `DORK_CATEGORY` (default gratis: `duckduckgo`, opsional `bing` / `searxng` / `serper`).
   - `snowball.py` — Crawler tautan keluar / link alternatif + *link-in-bio & redirect expander* (`heylink.me`, `linktr.ee`, `s.id`, dll.) dengan *locking* khusus `snowball_status` (`PENDING` → `PROCESSING` → `DONE`) untuk Laptop 2 & 3.
2. **Stage 2 (Normalizer & Dedup Gate):**
   - `normalizer.py` memvalidasi dan menormalisasi URL persis aturan panitia IMPHNEN sebelum disimpan dengan `INSERT ... ON CONFLICT (normalized_url) DO NOTHING`.
3. **Stage 3 (Verifier / Judge):**
   - `judge.py` mengambil batch secara atomik (`FOR UPDATE SKIP LOCKED`), menjalankan **Pre-Filter deterministik** (HTTP 404/410/5xx, timeout, *parked domain*, blokir *Internet Positif* / *TrustPositif*), lalu mengklasifikasikan konten via **DeepSeek Uncensored** (JSON ketat + `tenacity` backoff HTTP 429).
4. **Stage 4 (Hybrid Submit UI & Re-Check):**
   - `src/dashboard/app.py` (FastAPI) menyediakan UI **"Ambil & Copy 20 Link"** (`READY_TO_SUBMIT` → `CLAIMED` via `SKIP LOCKED`), **"Tandai Selesai (`SUBMITTED`)"**, **"Kembalikan ke Antrean"**, dan ekspor metrik *write-up*.
   - `recheck.py` mengecek ulang HTTP aktif + *Internet Positif* pada stok `READY_TO_SUBMIT` sebelum hari submit tanpa memanggil ulang API AI.

---

## 2. Setup Awal (Semua Laptop)

1. **Clone repositori:**
   ```bash
   git clone <url-repo-anda>
   cd brantas_judol
   ```
2. **Salin konfigurasi environment:**
   - Windows (PowerShell): `Copy-Item .env.example .env`
   - macOS / Linux / Git Bash: `cp .env.example .env`
3. **Isi file `.env` lokal masing-masing laptop:**
   - `DATABASE_URL`: Wajib URL **Connection Pooler (`-pooler`)** dari Neon DB / Supabase, dengan `DB_POOL_MIN=1` dan `DB_POOL_MAX=4`.
   - `DEEPSEEK_API_KEY`, `DEEPSEEK_BASE_URL`, `DEEPSEEK_MODEL`: Kredensial DeepSeek Uncensored (atau gateway *OpenAI-compatible* sementara).
   - `WORKER_ID` & `DORK_CATEGORY`: Sesuaikan dengan tabel peran laptop di bawah.
4. **Inisialisasi skema database (cukup 1x oleh Lead):**
   - Jalankan seluruh isi [`sql/init.sql`](sql/init.sql) di SQL Editor Neon DB / Supabase.

---

## 3. Mapping Peran 4 Laptop

| Laptop | `WORKER_ID` | `DORK_CATEGORY` | Worker yang Dijalankan |
| :--- | :--- | :--- | :--- |
| **Laptop 1** | `laptop-1` | `judol` | `certstream`, `dork`, `judge`, `dashboard` |
| **Laptop 2** | `laptop-2` | `pinjol` | `dork`, `judge`, `snowball`, `dashboard` |
| **Laptop 3** | `laptop-3` | `phishing` | `dork`, `judge`, `snowball`, `dashboard` |
| **Laptop 4** | `laptop-4` | `defacement` | `dork`, `judge`, `dashboard` |

> **Catatan:** `dashboard` aman dijalankan lokal di seluruh laptop (`http://localhost:8000`) tanpa bentrok antrean karena klaim 20 link memakai PostgreSQL `FOR UPDATE SKIP LOCKED`.

---

## 4. Menjalankan Sistem (Mode Hybrid: Opsi B atau Opsi A)

Seluruh anggota boleh memilih **Opsi B (Docker)** atau **Opsi A (Python `.venv` + PM2)** secara bebas di laptop masing-masing.

### Opsi B — Docker Compose (Disarankan untuk RAM 16 GB+)

Pastikan **Docker Desktop** sudah berjalan, lalu jalankan perintah sesuai laptop:

- **Laptop 1:**
  ```bash
  docker compose --profile certstream --profile dork --profile judge --profile dashboard up -d --build
  ```
- **Laptop 2 & 3:**
  ```bash
  docker compose --profile dork --profile judge --profile snowball --profile dashboard up -d --build
  ```
- **Laptop 4:**
  ```bash
  docker compose --profile dork --profile judge --profile dashboard up -d --build
  ```

**Monitoring & Kontrol Docker:**
```bash
docker compose ps
docker compose logs -f --tail=50
docker compose down
```

### Opsi A — Tanpa Docker (Python `.venv` + PM2, cocok untuk RAM 8 GB)

1. **Setup `.venv` (sekali saja per laptop):**
   ```powershell
   python -m venv .venv
   .venv\Scripts\Activate.ps1        # Windows PowerShell
   # source .venv/bin/activate       # macOS / Linux
   pip install -r requirements.txt
   ```
2. **Jalankan via PM2 (`npm install -g pm2`):**
   - **Laptop 1:** `pm2 start ecosystem.config.js --only certstream,dork,judge,dashboard`
   - **Laptop 2 & 3:** `pm2 start ecosystem.config.js --only dork,judge,snowball,dashboard`
   - **Laptop 4:** `pm2 start ecosystem.config.js --only dork,judge,dashboard`
3. **Monitoring & Kontrol PM2:**
   ```bash
   pm2 status
   pm2 logs --lines 50
   pm2 stop all
   ```

*(Alternatif tanpa PM2: buka terminal terpisah dengan `.venv` aktif lalu jalankan `python -m src.workers.certstream`, `python -m src.workers.dorker`, `python -m src.workers.snowball`, `python -m src.workers.judge`, dan `python -m src.dashboard.app`.)*

#### Langkah Setelah `git pull` (Update Kode — Opsi A)

> **Prasyarat 1x oleh Lead:** Pastikan [`sql/migration_perbaikan.sql`](sql/migration_perbaikan.sql) sudah dijalankan di SQL Editor Neon DB (dan opsional `python -m scripts.backfill_root_domain`) sebelum worker dijalankan kembali.

1. **Hentikan worker PM2 sementara:**
   ```powershell
   pm2 stop all
   ```
2. **Tarik update terbaru & perbarui dependency `.venv`:**
   ```powershell
   git pull
   .\.venv\Scripts\Activate.ps1        # Windows PowerShell
   # source .venv/bin/activate       # macOS / Linux
   pip install -r requirements.txt
   ```
3. **Verifikasi cepat modul baru (opsional):**
   ```powershell
   python -c "from src.normalizer import root_domain; print(root_domain('a.b.1222.buzz'))"
   ```
4. **Jalankan ulang worker PM2:**
   - Jika daftar proses PM2 sudah ada (termasuk multi-instance):
     ```powershell
     pm2 restart all --update-env
     ```
   - Atau start ulang dari `ecosystem.config.js` sesuai peran laptop (lihat langkah 2 di atas).
5. **Pantau status & log:**
   ```powershell
   pm2 status
   pm2 logs --lines 50
   ```
   Pastikan seluruh proses berstatus `online` dan log `judge` sudah menampilkan `type=... id=...` tanpa error `ModuleNotFoundError` / `UndefinedColumnError` (`snowball` wajar diam sementara hingga ada URL `operator` Indonesia baru dari `judge`).

---

## 5. Operasional Pra-Submit, Hari-H & Write-Up

- **Checklist Fisik 24 Jam:** Atur *Sleep Mode* = **Never** (saat *plugged in*), *Lid close action* = **Do nothing**, colok charger, jaga sirkulasi udara laptop, dan siapkan tethering HP cadangan.
- **Pre-Harvesting (3 – 4 Desember):** Jalankan pipeline untuk menabung 2.000 – 5.000+ URL berstatus `READY_TO_SUBMIT`.
- **Re-Check Live (4 Desember, 22.00 WIB — cukup dari 1 laptop):**
  - Mode `.venv`:
    ```bash
    python -m src.workers.recheck
    ```
  - Mode Docker:
    ```bash
    docker compose --profile judge run --rm judge python -m src.workers.recheck
    ```
- **Burst Submit (5 Desember, 00.00 WIB – 6 Desember, 00.00 WIB):**
  1. Buka Mini Dashboard lokal di **http://localhost:8000**.
  2. Isi nama petugas di pojok kanan atas, klik **Ambil & Copy 20 Link**.
  3. *Paste* ke form resmi **IMPHNEN**, cek pratinjau duplikat, submit (patuhi jeda 3 detik), lalu klik **Tandai Selesai (`SUBMITTED`)**.
- **Ekspor Data Write-Up (Top 3):**
  - Unduh ringkasan metrik otomatis lewat tombol **Export Write-Up (MD)** di dashboard (`http://localhost:8000/api/export/writeup?format=markdown` atau `?format=json`).
