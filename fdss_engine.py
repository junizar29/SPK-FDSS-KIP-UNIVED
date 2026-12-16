"""Modul inti mesin pakar & inferensi Fuzzy Decision Support System (FDSS) KIP Kuliah.

Menyediakan:
- Pemuatan dan hashing konfigurasi ``rules_config.json`` untuk deteksi perubahan.
- Data profiling & cleaning otomatis tanpa menghapus baris pendaftar.
- Kalkulasi batas dinamis ``hitung_skor_min_max(cfg)`` dan ``hitung_batas_dimensi(cfg)``.
- Mesin sistem pakar 15 kriteria (termasuk Kriteria ke-15 Jarak Pusat Kota KM).
- Mesin inferensi fuzzy Mamdani 4 dimensi (C1-C4) dengan ``trapmf``/``trimf`` & defuzzifikasi Centroid.
- Pemeringkatan tie-breaking ``rank(ascending=False, method='min')`` dan pembanding SAW klasik.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import re
import shutil
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple, Union

import numpy as np
import pandas as pd

try:
    import skfuzzy as fuzz  # type: ignore
    HAS_SKFUZZY = True
except ImportError:
    fuzz = None
    HAS_SKFUZZY = False


# ==============================================================================
# UTILITAS FUNGSI KEANGGOTAAN & DEFUZZIFIKASI (SCIKIT-FUZZY / NUMPY FALLBACK)
# ==============================================================================
def _trapmf(x: np.ndarray, abcd: List[float]) -> np.ndarray:
    """Hitung derajat keanggotaan kurva trapesium pada domain x."""
    if HAS_SKFUZZY:
        return fuzz.trapmf(x, abcd)
    a, b, c, d = [float(v) for v in abcd]
    y = np.zeros_like(x, dtype=float)
    if b > a:
        idx = (x >= a) & (x < b)
        y[idx] = (x[idx] - a) / (b - a)
    idx_top = (x >= b) & (x <= c)
    y[idx_top] = 1.0
    if d > c:
        idx = (x > c) & (x <= d)
        y[idx] = (d - x[idx]) / (d - c)
    return np.clip(y, 0.0, 1.0)


def _trimf(x: np.ndarray, abc: List[float]) -> np.ndarray:
    """Hitung derajat keanggotaan kurva segitiga pada domain x."""
    if HAS_SKFUZZY:
        return fuzz.trimf(x, abc)
    a, b, c = [float(v) for v in abc]
    y = np.zeros_like(x, dtype=float)
    if b > a:
        idx = (x >= a) & (x <= b)
        y[idx] = (x[idx] - a) / (b - a)
    if c > b:
        idx = (x > b) & (x <= c)
        y[idx] = (c - x[idx]) / (c - b)
    y[x == b] = 1.0
    return np.clip(y, 0.0, 1.0)


def _eval_mf_point(val: float, mf_spec: Dict[str, Any]) -> float:
    """Evaluasi derajat keanggotaan satu nilai skalar terhadap spesifikasi MF."""
    mf_type = mf_spec["type"].lower()
    params = mf_spec["params"]
    arr = np.array([float(val)], dtype=float)
    if mf_type == "trapmf":
        return float(_trapmf(arr, params)[0])
    elif mf_type == "trimf":
        return float(_trimf(arr, params)[0])
    raise ValueError(f"Tipe fungsi keanggotaan tidak dikenal: {mf_type}")


def _eval_mf_array(universe: np.ndarray, mf_spec: Dict[str, Any]) -> np.ndarray:
    """Evaluasi fungsi keanggotaan di seluruh diskretisasi semesta pembicaraan."""
    mf_type = mf_spec["type"].lower()
    params = mf_spec["params"]
    if mf_type == "trapmf":
        return _trapmf(universe, params)
    elif mf_type == "trimf":
        return _trimf(universe, params)
    raise ValueError(f"Tipe fungsi keanggotaan tidak dikenal: {mf_type}")


def _defuzz_centroid(universe: np.ndarray, aggregated: np.ndarray) -> float:
    """Defuzzifikasi metode Centroid (Center of Area) pada rentang semesta."""
    total = float(np.sum(aggregated))
    if total <= 1e-12:
        return 0.0
    if HAS_SKFUZZY:
        return float(fuzz.defuzz(universe, aggregated, "centroid"))
    # Implementasi integral trapesium kontinu (identik dengan skfuzzy.defuzz centroid)
    dx = np.diff(universe)
    y0 = aggregated[:-1]
    y1 = aggregated[1:]
    x0 = universe[:-1]
    x1 = universe[1:]
    area = 0.5 * dx * (y0 + y1)
    moment = (dx / 6.0) * (x0 * (2.0 * y0 + y1) + x1 * (y0 + 2.0 * y1))
    total_area = float(np.sum(area))
    if total_area <= 1e-12:
        return 0.0
    return float(np.sum(moment) / total_area)


# ==============================================================================
# KONFIGURASI DINAMIS & HASH AUDIT TRAIL
# ==============================================================================
def load_rules(config_path: str = "rules_config.json") -> Dict[str, Any]:
    """Muat basis pengetahuan aturan pakar & parameter fuzzy dari file JSON."""
    with open(config_path, "r", encoding="utf-8") as f:
        return json.load(f)


def compute_config_hash(cfg: Dict[str, Any]) -> str:
    """Hitung hash SHA-256 deterministik dari dictionary konfigurasi."""
    canonical = json.dumps(cfg, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def get_config_file_hash(config_path: str = "rules_config.json") -> str:
    """Hitung hash SHA-256 langsung dari isi file rules_config.json."""
    with open(config_path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def hitung_batas_dimensi(cfg: Dict[str, Any]) -> Tuple[Dict[str, Tuple[float, float]], float, float]:
    """Hitung batas (min, max) dinamis untuk setiap dimensi C1-C4 serta SKOR_MIN dan SKOR_MAX.

    Semua bobot khusus, prioritas umum, pengali kriteria, dan pemetaan dimensi
    dibaca langsung dari ``cfg`` tanpa konstanta hardcoded.
    """
    bk = cfg["bobot_khusus"]
    bu = cfg["bobot_prioritas_umum"]
    mult = cfg.get("bobot_kriteria", {})
    schema = cfg.get("kriteria_schema", {})
    dim_cfg = cfg.get("dimensi_fuzzy", {})

    def _kriteria_minmax(key: str) -> Tuple[float, float]:
        spec = schema.get(key, {})
        jenis = spec.get("jenis", "umum")
        if jenis == "khusus":
            return float(spec.get("min_val", 0.0)), float(bk.get(key, 0.0))
        if jenis == "desil":
            desil_vals = [float(v) for v in bk.get("desil", {}).values()]
            return float(spec.get("min_val", 0.0)), (max(desil_vals) if desil_vals else 0.0)
        w = float(mult.get(key, 1.0))
        min_lvl = spec.get("min_level", "P6")
        max_lvl = spec.get("max_level", "P1")
        return float(bu[min_lvl]) * w, float(bu[max_lvl]) * w

    dim_bounds: Dict[str, Tuple[float, float]] = {}
    total_min = 0.0
    total_max = 0.0

    for dim_key, dim_info in dim_cfg.items():
        d_min = 0.0
        d_max = 0.0
        for crit_key in dim_info.get("kriteria", []):
            c_min, c_max = _kriteria_minmax(crit_key)
            d_min += c_min
            d_max += c_max
        dim_bounds[dim_key] = (round(d_min, 4), round(d_max, 4))
        total_min += d_min
        total_max += d_max

    return dim_bounds, round(total_min, 4), round(total_max, 4)


def hitung_skor_min_max(cfg: Dict[str, Any]) -> Tuple[float, float]:
    """Kembalikan (SKOR_MIN, SKOR_MAX) dinamis berdasarkan struktur rules_config.json."""
    _, skor_min, skor_max = hitung_batas_dimensi(cfg)
    return skor_min, skor_max


# ==============================================================================
# DATA PROFILING & CLEANING OTOMATIS (SEBELUM TAHAP 4)
# ==============================================================================
_TYPO_REPLACEMENTS = [
    (re.compile(r"\bprovensi\b", re.IGNORECASE), "Provinsi"),
    (re.compile(r"\bsumatra\s+selatan\b", re.IGNORECASE), "Sumatera Selatan"),
    (re.compile(r"\bmekup\b", re.IGNORECASE), "Make Up"),
    (re.compile(r"\b0\s*m2\b", re.IGNORECASE), "0 M2"),
    (re.compile(r"\bpagaralam\b", re.IGNORECASE), "Pagar Alam"),
]

_ID_EMAIL_COLUMNS = {
    "No", "No. Pendaftaran", "No_Pendaftaran", "KAP", "NIK",
    "No. Kartu Keluarga", "NIK Kepala Keluarga", "NISN", "No. KIP",
    "No. KKS", "No. Handphone", "Alamat Email", "Tanggal Daftar", "Tanggal Lahir"
}

_CASE_TITLE_COLUMNS = {
    "Kab/Kota Sekolah", "Provinsi Sekolah", "Tempat Lahir",
    "Aktif DTSEN", "Status Ayah", "Status Ibu", "Kepemilikan Rumah"
}


def _parse_jarak_km(val: Any) -> float:
    """Konversi nilai Jarak Pusat Kota (KM) termasuk koma desimal ('0,2', '5,3') ke float."""
    if pd.isna(val):
        return np.nan
    s = str(val).strip()
    if s in ("", "-", "nan", "None", "Tidak Diketahui"):
        return np.nan
    s = re.sub(r"\s*km\s*", "", s, flags=re.IGNORECASE)
    s = s.replace(",", ".")
    match = re.search(r"-?\d+(?:\.\d+)?", s)
    if not match:
        return np.nan
    num = float(match.group())
    return max(0.0, num)


def profile_and_clean_dataset(df: pd.DataFrame) -> Tuple[pd.DataFrame, Dict[str, Any]]:
    """Lakukan data profiling dan pembersihan otomatis tanpa menghapus baris pendaftar.

    Langkah:
    1. Hitung jumlah sel NaN per kolom sebelum pembersihan.
    2. Strip spasi berlebih, rapikan spasi ganda, normalisasi huruf, dan perbaiki typo umum.
    3. Konversi kolom numerik (``Jarak Pusat Kota (KM)``, ``Tahun Perolehan``) serta imputasi median.
    4. Isi seluruh sel NaN pada kolom teks dengan ``'Tidak Diketahui'`` tanpa drop baris.
    5. Kembalikan DataFrame bersih dan laporan audit sebelum/sesudah.
    """
    df_clean = df.copy()
    rows_before = len(df_clean)
    nan_before = {col: int(df_clean[col].isna().sum()) for col in df_clean.columns}
    total_nan_before = int(sum(nan_before.values()))

    typo_fix_counts: Dict[str, int] = {}
    whitespace_fixed = 0
    case_normalized = 0
    numeric_imputations: List[Dict[str, Any]] = []

    # 1. Pembersihan dan normalisasi kolom teks
    for col in df_clean.columns:
        if col in ("Jarak Pusat Kota (KM)", "Tahun Perolehan", "No", "KAP", "No. Handphone"):
            continue
        if pd.api.types.is_datetime64_any_dtype(df_clean[col]):
            continue
        if df_clean[col].dtype == object or pd.api.types.is_string_dtype(df_clean[col]):
            new_vals = []
            for raw in df_clean[col].tolist():
                if pd.isna(raw):
                    new_vals.append(np.nan)
                    continue
                s_orig = str(raw)
                s = re.sub(r"\s+", " ", s_orig.strip())
                if s != s_orig:
                    whitespace_fixed += 1

                for pat, repl in _TYPO_REPLACEMENTS:
                    s_new, n_sub = pat.subn(repl, s)
                    if n_sub > 0:
                        typo_fix_counts[pat.pattern] = typo_fix_counts.get(pat.pattern, 0) + n_sub
                        s = s_new

                if col in _CASE_TITLE_COLUMNS and s not in ("-", "Tidak Diketahui"):
                    s_norm = s.title()
                    if s_norm != s:
                        case_normalized += 1
                    s = s_norm
                elif col in ("Pekerjaan Ayah", "Pekerjaan Ibu") and s.isupper():
                    s_norm = s.title()
                    if s_norm != s:
                        case_normalized += 1
                    s = s_norm
                elif col in ("No. KIP", "No. KKS") and s not in ("-", "Tidak Diketahui"):
                    s = s.upper()

                if s == "":
                    new_vals.append(np.nan)
                else:
                    new_vals.append(s)
            df_clean[col] = new_vals

    # 2. Penanganan kolom numerik dengan imputasi median (tahan outlier)
    if "Jarak Pusat Kota (KM)" in df_clean.columns:
        parsed = df_clean["Jarak Pusat Kota (KM)"].apply(_parse_jarak_km)
        n_miss = int(parsed.isna().sum())
        med_val = float(parsed.median()) if parsed.notna().any() else 10.0
        if n_miss > 0:
            parsed = parsed.fillna(med_val)
        df_clean["Jarak Pusat Kota (KM)"] = parsed.round(2)
        numeric_imputations.append({
            "kolom": "Jarak Pusat Kota (KM)",
            "strategi": "median",
            "nilai_imputasi": round(med_val, 2),
            "jumlah_diisi": n_miss
        })

    if "Tahun Perolehan" in df_clean.columns:
        parsed_thn = pd.to_numeric(df_clean["Tahun Perolehan"], errors="coerce")
        n_miss_thn = int(parsed_thn.isna().sum())
        if n_miss_thn > 0:
            med_thn = float(parsed_thn.median()) if parsed_thn.notna().any() else 2010.0
            parsed_thn = parsed_thn.fillna(med_thn)
            numeric_imputations.append({
                "kolom": "Tahun Perolehan",
                "strategi": "median",
                "nilai_imputasi": round(med_thn, 0),
                "jumlah_diisi": n_miss_thn
            })
        df_clean["Tahun Perolehan"] = parsed_thn.astype("Int64")

    # 3. Pengisian NaN kolom teks dengan 'Tidak Diketahui' (tanpa menghapus baris)
    for col in df_clean.columns:
        if pd.api.types.is_numeric_dtype(df_clean[col]) or pd.api.types.is_datetime64_any_dtype(df_clean[col]):
            continue
        if df_clean[col].isna().any():
            df_clean[col] = df_clean[col].fillna("Tidak Diketahui")

    # 4. Sinkronisasi alias No_Pendaftaran jika hanya tersedia 'No. Pendaftaran'
    if "No_Pendaftaran" not in df_clean.columns and "No. Pendaftaran" in df_clean.columns:
        df_clean["No_Pendaftaran"] = df_clean["No. Pendaftaran"].astype(str)

    nan_after = {col: int(df_clean[col].isna().sum()) for col in df_clean.columns}
    total_nan_after = int(sum(nan_after.values()))
    rows_after = len(df_clean)

    audit_report = {
        "rows_before": rows_before,
        "rows_after": rows_after,
        "nan_before": nan_before,
        "nan_after": nan_after,
        "total_nan_before": total_nan_before,
        "total_nan_after": total_nan_after,
        "whitespace_fixed": whitespace_fixed,
        "case_normalized": case_normalized,
        "typo_fix_counts": typo_fix_counts,
        "numeric_imputations": numeric_imputations,
    }
    return df_clean, audit_report


# ==============================================================================
# MESIN PAKAR 15 KRITERIA & INFERENSI FUZZY 4 DIMENSI (MAMDANI + CENTROID)
# ==============================================================================
def _kasta_pekerjaan(teks: Any, bu: Dict[str, float], is_ibu: bool = False) -> float:
    t = str(teks).lower().strip()
    if any(k in t for k in ["belum", "tidak bekerja"]):
        return float(bu["P1"])
    if is_ibu and "ibu rumah tangga" in t:
        return float(bu["P1"])
    if any(k in t for k in ["buruh", "harian lepas", "pembantu"]):
        return float(bu["P2"])
    if any(k in t for k in [
        "tukang", "tabib", "paraji", "mekanik", "sopir", "pandai besi",
        "penata", "seniman", "ustadz", "mubaligh"
    ]):
        return float(bu["P3"])
    if any(k in t for k in [
        "perdagangan", "pedagang", "petani", "pekebun", "peternak",
        "nelayan", "perikanan", "industri", "konstruksi", "transportasi"
    ]):
        return float(bu["P4"])
    if any(k in t for k in [
        "guru", "perawat", "bidan", "karyawan", "swasta", "honorer",
        "tata usaha", "operator", "wartawan", "pensiunan", "peg."
    ]):
        return float(bu["P5"])
    return float(bu["P6"])


def _kasta_penghasilan(teks: Any, bu: Dict[str, float]) -> float:
    t = str(teks).lower().strip()
    if "tidak berpenghasilan" in t:
        return float(bu["P1"])
    nums = [int(n) for n in re.findall(r"\d+", t.replace(".", ""))]
    if "<" in t or "kurang" in t:
        return float(bu["P2"])
    if ">" in t:
        return float(bu["P5"])
    if nums:
        upper = max(nums)
        if upper == 0:
            return float(bu["P1"])
        if upper <= 1_000_000:
            return float(bu["P2"])
        if upper <= 2_500_000:
            return float(bu["P3"])
        if upper <= 4_000_000:
            return float(bu["P4"])
        return float(bu["P5"])
    return float(bu["P5"])


def _kasta_jarak_kota(val: Any, cfg: Dict[str, Any]) -> Tuple[float, float]:
    """Klasifikasikan Jarak Pusat Kota (KM) tanpa celah batas desimal."""
    bu = cfg["bobot_prioritas_umum"]
    d = _parse_jarak_km(val)
    if np.isnan(d):
        d = 0.0
    rules = cfg.get("kriteria_jarak_kota", {}).get("aturan_interval", [])
    if rules:
        for rule in rules:
            min_inc = rule.get("min_inclusive")
            min_exc = rule.get("min_exclusive")
            max_inc = rule.get("max_inclusive")
            max_exc = rule.get("max_exclusive")
            ok_low = True
            if min_inc is not None:
                ok_low = ok_low and (d >= float(min_inc))
            if min_exc is not None:
                ok_low = ok_low and (d > float(min_exc))
            ok_high = True
            if max_inc is not None:
                ok_high = ok_high and (d <= float(max_inc))
            if max_exc is not None:
                ok_high = ok_high and (d < float(max_exc))
            if ok_low and ok_high:
                return float(bu[rule["prioritas"]]), d
    # Fallback kontinu jika aturan tidak didefinisikan
    if d > 30.0:
        return float(bu["P1"]), d
    if d > 20.0:
        return float(bu["P2"]), d
    if d > 10.0:
        return float(bu["P3"]), d
    if d >= 5.0:
        return float(bu["P4"]), d
    return float(bu["P5"]), d


def hitung_skor_kriteria_15(row: Any, cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Hitung poin pakar 15 kriteria (17 komponen terukur) + status Veto Rule."""
    bk = cfg["bobot_khusus"]
    bu = cfg["bobot_prioritas_umum"]
    mult = cfg.get("bobot_kriteria", {})

    gagal_mutlak = False
    alasan_gugur: List[str] = []
    komponen: Dict[str, float] = {}

    # 1. Aktif DTSEN
    t_dtsen = str(row.get("Aktif DTSEN", "")).lower().strip()
    if "aktif" in t_dtsen and "tidak" not in t_dtsen:
        komponen["aktif_dtsen"] = float(bk["aktif_dtsen"])
    else:
        komponen["aktif_dtsen"] = 0.0

    # 2. Desil DTSEN (1..4 mendapat bobot, 5..10 gugur mutlak)
    match_desil = re.search(r"\d+", str(row.get("Desil DTSEN", "")))
    if match_desil:
        d_val = int(match_desil.group())
        if str(d_val) in bk["desil"]:
            komponen["desil_dtsen"] = float(bk["desil"][str(d_val)])
        elif d_val >= 5:
            gagal_mutlak = True
            alasan_gugur.append(
                f"Terdeteksi pada Desil {d_val} (Aturan: Desil 5-10 Tidak Memenuhi Syarat)"
            )
            komponen["desil_dtsen"] = 0.0
        else:
            komponen["desil_dtsen"] = 0.0
    else:
        komponen["desil_dtsen"] = 0.0

    # 3. No. KIP & 4. No. KKS
    empty_tokens = {"-", "", "0", "nan", "none", "tidak diketahui", "tidak ada"}
    t_kip = str(row.get("No. KIP", "")).strip()
    komponen["no_kip"] = float(bk["no_kip"]) if t_kip.lower() not in empty_tokens else 0.0

    t_kks = str(row.get("No. KKS", "")).strip()
    komponen["no_kks"] = float(bk["no_kks"]) if t_kks.lower() not in empty_tokens else 0.0

    # 5. Pekerjaan Ayah & Ibu
    komponen["pekerjaan_ayah"] = _kasta_pekerjaan(row.get("Pekerjaan Ayah", ""), bu, False) * float(mult.get("pekerjaan_ayah", 1.0))
    komponen["pekerjaan_ibu"] = _kasta_pekerjaan(row.get("Pekerjaan Ibu", ""), bu, True) * float(mult.get("pekerjaan_ibu", 1.0))

    # 6. Penghasilan Ayah & Ibu
    komponen["penghasilan_ayah"] = _kasta_penghasilan(row.get("Penghasilan Ayah", ""), bu) * float(mult.get("penghasilan_ayah", 1.0))
    komponen["penghasilan_ibu"] = _kasta_penghasilan(row.get("Penghasilan Ibu", ""), bu) * float(mult.get("penghasilan_ibu", 1.0))

    # 7. Kepemilikan Rumah
    t_rumah = str(row.get("Kepemilikan Rumah", "")).lower().strip()
    if "bebas sewa" in t_rumah or "menumpang" in t_rumah:
        p_rumah = bu["P1"]
    elif "kontrak" in t_rumah or "sewa" in t_rumah:
        p_rumah = bu["P2"]
    elif "milik sendiri" in t_rumah or t_rumah == "sendiri":
        p_rumah = bu["P3"]
    else:
        p_rumah = bu["P4"]
    komponen["kepemilikan_rumah"] = float(p_rumah) * float(mult.get("kepemilikan_rumah", 1.0))

    # 8. Sumber Listrik
    t_listrik = str(row.get("Sumber Listrik", "")).lower().strip()
    if "tidak ada" in t_listrik:
        p_listrik = bu["P1"]
    elif "menumpang" in t_listrik:
        p_listrik = bu["P2"]
    elif "genset" in t_listrik or "mandiri" in t_listrik:
        p_listrik = bu["P3"]
    else:
        p_listrik = bu["P4"]
    komponen["sumber_listrik"] = float(p_listrik) * float(mult.get("sumber_listrik", 1.0))

    # 9. Luas Tanah (kompatibel format Excel asli & simulasi)
    t_tanah = str(row.get("Luas Tanah", "")).lower().strip()
    if "tidak memiliki" in t_tanah or "0 m2" in t_tanah:
        p_tanah = bu["P1"]
    elif any(k in t_tanah for k in ["< 25", "<25", "25-50", "25 - 50", "< 50", "<50", "sempit", "padat"]):
        p_tanah = bu["P2"]
    elif any(k in t_tanah for k in ["50-99", "50 - 99", "50-100", "50 - 100", "sederhana"]):
        p_tanah = bu["P3"]
    elif any(k in t_tanah for k in ["100 - 200", "100-200", "101-200", "101 - 200", "menengah"]):
        p_tanah = bu["P4"]
    else:
        p_tanah = bu["P5"]
    komponen["luas_tanah"] = float(p_tanah) * float(mult.get("luas_tanah", 1.0))

    # 10. Luas / Sumber Bangunan
    col_b = "Luas Bangunan" if "Luas Bangunan" in row else "Sumber Bangunan"
    t_bangunan = str(row.get(col_b, "")).lower().strip()
    if any(k in t_bangunan for k in ["< 21", "<21", "< 25", "<25", "sangat sempit", "darurat"]):
        p_bangunan = bu["P1"]
    elif any(k in t_bangunan for k in ["21 - 36", "21-36", "25-50", "25 - 50", "kecil"]):
        p_bangunan = bu["P2"]
    elif any(k in t_bangunan for k in ["37-60", "37 - 60", "50-99", "50 - 99", "sederhana"]):
        p_bangunan = bu["P3"]
    elif any(k in t_bangunan for k in ["61-100", "61 - 100", "100 - 200", "100-200", "menengah"]):
        p_bangunan = bu["P4"]
    else:
        p_bangunan = bu["P5"]
    komponen["luas_bangunan"] = float(p_bangunan) * float(mult.get("luas_bangunan", 1.0))

    # 11. Sumber Air
    t_air = str(row.get("Sumber Air", "")).lower().strip()
    if any(w in t_air for w in ["mata air", "sungai", "danau", "waduk", "hujan"]):
        p_air = bu["P1"]
    elif "sumur gali" in t_air or "terlindung" in t_air or t_air == "sumur":
        p_air = bu["P2"]
    elif any(w in t_air for w in ["bor", "pompa", "isi ulang"]):
        p_air = bu["P3"]
    else:
        p_air = bu["P4"]
    komponen["sumber_air"] = float(p_air) * float(mult.get("sumber_air", 1.0))

    # 12. MCK
    t_mck = str(row.get("MCK", "")).lower().strip()
    if "berbagi" in t_mck:
        p_mck = bu["P1"]
    elif "diluar" in t_mck or "di luar" in t_mck:
        p_mck = bu["P2"]
    else:
        p_mck = bu["P3"]
    komponen["mck"] = float(p_mck) * float(mult.get("mck", 1.0))

    # 13. Prestasi Siswa
    t_prestasi = str(row.get("Prestasi Siswa", "")).lower().strip()
    if "nasional" in t_prestasi or "internasional" in t_prestasi:
        p_prestasi = bu["P1"]
    elif "provinsi" in t_prestasi or "provensi" in t_prestasi:
        p_prestasi = bu["P2"]
    elif "kabupaten" in t_prestasi or "kota" in t_prestasi:
        p_prestasi = bu["P3"]
    elif "sekolah" in t_prestasi:
        p_prestasi = bu["P4"]
    else:
        p_prestasi = bu["P5"]
    komponen["prestasi_siswa"] = float(p_prestasi) * float(mult.get("prestasi_siswa", 1.0))

    # 14. Jumlah Tanggungan
    t_tang = str(row.get("Jumlah Tanggungan", "")).lower().strip()
    m_tang = re.search(r"\d+", t_tang)
    if ">6" in t_tang:
        p_tang = bu["P1"]
    elif m_tang:
        n_tang = int(m_tang.group())
        if n_tang >= 6:
            p_tang = bu["P1"]
        elif n_tang == 5:
            p_tang = bu["P2"]
        elif n_tang == 4:
            p_tang = bu["P3"]
        elif n_tang == 3:
            p_tang = bu["P4"]
        elif n_tang == 2:
            p_tang = bu["P5"]
        else:
            p_tang = bu["P6"]
    else:
        p_tang = bu["P6"]
    komponen["jumlah_tanggungan"] = float(p_tang) * float(mult.get("jumlah_tanggungan", 1.0))

    # 15. Jarak Pusat Kota (KM)
    p_jarak, jarak_km = _kasta_jarak_kota(row.get("Jarak Pusat Kota (KM)", 0.0), cfg)
    komponen["jarak_pusat_kota"] = float(p_jarak) * float(mult.get("jarak_pusat_kota", 1.0))

    # Agregasi per dimensi C1-C4 sesuai pemetaan rules_config.json
    dim_cfg = cfg["dimensi_fuzzy"]
    dim_scores: Dict[str, float] = {}
    for d_key, d_info in dim_cfg.items():
        dim_scores[d_key] = round(sum(komponen.get(k, 0.0) for k in d_info["kriteria"]), 4)

    skor_total = round(sum(komponen.values()), 4)

    # Ringkasan detail untuk tampilan portal dan audit JSON
    detail = {
        "Aktif DTSEN": komponen["aktif_dtsen"],
        "Desil DTSEN": komponen["desil_dtsen"],
        "No. KIP": komponen["no_kip"],
        "No. KKS": komponen["no_kks"],
        "Pekerjaan Ortu": komponen["pekerjaan_ayah"] + komponen["pekerjaan_ibu"],
        "Penghasilan Ortu": komponen["penghasilan_ayah"] + komponen["penghasilan_ibu"],
        "Rumah & Sanitasi": dim_scores.get("C3", 0.0),
        "Prestasi & Tanggungan": komponen["prestasi_siswa"] + komponen["jumlah_tanggungan"],
        "Jarak Pusat Kota": komponen["jarak_pusat_kota"],
        "Jarak_KM_Parsed": jarak_km,
        "Dimensi_Fuzzy": dim_scores,
        "Komponen_15": komponen,
    }

    return {
        "skor_total": skor_total,
        "gagal_mutlak": gagal_mutlak,
        "alasan_gugur": alasan_gugur,
        "dim_scores": dim_scores,
        "komponen": komponen,
        "detail": detail,
    }


def fuzzy_inference_4d(
    dim_scores: Dict[str, float],
    dim_bounds: Dict[str, Tuple[float, float]],
    cfg: Dict[str, Any],
) -> Tuple[float, Dict[str, float], Dict[str, Dict[str, float]]]:
    """Jalankan inferensi fuzzy Mamdani 4 dimensi (C1-C4) dengan defuzzifikasi Centroid.

    Mengembalikan:
        (indeks_fuzzy [0..1], nilai_normalisasi_dimensi [0..100], derajat_keanggotaan_dimensi)
    """
    mf_cfg = cfg["fuzzy_mf_params"]
    input_terms = mf_cfg["input_terms"]
    output_terms = mf_cfg["output_terms"]
    term_levels = mf_cfg["term_levels"]

    u_min, u_max, u_step = mf_cfg["universe_output"]
    y_universe = np.arange(u_min, u_max + u_step * 0.5, u_step, dtype=float)

    # Pre-evaluasi kurva output
    out_mfs = {name: _eval_mf_array(y_universe, spec) for name, spec in output_terms.items()}

    # 1. Fuzzifikasi 4 dimensi C1..C4
    dim_keys = ["C1", "C2", "C3", "C4"]
    x_norm: Dict[str, float] = {}
    fuzz_degrees: Dict[str, Dict[str, float]] = {}
    dim_spans: Dict[str, float] = {}

    for dk in dim_keys:
        s_min, s_max = dim_bounds[dk]
        span = max(s_max - s_min, 1e-9)
        dim_spans[dk] = span
        x_val = float(np.clip(((dim_scores.get(dk, s_min) - s_min) / span) * 100.0, 0.0, 100.0))
        x_norm[dk] = round(x_val, 2)
        fuzz_degrees[dk] = {
            t_name: _eval_mf_point(x_val, t_spec)
            for t_name, t_spec in input_terms.items()
        }

    # Bobot relatif tiap dimensi berbasis rentang dinamis pada rules_config.json
    total_span = sum(dim_spans.values())
    w_dim = {dk: dim_spans[dk] / total_span for dk in dim_keys}

    # 2. Evaluasi 3^4 = 81 aturan Mamdani & implikasi ke himpunan output
    term_names = list(input_terms.keys())
    aggregated = np.zeros_like(y_universe, dtype=float)

    # Batas zona keluaran untuk memetakan indeks aturan berbobot z_r ke himpunan linguistik output
    # Menggunakan interpolasi linier lembut antar himpunan output bersebelahan agar kurva mulus
    anchors = [0.0, 0.40, 0.62, 0.85, 1.0]
    out_order = ["KURANG LAYAK", "DIPERTIMBANGKAN", "LAYAK", "SANGAT LAYAK"]

    for combo in itertools.product(term_names, repeat=4):
        alpha = min(fuzz_degrees[dk][t] for dk, t in zip(dim_keys, combo))
        if alpha <= 1e-9:
            continue
        z_r = sum(w_dim[dk] * float(term_levels[t]) for dk, t in zip(dim_keys, combo))

        # Pemetaan mulus z_r ke dua himpunan output berdekatan (weighted consequent activation)
        if z_r <= 0.25:
            weights_out = {"KURANG LAYAK": 1.0}
        elif z_r <= 0.47:
            t_interp = (z_r - 0.25) / (0.47 - 0.25)
            weights_out = {"KURANG LAYAK": 1.0 - t_interp, "DIPERTIMBANGKAN": t_interp}
        elif z_r <= 0.67:
            t_interp = (z_r - 0.47) / (0.67 - 0.47)
            weights_out = {"DIPERTIMBANGKAN": 1.0 - t_interp, "LAYAK": t_interp}
        elif z_r <= 0.85:
            t_interp = (z_r - 0.67) / (0.85 - 0.67)
            weights_out = {"LAYAK": 1.0 - t_interp, "SANGAT LAYAK": t_interp}
        else:
            weights_out = {"SANGAT LAYAK": 1.0}

        for out_label, w_out in weights_out.items():
            if w_out > 1e-9 and out_label in out_mfs:
                rule_activation = min(alpha, alpha * w_out) if w_out < 1.0 else alpha
                # Mamdani implication (min) + aggregation (max)
                aggregated = np.maximum(aggregated, np.minimum(rule_activation, out_mfs[out_label]))

    # 3. Defuzzifikasi Centroid & validasi batas ketat [0.0, 1.0]
    centroid = _defuzz_centroid(y_universe, aggregated)
    indeks_fuzzy = float(np.clip(centroid, 0.0, 1.0))
    return indeks_fuzzy, x_norm, fuzz_degrees


def evaluate_applicant(row: Any, cfg: Dict[str, Any]) -> Dict[str, Any]:
    """Evaluasi lengkap 1 pendaftar: 15 kriteria pakar + Veto Rule + FDSS 4-Dimensi."""
    dim_bounds, skor_min, skor_max = hitung_batas_dimensi(cfg)
    hasil_pakar = hitung_skor_kriteria_15(row, cfg)

    skor = hasil_pakar["skor_total"]
    gagal_mutlak = hasil_pakar["gagal_mutlak"]
    alasan_gugur = hasil_pakar["alasan_gugur"]
    dim_scores = hasil_pakar["dim_scores"]
    detail = hasil_pakar["detail"]

    if gagal_mutlak:
        indeks_fuzzy = 0.0
        kategori_fdss = "TIDAK MEMENUHI SYARAT"
        status_kelayakan = "GUGUR ADMINISTRATIF"
        x_norm = {k: 0.0 for k in ["C1", "C2", "C3", "C4"]}
    else:
        indeks_fuzzy, x_norm, _ = fuzzy_inference_4d(dim_scores, dim_bounds, cfg)
        fm = cfg["fuzzy_membership"]
        if indeks_fuzzy >= fm["sangat_layak_min"]:
            kategori_fdss = "SANGAT LAYAK"
        elif indeks_fuzzy >= fm["layak_min"]:
            kategori_fdss = "LAYAK"
        elif indeks_fuzzy >= fm["dipertimbangkan_min"]:
            kategori_fdss = "DIPERTIMBANGKAN"
        else:
            kategori_fdss = "KURANG LAYAK"
        status_kelayakan = kategori_fdss

    detail["Dimensi_Norm_0_100"] = x_norm
    detail["SKOR_MIN_Dinamis"] = skor_min
    detail["SKOR_MAX_Dinamis"] = skor_max

    return {
        "Skor_Pakar": round(float(skor), 2),
        "Indeks_Fuzzy": round(float(indeks_fuzzy), 4),
        "Kategori_Keputusan": kategori_fdss,
        "Status_Kelayakan": status_kelayakan,
        "Flag_Gugur": gagal_mutlak,
        "Keterangan": "; ".join(alasan_gugur) if alasan_gugur else "Memenuhi Syarat Administratif",
        "Detail_Poin": detail,
    }


def evaluate_dataframe(df: pd.DataFrame, cfg: Dict[str, Any]) -> pd.DataFrame:
    """Evaluasi seluruh DataFrame pendaftar & terapkan tie-breaking ranking."""
    df_out = df.copy()
    records = [evaluate_applicant(row, cfg) for _, row in df_out.iterrows()]
    df_out["Skor_Pakar"] = [r["Skor_Pakar"] for r in records]
    df_out["Indeks_Fuzzy"] = [r["Indeks_Fuzzy"] for r in records]
    df_out["Kategori_FDSS"] = [r["Kategori_Keputusan"] for r in records]
    df_out["Status_Kelayakan"] = [r["Status_Kelayakan"] for r in records]
    df_out["Flag_Gugur"] = [r["Flag_Gugur"] for r in records]
    df_out["Keterangan_Pakar"] = [r["Keterangan"] for r in records]
    df_out["Rincian_JSON"] = [json.dumps(r["Detail_Poin"]) for r in records]
    return terapkan_ranking_tie_breaking(df_out)


def terapkan_ranking_tie_breaking(df: pd.DataFrame) -> pd.DataFrame:
    """Terapkan peringkat adil: valid pakai rank(method='min') atas Indeks_Fuzzy lalu Skor_Pakar;
    kandidat gugur mutlak diberi status 'GUGUR ADMINISTRATIF' dan Peringkat = 0 tanpa merusak urutan valid.
    """
    df_res = df.copy()
    df_res["Flag_Gugur"] = df_res["Flag_Gugur"].astype(bool)
    df_res = df_res.sort_values(
        by=["Flag_Gugur", "Indeks_Fuzzy", "Skor_Pakar"],
        ascending=[True, False, False],
    ).reset_index(drop=True)

    valid_mask = ~df_res["Flag_Gugur"]
    df_res["Peringkat"] = 0
    if valid_mask.any():
        # Kunci komposit mempertahankan urutan leksikografis (Indeks_Fuzzy, Skor_Pakar)
        composite_key = (
            df_res.loc[valid_mask, "Indeks_Fuzzy"].astype(float) * 1_000_000.0
            + df_res.loc[valid_mask, "Skor_Pakar"].astype(float)
        )
        df_res.loc[valid_mask, "Peringkat"] = (
            composite_key.rank(ascending=False, method="min").astype(int)
        )

    df_res["Status_Kelayakan"] = np.where(
        df_res["Flag_Gugur"], "GUGUR ADMINISTRATIF", df_res["Kategori_FDSS"]
    )
    return df_res


# ==============================================================================
# METODE PEMBANDING: SIMPLE ADDITIVE WEIGHTING (SAW) KLASIK
# ==============================================================================
def evaluate_saw_dataframe(df: pd.DataFrame, cfg: Dict[str, Any], apply_veto: bool = False) -> pd.DataFrame:
    """Implementasi Simple Additive Weighting (SAW) klasik pada 15 kriteria yang sama.

    Setiap kriteria bertipe benefit dinormalisasi dengan ``r_ij = x_ij / max_i(x_ij)``,
    lalu dikalikan bobot ternormalisasi ``w_j = max_possible_j / sum(max_possible_k)``.
    """
    dim_bounds, _, skor_max = hitung_batas_dimensi(cfg)
    bk = cfg["bobot_khusus"]
    bu = cfg["bobot_prioritas_umum"]
    mult = cfg.get("bobot_kriteria", {})
    schema = cfg.get("kriteria_schema", {})

    crit_keys = list(schema.keys())
    max_possible: Dict[str, float] = {}
    for k in crit_keys:
        spec = schema[k]
        if spec["jenis"] == "khusus":
            max_possible[k] = float(bk[k])
        elif spec["jenis"] == "desil":
            max_possible[k] = float(max(bk["desil"].values()))
        else:
            max_possible[k] = float(bu[spec["max_level"]]) * float(mult.get(k, 1.0))

    total_w = sum(max_possible.values())
    weights = {k: max_possible[k] / total_w for k in crit_keys}

    rows_comp = []
    flags = []
    for _, row in df.iterrows():
        res = hitung_skor_kriteria_15(row, cfg)
        rows_comp.append(res["komponen"])
        flags.append(res["gagal_mutlak"])

    mat = pd.DataFrame(rows_comp)[crit_keys].astype(float)
    col_max = mat.max(axis=0).replace(0.0, 1.0)
    norm_mat = mat.divide(col_max, axis=1)

    saw_scores = sum(norm_mat[k] * weights[k] for k in crit_keys)

    df_saw = df.copy()
    df_saw["Skor_SAW"] = saw_scores.round(4)
    df_saw["Flag_Gugur"] = flags
    if apply_veto:
        df_saw.loc[df_saw["Flag_Gugur"], "Skor_SAW"] = 0.0
    df_saw["Peringkat_SAW"] = df_saw["Skor_SAW"].rank(ascending=False, method="min").astype(int)
    return df_saw.sort_values(by="Peringkat_SAW").reset_index(drop=True)


# ==============================================================================
# UTILITAS SQLITE WAL MODE & BATCH RE-EVALUATION DENGAN DETEKSI HASH CONFIG
# ==============================================================================
@contextmanager
def sqlite_wal_connection(db_path: str, timeout: float = 30.0):
    """Context manager koneksi SQLite dengan WAL mode dan timeout anti-lock."""
    conn = sqlite3_connect_wal(db_path, timeout=timeout)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def sqlite3_connect_wal(db_path: str, timeout: float = 30.0):
    import sqlite3
    conn = sqlite3.connect(db_path, timeout=timeout, check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=30000;")
    return conn


def ensure_audit_metadata_table(conn) -> None:
    """Pastikan tabel audit_config_sync tersedia untuk melacak hash rules_config.json."""
    conn.execute("""
        CREATE TABLE IF NOT EXISTS audit_config_sync (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            config_hash TEXT NOT NULL,
            config_version TEXT,
            triggered_by TEXT,
            total_evaluated INTEGER,
            synced_at TEXT NOT NULL
        )
    """)


def batch_re_evaluate_db(
    db_path: str,
    cfg: Dict[str, Any],
    triggered_by: str = "system",
    force: bool = False,
) -> Dict[str, Any]:
    """Sinkronkan hasil_evaluasi_fdss terhadap perubahan rules_config.json (berbasis hash).

    Jika hash config berubah (atau ``force=True``), seluruh record pada ``calon_pendaftar``
    dievaluasi ulang dan diperbarui di ``hasil_evaluasi_fdss`` beserta timestamp terbaru.
    """
    cfg_hash = compute_config_hash(cfg)
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    with sqlite_wal_connection(db_path) as conn:
        ensure_audit_metadata_table(conn)
        cur = conn.cursor()
        cur.execute("SELECT config_hash FROM audit_config_sync ORDER BY id DESC LIMIT 1")
        row_last = cur.fetchone()
        last_hash = row_last[0] if row_last else None

        if not force and last_hash == cfg_hash:
            return {
                "re_evaluated": False,
                "reason": "Hash konfigurasi tidak berubah",
                "config_hash": cfg_hash,
                "count": 0,
                "timestamp": now_str,
            }

        df_p = pd.read_sql_query("SELECT * FROM calon_pendaftar", conn)
        for _, r in df_p.iterrows():
            mapped = {
                "Aktif DTSEN": r["aktif_dtsen"],
                "Desil DTSEN": r["desil_dtsen"],
                "No. KIP": r["no_kip"],
                "No. KKS": r["no_kks"],
                "Pekerjaan Ayah": r["pekerjaan_ayah"],
                "Pekerjaan Ibu": r["pekerjaan_ibu"],
                "Penghasilan Ayah": r["penghasilan_ayah"],
                "Penghasilan Ibu": r["penghasilan_ibu"],
                "Kepemilikan Rumah": r["kepemilikan_rumah"],
                "Sumber Listrik": r["sumber_listrik"],
                "Luas Tanah": r["luas_tanah"],
                "Luas Bangunan": r["luas_bangunan"],
                "Sumber Air": r["sumber_air"],
                "MCK": r["mck"],
                "Prestasi Siswa": r["prestasi_siswa"],
                "Jumlah Tanggungan": r["jumlah_tanggungan"],
                "Jarak Pusat Kota (KM)": r["jarak_pusat_kota"] if "jarak_pusat_kota" in r.index else 10.0,
            }
            res = evaluate_applicant(mapped, cfg)
            conn.execute("""
                INSERT OR REPLACE INTO hasil_evaluasi_fdss (
                    no_pendaftaran, skor_pakar, indeks_fuzzy, kategori_keputusan,
                    flag_gugur, keterangan, rincian_json, evaluated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                r["no_pendaftaran"],
                res["Skor_Pakar"],
                res["Indeks_Fuzzy"],
                res["Kategori_Keputusan"],
                1 if res["Flag_Gugur"] else 0,
                res["Keterangan"],
                json.dumps(res["Detail_Poin"]),
                now_str,
            ))

        conn.execute("""
            INSERT INTO audit_config_sync (config_hash, config_version, triggered_by, total_evaluated, synced_at)
            VALUES (?, ?, ?, ?, ?)
        """, (cfg_hash, cfg.get("version", ""), triggered_by, len(df_p), now_str))

    return {
        "re_evaluated": True,
        "reason": "Perubahan konfigurasi terdeteksi" if last_hash != cfg_hash else "Evaluasi paksa",
        "config_hash": cfg_hash,
        "count": len(df_p),
        "timestamp": now_str,
    }


def init_database_schema(db_path: Union[str, Path]) -> None:
    """Buat seluruh skema tabel SQLite (5 tabel utama + audit_config_sync) secara idempotent."""
    db_str = str(db_path)
    Path(db_str).parent.mkdir(parents=True, exist_ok=True)
    with sqlite_wal_connection(db_str) as conn:
        c = conn.cursor()
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                user_id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                nama_lengkap TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('admin', 'operator', 'pendaftar')),
                no_pendaftaran TEXT,
                created_at TEXT
            )
            """
        )
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS calon_pendaftar (
                no_pendaftaran TEXT PRIMARY KEY,
                nik TEXT,
                nama_siswa TEXT NOT NULL,
                asal_sekolah TEXT,
                prodi TEXT,
                aktif_dtsen TEXT,
                desil_dtsen TEXT,
                no_kip TEXT,
                no_kks TEXT,
                pekerjaan_ayah TEXT,
                pekerjaan_ibu TEXT,
                penghasilan_ayah TEXT,
                penghasilan_ibu TEXT,
                kepemilikan_rumah TEXT,
                sumber_listrik TEXT,
                luas_tanah TEXT,
                luas_bangunan TEXT,
                sumber_air TEXT,
                mck TEXT,
                prestasi_siswa TEXT,
                jumlah_tanggungan TEXT,
                jarak_pusat_kota REAL DEFAULT 10.0,
                status_verifikasi TEXT DEFAULT 'Menunggu Verifikasi',
                catatan_operator TEXT DEFAULT '',
                updated_at TEXT
            )
            """
        )
        c.execute("PRAGMA table_info(calon_pendaftar)")
        cols = [r[1] for r in c.fetchall()]
        if "jarak_pusat_kota" not in cols:
            c.execute("ALTER TABLE calon_pendaftar ADD COLUMN jarak_pusat_kota REAL DEFAULT 10.0")

        c.execute(
            """
            CREATE TABLE IF NOT EXISTS hasil_evaluasi_fdss (
                eval_id INTEGER PRIMARY KEY AUTOINCREMENT,
                no_pendaftaran TEXT UNIQUE,
                skor_pakar REAL,
                indeks_fuzzy REAL,
                kategori_keputusan TEXT,
                flag_gugur INTEGER,
                keterangan TEXT,
                rincian_json TEXT,
                evaluated_at TEXT
            )
            """
        )
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS calon_penerima (
                nominasi_id INTEGER PRIMARY KEY AUTOINCREMENT,
                no_pendaftaran TEXT UNIQUE,
                nama_siswa TEXT,
                prodi TEXT,
                indeks_fuzzy REAL,
                peringkat_prodi INTEGER,
                diverifikasi_oleh TEXT,
                tanggal_nominasi TEXT,
                status_rekomendasi TEXT DEFAULT 'Direkomendasikan'
            )
            """
        )
        c.execute(
            """
            CREATE TABLE IF NOT EXISTS penetapan_final (
                sk_id INTEGER PRIMARY KEY AUTOINCREMENT,
                nomor_sk TEXT,
                no_pendaftaran TEXT UNIQUE,
                nama_siswa TEXT,
                asal_sekolah TEXT,
                prodi TEXT,
                indeks_fuzzy REAL,
                status_penetapan TEXT DEFAULT 'DITETAPKAN SEBAGAI PENERIMA KIP KULIAH',
                ditetapkan_oleh TEXT,
                tanggal_penetapan TEXT
            )
            """
        )
        ensure_audit_metadata_table(conn)


def ensure_database_ready(
    db_path: Union[str, Path],
    seed_db_path: Optional[Union[str, Path]] = None,
    seed_excel_path: Optional[Union[str, Path]] = None,
    config_path: Optional[Union[str, Path]] = None,
) -> Dict[str, Any]:
    """Pastikan database SQLite siap & terisi data awal secara idempotent (aman untuk Streamlit Cloud).

    Urutan pemulihan otomatis saat database belum ada atau tabel pendaftar masih kosong:
    1. Jika ``seed_db_path`` tersedia, salin ke ``db_path`` lalu pastikan skema mutakhir.
    2. Jika belum terisi dan ``seed_excel_path`` + ``config_path`` tersedia, bersihkan dan
       evaluasi dataset Excel awal dengan FDSS 15-kriteria lalu isi tabel secara idempotent.
    """
    db_p = Path(db_path)
    db_p.parent.mkdir(parents=True, exist_ok=True)
    source_used = "existing"

    if not db_p.exists() and seed_db_path and Path(seed_db_path).exists():
        shutil.copy2(str(seed_db_path), str(db_p))
        source_used = "seed_db"

    init_database_schema(db_p)

    with sqlite_wal_connection(str(db_p)) as conn:
        count_existing = conn.execute("SELECT COUNT(*) FROM calon_pendaftar").fetchone()[0]

    if count_existing == 0 and seed_excel_path and Path(seed_excel_path).exists() and config_path and Path(config_path).exists():
        cfg = load_rules(str(config_path))
        df_raw = pd.read_excel(str(seed_excel_path))
        df_clean, _ = profile_and_clean_dataset(df_raw)
        df_eval = evaluate_dataframe(df_clean, cfg)
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        with sqlite_wal_connection(str(db_p)) as conn:
            for idx, row in df_eval.iterrows():
                no_pend = str(row.get("No_Pendaftaran", row.get("No. Pendaftaran", f"KIP2026-{str(idx+1).zfill(4)}")))
                nik = str(row.get("NIK", "-"))
                nama = str(row.get("Nama Siswa", f"Mahasiswa {idx+1}"))
                sekolah = str(row.get("Asal Sekolah", "-"))
                prodi = str(row.get("Pilihan Prodi 1", "-"))
                col_b = "Luas Bangunan" if "Luas Bangunan" in row else "Sumber Bangunan"
                jarak_km = float(row.get("Jarak Pusat Kota (KM)", 10.0))

                conn.execute(
                    """
                    INSERT OR IGNORE INTO calon_pendaftar (
                        no_pendaftaran, nik, nama_siswa, asal_sekolah, prodi, aktif_dtsen, desil_dtsen,
                        no_kip, no_kks, pekerjaan_ayah, pekerjaan_ibu, penghasilan_ayah, penghasilan_ibu,
                        kepemilikan_rumah, sumber_listrik, luas_tanah, luas_bangunan, sumber_air, mck,
                        prestasi_siswa, jumlah_tanggungan, jarak_pusat_kota, status_verifikasi, catatan_operator, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        no_pend, nik, nama, sekolah, prodi,
                        str(row.get("Aktif DTSEN", "-")), str(row.get("Desil DTSEN", "-")),
                        str(row.get("No. KIP", "-")), str(row.get("No. KKS", "-")),
                        str(row.get("Pekerjaan Ayah", "-")), str(row.get("Pekerjaan Ibu", "-")),
                        str(row.get("Penghasilan Ayah", "-")), str(row.get("Penghasilan Ibu", "-")),
                        str(row.get("Kepemilikan Rumah", "-")), str(row.get("Sumber Listrik", "-")),
                        str(row.get("Luas Tanah", "-")), str(row.get(col_b, "-")),
                        str(row.get("Sumber Air", "-")), str(row.get("MCK", "-")),
                        str(row.get("Prestasi Siswa", "-")), str(row.get("Jumlah Tanggungan", "-")),
                        jarak_km,
                        "Terverifikasi" if idx < 25 else "Menunggu Verifikasi",
                        "Berkas lengkap & valid" if idx < 25 else "",
                        now_str,
                    ),
                )
                conn.execute(
                    """
                    INSERT OR IGNORE INTO hasil_evaluasi_fdss (
                        no_pendaftaran, skor_pakar, indeks_fuzzy, kategori_keputusan,
                        flag_gugur, keterangan, rincian_json, evaluated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        no_pend, float(row["Skor_Pakar"]), float(row["Indeks_Fuzzy"]),
                        str(row["Kategori_FDSS"]), 1 if row["Flag_Gugur"] else 0,
                        str(row["Keterangan_Pakar"]), str(row["Rincian_JSON"]), now_str,
                    ),
                )
                if idx < 21 and not row["Flag_Gugur"]:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO calon_penerima (
                            no_pendaftaran, nama_siswa, prodi, indeks_fuzzy, peringkat_prodi,
                            diverifikasi_oleh, tanggal_nominasi, status_rekomendasi
                        ) VALUES (?, ?, ?, ?, ?, 'operator', ?, 'Direkomendasikan')
                        """,
                        (no_pend, nama, prodi, float(row["Indeks_Fuzzy"]), int(row["Peringkat"]), now_str),
                    )
                if idx < 10 and not row["Flag_Gugur"]:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO penetapan_final (
                            nomor_sk, no_pendaftaran, nama_siswa, asal_sekolah, prodi,
                            indeks_fuzzy, status_penetapan, ditetapkan_oleh, tanggal_penetapan
                        ) VALUES (?, ?, ?, ?, ?, ?, 'DITETAPKAN SEBAGAI PENERIMA KIP KULIAH', 'admin', ?)
                        """,
                        ("SK/042/UNIVED-KIP/2026", no_pend, nama, sekolah, prodi, float(row["Indeks_Fuzzy"]), now_str),
                    )
            conn.execute(
                """
                INSERT INTO audit_config_sync (config_hash, config_version, triggered_by, total_evaluated, synced_at)
                VALUES (?, ?, 'seed_excel_bootstrap', ?, ?)
                """,
                (compute_config_hash(cfg), cfg.get("version", ""), len(df_eval), now_str),
            )
        with sqlite_wal_connection(str(db_p)) as chk_conn:
            chk_conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        source_used = "seed_excel"

    with sqlite_wal_connection(str(db_p)) as conn:
        final_count = conn.execute("SELECT COUNT(*) FROM calon_pendaftar").fetchone()[0]
    return {"db_path": str(db_p), "source": source_used, "total_records": final_count}
