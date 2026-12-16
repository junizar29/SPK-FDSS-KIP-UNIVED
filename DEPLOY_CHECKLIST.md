# Checklist Deployment GitHub & Streamlit Community Cloud

**Proyek:** SPK KIP-Kuliah Universitas Lembah Dempo (Metode FDSS 4-Dimensi)  
**Pengembang:** `2431054` — **Muhammad Junizar**  
**Tanggal Verifikasi:** 16 Desember 2026

---

## 1. Hasil Pengecekan Pra-Upload (Verifikasi Teknis)

| No | Item Pemeriksaan | Status | Bukti Singkat |
| :---: | :--- | :---: | :--- |
| 1 | Struktur folder lengkap & standar Streamlit Cloud | **LULUS** | Tersedia `.streamlit/config.toml`, `.streamlit/secrets.toml.example`, `.python-version` (`3.11`), `.gitignore`, `requirements.txt`, `app.py`, `fdss_engine.py`, `rules_config.json`, `data/`, `05_SISTEM_UPDATE_AMAN/.gitkeep`. |
| 2 | Semua path relatif (`pathlib.Path(__file__).parent`) | **LULUS** | Grep pada `.py`, `.json`, `.toml` tidak menemukan `C:\`, `/content/drive`, maupun `drive.mount` di kode aplikasi. |
| 3 | Kompatibilitas filesystem sementara Streamlit Cloud | **LULUS** | `ensure_database_ready()` di `fdss_engine.py` & `@st.cache_resource` di `app.py` otomatis membangun `data_kip_persisten.db` (80 record) dari `data/data_kip_seed.db` / `data/Data_Pendaftar_KIP_Unived.xlsx` saat DB lokal dihapus. |
| 4 | Caching & invalidasi cache Streamlit | **LULUS** | `@st.cache_resource` untuk bootstrap DB, `@st.cache_data` untuk config & query portal, serta `invalidate_app_caches()` dipanggil setelah simpan form, verifikasi, nominasi, import Excel, *Batch Re-Evaluation*, dan penerbitan SK. |
| 5 | `st.set_page_config` baris pertama Streamlit | **LULUS** | Dipanggil langsung pada baris 18 `app.py` sebelum elemen UI atau dekorator Streamlit lain. |
| 6 | Keamanan rahasia (`st.secrets` / env var) | **LULUS** | Zero *hardcoded password/PIN/API key*; membaca `PIN_ADMIN` & `PIN_OPERATOR` dari `st.secrets` / env var dengan pesan error ramah jika belum diset. |
| 7 | Audit privasi data pribadi (PII) di repo | **LULUS** | Data `Siswa_Pendaftar_Seleksi_Mandiri_PTS.xlsx` dalam repo telah dianonimkan (NIK, KK, NISN, HP, email, alamat, nama ortu, No. KIP sintetis), sedangkan data mentah asli hanya disimpan di `../backup/` di luar repo. Portal Publik tetap memasking NIK (`1672****0001`). |
| 8 | Kesesuaian `scikit-fuzzy` vs NumPy murni | **LULUS** | Uji paritas `HAS_SKFUZZY=True` vs `False` menghasilkan selisih `Indeks_Fuzzy` maksimum `0.0` (identik) dan peringkat 100% sama. |
| 9 | Ukuran file & kebersihan repo (`< 50 MB`) | **LULUS** | File terbesar `Laporan_Evaluasi_Rekomendasi_UAS.pdf` (`1.25 MB`); tidak ada `__pycache__`, `*.db-wal`, `*.db-shm`, maupun `secrets.toml`. |
| 10 | Eksekusi Notebook *Restart & Run All* | **LULUS** | `UAS_Capstone_FDSS_KIP_Unived_2431054_Muhammad_Junizar.ipynb` dieksekusi penuh (5/5 sel) dari folder repo tanpa error. |
| 11 | Uji `venv` bersih & `pip install -r requirements.txt` | **PARSIAL** | Pembuatan `venv` Python 3.11 (`venv_py311`) dan resolusi dependensi `requirements.txt` berhasil tanpa konflik; unduhan penuh paket `streamlit`/`plotly` dari `files.pythonhosted.org` mengalami `ReadTimeoutError` jaringan lokal sehingga simulasi 4 portal diuji melalui *mock harness* `test_cloud_app.py` (5/5 skenario portal & auto-seed DB lulus). |

---

## 2. Perintah Push GitHub (Jalankan Sendiri di Lokal)

Repositori lokal sudah diinisialisasi pada branch `main` dengan *initial commit*. Jalankan perintah berikut setelah Anda membuat repositori kosong di GitHub (ganti `<username>` dengan username GitHub Anda):

```bash
cd SPK-FDSS-KIP-UNIVED
git remote add origin https://github.com/<username>/SPK-FDSS-KIP-UNIVED.git
git branch -M main
git push -u origin main
```

---

## 3. Panduan Deploy ke Streamlit Community Cloud (Langkah Bernomor)

1. **Buat Repositori GitHub:** Login ke GitHub, klik **New repository** dengan nama `SPK-FDSS-KIP-UNIVED`. Pilih **Private** apabila Anda berencana mengunggah data operasional mahasiswa asli (Streamlit Cloud tetap bisa men-deploy repo *Private* setelah akun GitHub terhubung). Jangan centang *Add a README* karena proyek sudah memilikinya.
2. **Push Repositori Lokal ke GitHub:** Jalankan ketiga perintah `git remote add origin ...`, `git branch -M main`, dan `git push -u origin main` di atas dari direktori `SPK-FDSS-KIP-UNIVED`.
3. **Buka Streamlit Community Cloud:** Kunjungi [https://share.streamlit.io](https://share.streamlit.io), login dengan akun GitHub Anda, lalu klik **Create app** (atau **New app**).
4. **Konfigurasi Sumber Aplikasi:**
   - **Repository:** `<username>/SPK-FDSS-KIP-UNIVED`
   - **Branch:** `main`
   - **Main file path:** `app.py`
5. **Buka *Advanced settings*:**
   - Pilih **Python version:** `3.11` (sama dengan isi `.python-version`).
   - Pada kolom **Secrets**, tempel format dari `.streamlit/secrets.toml.example` dengan nilai PIN sebenarnya:
     ```toml
     PIN_ADMIN = "isi_pin_admin_kuat_anda"
     PIN_OPERATOR = "isi_pin_operator_kuat_anda"
     PIN_PENDAFTAR_DEFAULT = "isi_pin_default_pendaftar"
     ```
6. **Deploy & Uji 4 Portal:** Klik **Deploy!**, tunggu proses instalasi `requirements.txt` selesai, lalu uji seluruh 4 portal pada URL publik (`Portal Publik` + cek NIK termasking, `Portal Calon Pendaftar`, `Portal Operator` + *What-If Analysis*, dan `Portal Administrator` + *Batch Re-Evaluation* + unduh backup).
7. **Perbarui Tautan Final:** Salin URL publik hasil deploy (mis. `https://spk-fdss-kip-unived.streamlit.app`) ke `README.md` dan dokumen pengumpulan UAS/LMS.

---

## 4. Troubleshooting Deploy

- **`ModuleNotFoundError` saat build/startup:** Pastikan nama paket sudah tercantum di `requirements.txt` tanpa salah ketik (`scikit-fuzzy`, `openpyxl`, `plotly`, dll.) dan lakukan *Reboot app* setelah memperbarui `requirements.txt`.
- **Aplikasi crash saat startup:** Buka menu **Manage app** di pojok kanan bawah Streamlit Cloud → lihat tab **Logs**. Periksa apakah ada masalah versi Python (pastikan `3.11` di *Advanced settings*) atau kesalahan format TOML pada menu **Secrets**.
- **Database kembali ke kondisi awal setelah reboot:** Filesystem Streamlit Cloud bersifat sementara (*ephemeral*). Setiap kali container restart/reboot, `data_kip_persisten.db` otomatis dibuat ulang dari `data/data_kip_seed.db` / `data/Data_Pendaftar_KIP_Unived.xlsx`. Selalu unduh `rules_config.json`, `.db`, atau `.xlsx` dari tab **Audit Trail & Unduh Backup** di Portal Administrator sebelum mematikan/me-reboot aplikasi.
- **Cara Reboot App:** Buka dashboard `share.streamlit.io` atau klik **Manage app → ⋮ (menu) → Reboot app** apabila Anda baru saja mengubah **Secrets** atau melakukan push pembaruan kode ke GitHub.
