# SPK KIP-Kuliah Universitas Lembah Dempo (Metode FDSS 4-Dimensi)

[![Streamlit App](https://img.shields.io/badge/Streamlit-Community%20Cloud-FF4B4B?logo=streamlit&logoColor=white)](https://spk-fdss-kip-unived.streamlit.app)
[![Python 3.11](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white)](.python-version)

Aplikasi Sistem Pendukung Keputusan (SPK) seleksi penerima bantuan pendidikan **KIP-Kuliah** pada **Universitas Lembah Dempo** berbasis **Fuzzy Decision Support System (FDSS)** Mamdani 4-Dimensi, basis data **SQLite WAL**, dan antarmuka web **Streamlit Multi-Portal**.

- **Tautan Aplikasi Streamlit Cloud (Placeholder):** [https://uas-junizar-spk-fdss-kip-uniled.streamlit.app/](https://uas-junizar-spk-fdss-kip-uniled.streamlit.app/)
- **Pengembang:** `2431054` — **Muhammad Junizar** (Program Studi S1 Sistem Informasi — Mata Kuliah SPK MPP215205)

---

## Fitur 4 Portal Berbasis Peran

1. **Portal Publik & Transparansi Hasil:** Menampilkan KPI pendaftar, grafik distribusi keputusan FDSS, daftar SK penerima resmi, serta pencarian status berdasarkan `No_Pendaftaran` dengan **masking NIK otomatis** (mis. `1672****0001`).
2. **Portal Calon Pendaftar:** Registrasi akun mandiri, formulir profil ekonomi & hunian 15 kriteria (termasuk **Jarak Pusat Kota KM**), validasi input, dan evaluasi FDSS real-time tersimpan ke SQLite.
3. **Portal Operator Kemahasiswaan:** Verifikasi berkas & catatan lapangan, **Simulasi What-If Analysis** (menggeser ambang batas `fuzzy_membership` dan kuota secara real-time), import massal Excel dengan *cleaning* otomatis, serta ekspor nominasi ke tabel `calon_penerima`.
4. **Portal Administrator:** Editor visual bobot di `rules_config.json` dengan **auto-backup bertimestamp** ke `05_SISTEM_UPDATE_AMAN/backup_otomatis/`, tombol **Batch Re-Evaluation** berbasis deteksi hash konfigurasi, penerbitan SK ke tabel `penetapan_final`, serta unduhan cadangan `.json`, `.db`, dan `.xlsx`.

---

## Arsitektur 8 Tahap & Ringkasan Metodologi

1. **Tahap 1–2 (Lingkungan & Basis Pengetahuan):** Deteksi lingkungan lokal/Colab berbasis path relatif serta eksternalisasi bobot 15 kriteria dan parameter kurva di `rules_config.json`.
2. **Tahap 3 (Data Profiling & Cleaning):** Penghitungan `NaN`, pembersihan spasi/typo/koma desimal, normalisasi huruf, imputasi median untuk numerik, dan pengisian `'Tidak Diketahui'` pada kolom teks tanpa menghapus baris pendaftar.
3. **Tahap 4 (Mesin Pakar 15 Kriteria & FDSS 4-Dimensi):**
   - `hitung_skor_min_max(cfg)` dinamis tanpa konstanta *hardcoded*.
   - Kurva **Trapezoidal (`trapmf`)** dan **Triangular (`trimf`)** pada 4 dimensi (`C1` Administrasi & Desil DTSEN, `C2` Kerentanan Ekonomi Orang Tua, `C3` Kondisi Fisik Hunian & Sanitasi, `C4` Beban Tanggungan, Prestasi & Jarak Wilayah) + defuzzifikasi **Centroid** pada rentang `[0, 1]`.
   - Pemeringkatan adil *tie-breaking* `rank(ascending=False, method='min')` berbasis `Indeks_Fuzzy` lalu `Skor_Pakar`, dan status `'GUGUR ADMINISTRATIF'` bagi `Desil 5–10` (*Veto Rule*).
4. **Tahap 5–8 (Database WAL, Laporan, Web, & Safe-Update):** 5 tabel relasional + `audit_config_sync` dengan `PRAGMA journal_mode=WAL`, analisis sensitivitas 3 skenario menggunakan korelasi peringkat **Spearman ($\rho$)**, serta komparasi lintas metode **FDSS vs. SAW Klasik**.

---

## Struktur Folder Repositori

```text
SPK-FDSS-KIP-UNIVED/
├── .streamlit/
│   ├── config.toml                                         # Tema teal/oranye & konfigurasi server
│   └── secrets.toml.example                                # Templat PIN peran (tanpa nilai rahasia)
├── .gitignore
├── .python-version                                         # Versi Python target (3.11)
├── README.md
├── requirements.txt
├── app.py                                                  # Entry point aplikasi Streamlit 4 Portal
├── fdss_engine.py                                          # Modul inti cleaning, FDSS 4D, SAW, & SQLite WAL
├── rules_config.json                                       # Basis pengetahuan pakar & parameter kurva
├── data/                                                   # Dataset sintetis/dianonimkan & database seed
│   ├── data_kip_seed.db
│   ├── Data_Pendaftar_KIP_Unived.xlsx
│   ├── Hasil_Evaluasi_FDSS_Benchmark_80.xlsx
│   ├── Hasil_Evaluasi_FDSS_Pendaftar_Riil.xlsx
│   ├── Siswa_Pendaftar_Seleksi_Mandiri_PTS.xlsx            # Versi dianonimkan (aman untuk publikasi)
│   └── Siswa_Pendaftar_Seleksi_Mandiri_PTS_Cleaned.xlsx
├── 05_SISTEM_UPDATE_AMAN/                                  # Direktori auto-backup & skrip migrasi aman
│   ├── .gitkeep
│   ├── updater_sistem.py
│   └── backup_otomatis/.gitkeep
├── UAS_Capstone_FDSS_KIP_Unived_2431054_Muhammad_Junizar.ipynb
├── Laporan_Evaluasi_Rekomendasi_UAS.pdf
└── DEPLOY_CHECKLIST.md
```

---
