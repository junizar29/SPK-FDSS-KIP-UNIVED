"""Aplikasi Web Multi-Portal SPK KIP Kuliah Universitas Lembah Dempo (FDSS 4-Dimensi)."""

import hashlib
import io
import json
import os
import re
import shutil
from datetime import datetime
from pathlib import Path
from typing import Dict, Optional, Tuple

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

# ==============================================================================
# KONFIGURASI HALAMAN (WAJIB MENJADI PEMANGGILAN STREAMLIT PERTAMA)
# ==============================================================================
st.set_page_config(
    page_title="SPK KIP Kuliah - Universitas Lembah Dempo",
    page_icon="🎓",
    layout="wide",
    initial_sidebar_state="expanded",
)

from fdss_engine import (
    batch_re_evaluate_db,
    compute_config_hash,
    ensure_database_ready,
    evaluate_applicant,
    hitung_batas_dimensi,
    load_rules,
    profile_and_clean_dataset,
    sqlite_wal_connection,
    terapkan_ranking_tie_breaking,
)

# ==============================================================================
# PATH RELATIF BERBASIS PATHLIB (KOMPATIBEL STREAMLIT COMMUNITY CLOUD)
# ==============================================================================
BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
CONFIG_PATH = BASE_DIR / "rules_config.json"
DB_FILE = BASE_DIR / "data_kip_persisten.db"
SEED_DB_FILE = DATA_DIR / "data_kip_seed.db"
SEED_EXCEL_FILE = DATA_DIR / "Data_Pendaftar_KIP_Unived.xlsx"
BACKUP_ROOT = BASE_DIR / "05_SISTEM_UPDATE_AMAN"
BACKUP_AUTO_DIR = BACKUP_ROOT / "backup_otomatis"
BACKUP_AUTO_DIR.mkdir(parents=True, exist_ok=True)

st.markdown(
    """
<style>
    @import url('https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;500;600;700;800&display=swap');
    html, body, [class*="css"] { font-family: 'Plus Jakarta Sans', sans-serif; }
    .hero-header {
        background: linear-gradient(135deg, #0B192C 0%, #1E3E62 60%, #0F766E 100%);
        padding: 1.5rem 2rem;
        border-radius: 16px;
        color: #FFFFFF;
        margin-bottom: 1.25rem;
        border-left: 6px solid #D97706;
        box-shadow: 0 10px 24px rgba(11, 25, 44, 0.16);
    }
    .hero-header h1 { font-size: 1.65rem; font-weight: 800; margin: 0 0 0.35rem 0; color: #FFFFFF; }
    .hero-header p { font-size: 0.93rem; color: #E2E8F0; margin: 0; }
    .realtime-pill {
        display: inline-flex; align-items: center; gap: 8px;
        background: rgba(16, 185, 129, 0.18); border: 1px solid #10B981;
        color: #A7F3D0; padding: 3px 12px; border-radius: 999px;
        font-size: 0.76rem; font-weight: 600; margin-bottom: 0.65rem;
    }
    .kpi-card {
        background: #FFFFFF; padding: 1.05rem; border-radius: 14px;
        border: 1px solid #E2E8F0; box-shadow: 0 4px 10px rgba(0,0,0,0.03);
        text-align: center;
    }
    .kpi-card span { font-size: 0.78rem; font-weight: 700; color: #64748B; text-transform: uppercase; letter-spacing: 0.04em; }
    .kpi-card h2 { font-size: 1.7rem; font-weight: 800; margin: 0.25rem 0 0 0; color: #0F172A; }
    .role-badge {
        display: inline-block; padding: 0.25rem 0.75rem; border-radius: 999px;
        font-size: 0.75rem; font-weight: 700; text-transform: uppercase;
    }
</style>
""",
    unsafe_allow_html=True,
)


# ==============================================================================
# UTILITAS KEAMANAN, PRIVASI NIK, & CACHING STREAMLIT
# ==============================================================================
def hash_pwd(pwd: str) -> str:
    return hashlib.sha256(pwd.encode("utf-8")).hexdigest()


def mask_nik(nik: object) -> str:
    """Masking NIK untuk Portal Publik: tampilkan 4 digit awal + **** + 4 digit akhir."""
    s = re.sub(r"\D", "", str(nik or ""))
    if len(s) >= 8:
        return f"{s[:4]}{'*' * (len(s) - 8)}{s[-4:]}"
    if len(s) >= 4:
        return f"{s[:2]}****{s[-2:]}"
    return "****"


def get_configured_pin(primary_key: str, alt_keys: Tuple[str, ...]) -> Optional[str]:
    """Ambil PIN peran dari st.secrets atau variabel lingkungan (tanpa hardcode)."""
    keys_to_try = (primary_key,) + alt_keys
    try:
        for k in keys_to_try:
            if k in st.secrets:
                val = str(st.secrets[k]).strip()
                if val:
                    return val
        if "auth" in st.secrets:
            for k in keys_to_try:
                if k in st.secrets["auth"]:
                    val = str(st.secrets["auth"][k]).strip()
                    if val:
                        return val
    except Exception:
        pass
    for k in keys_to_try:
        env_val = os.environ.get(k, "").strip()
        if env_val:
            return env_val
    return None


@st.cache_resource(show_spinner="Menyiapkan basis data SQLite WAL...")
def bootstrap_database(db_path_str: str, config_path_str: str) -> Dict[str, object]:
    """Inisialisasi & pemulihan otomatis database dari data/ saat startup (idempotent)."""
    info = ensure_database_ready(
        db_path=db_path_str,
        seed_db_path=SEED_DB_FILE if SEED_DB_FILE.exists() else None,
        seed_excel_path=SEED_EXCEL_FILE if SEED_EXCEL_FILE.exists() else None,
        config_path=config_path_str,
    )
    cfg_init = load_rules(config_path_str)
    batch_re_evaluate_db(db_path_str, cfg_init, triggered_by="startup_hash_sync", force=False)
    return info


@st.cache_data(ttl=60, show_spinner=False)
def load_rules_cached(config_path_str: str, mtime: float) -> Dict[str, object]:
    """Muat rules_config.json dengan cache berbasis timestamp modifikasi file."""
    _ = mtime
    return load_rules(config_path_str)


@st.cache_data(ttl=30, show_spinner=False)
def load_portal_data(db_path_str: str) -> Dict[str, pd.DataFrame]:
    """Muat dataset pendaftar, evaluasi FDSS, nominasi, dan SK dari SQLite WAL secara tercache."""
    with sqlite_wal_connection(db_path_str) as conn:
        df_pub = pd.read_sql_query(
            """
            SELECT p.no_pendaftaran, p.nik, p.nama_siswa, p.asal_sekolah, p.prodi, p.desil_dtsen,
                   p.jarak_pusat_kota, p.status_verifikasi, p.catatan_operator,
                   e.skor_pakar, e.indeks_fuzzy, e.kategori_keputusan, e.flag_gugur, e.keterangan, e.evaluated_at
            FROM calon_pendaftar p
            LEFT JOIN hasil_evaluasi_fdss e ON p.no_pendaftaran = e.no_pendaftaran
            """,
            conn,
        )
        df_final = pd.read_sql_query("SELECT * FROM penetapan_final ORDER BY indeks_fuzzy DESC", conn)
        df_nom = pd.read_sql_query("SELECT * FROM calon_penerima ORDER BY indeks_fuzzy DESC", conn)
    return {"pub": df_pub, "final": df_final, "nom": df_nom}


def invalidate_app_caches() -> None:
    """Bersihkan cache data setelah perubahan database atau Batch Re-Evaluation."""
    load_portal_data.clear()
    load_rules_cached.clear()


def verify_role_pin(role_needed: str, username_input: str, pin_input: str) -> Optional[tuple]:
    """Verifikasi kredensial peran melalui st.secrets, env var, atau hash tabel users."""
    pin_clean = pin_input.strip()
    user_clean = username_input.strip()
    if not pin_clean:
        return None

    if role_needed in ("admin", "operator"):
        key_map = {
            "admin": ("PIN_ADMIN", ("KIP_ADMIN_PIN", "admin_pin")),
            "operator": ("PIN_OPERATOR", ("KIP_OPERATOR_PIN", "operator_pin")),
        }
        sec_pin = get_configured_pin(*key_map[role_needed])
        if sec_pin and pin_clean == sec_pin and (user_clean == "" or user_clean == role_needed):
            nama = "Administrator Utama SPK Unived" if role_needed == "admin" else "Operator Seleksi Kemahasiswaan"
            return (role_needed, nama, role_needed, None)

    with sqlite_wal_connection(str(DB_FILE)) as conn:
        cur = conn.cursor()
        cur.execute(
            "SELECT username, nama_lengkap, role, no_pendaftaran FROM users WHERE username = ? AND password_hash = ?",
            (user_clean or role_needed, hash_pwd(pin_clean)),
        )
        row = cur.fetchone()
    if row and (row[2] == role_needed or (role_needed == "operator" and row[2] == "admin")):
        return row
    return None


def backup_config_and_db(reason: str = "manual") -> Path:
    """Auto-backup rules_config.json dan database bertimestamp ke 05_SISTEM_UPDATE_AMAN/backup_otomatis."""
    BACKUP_AUTO_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    cfg_backup = BACKUP_AUTO_DIR / f"rules_config_{reason}_{ts}.json"
    if CONFIG_PATH.exists():
        shutil.copy2(str(CONFIG_PATH), str(cfg_backup))
    if DB_FILE.exists():
        db_backup = BACKUP_AUTO_DIR / f"data_kip_{reason}_{ts}.db"
        shutil.copy2(str(DB_FILE), str(db_backup))
    return cfg_backup


def render_role_auth_box(role_needed: str, portal_title: str) -> bool:
    """Tampilkan panel login/PIN berbasis peran jika sesi belum terautentikasi."""
    if st.session_state.get("logged_in") and (
        st.session_state.get("user_role") == role_needed
        or (role_needed == "operator" and st.session_state.get("user_role") == "admin")
    ):
        return True

    st.warning(f"🔐 Autentikasi diperlukan untuk mengakses **{portal_title}**.")

    if role_needed in ("admin", "operator"):
        key_map = {
            "admin": ("PIN_ADMIN", ("KIP_ADMIN_PIN", "admin_pin")),
            "operator": ("PIN_OPERATOR", ("KIP_OPERATOR_PIN", "operator_pin")),
        }
        sec_pin = get_configured_pin(*key_map[role_needed])

        with sqlite_wal_connection(str(DB_FILE)) as conn:
            has_db_user = conn.execute("SELECT COUNT(*) FROM users WHERE role = ?", (role_needed,)).fetchone()[0] > 0

        if not sec_pin and not has_db_user:
            st.error(
                f"PIN untuk peran **{role_needed}** belum dikonfigurasi. "
                f"Atur `{key_map[role_needed][0]}` pada **Streamlit Secrets** (`.streamlit/secrets.toml` atau menu *Manage app → Settings → Secrets* di Streamlit Cloud) "
                f"atau sebagai environment variable lokal (`{key_map[role_needed][0]}` / `{key_map[role_needed][1][0]}`)."
            )
            return False

        with st.form(f"login_form_{role_needed}"):
            u_in = st.text_input("Username", value=role_needed)
            p_in = st.text_input(f"PIN / Password {role_needed.title()}", type="password")
            if st.form_submit_button("🔓 Masuk ke Portal", use_container_width=True):
                res_auth = verify_role_pin(role_needed, u_in, p_in)
                if res_auth:
                    st.session_state.logged_in = True
                    st.session_state.username = res_auth[0]
                    st.session_state.nama_lengkap = res_auth[1]
                    st.session_state.user_role = res_auth[2]
                    st.session_state.no_pendaftaran = res_auth[3]
                    st.rerun()
                else:
                    st.error("Username atau PIN tidak valid.")
        return False

    c_log, c_reg = st.columns(2)
    with c_log:
        st.markdown("#### 🔑 Masuk Akun Pendaftar")
        with st.form("login_pendaftar_form"):
            u_p = st.text_input("Nomor Pendaftaran", placeholder="Contoh: KIP2026-0001")
            pw_p = st.text_input("PIN / Password", type="password")
            if st.form_submit_button("Masuk", use_container_width=True):
                auth_row = verify_role_pin("pendaftar", u_p, pw_p)
                if not auth_row:
                    def_pin = get_configured_pin("PIN_PENDAFTAR_DEFAULT", ("KIP_PENDAFTAR_DEFAULT_PIN", "pendaftar_default_pin"))
                    if def_pin and pw_p.strip() == def_pin:
                        with sqlite_wal_connection(str(DB_FILE)) as conn:
                            r_p = conn.execute(
                                "SELECT no_pendaftaran, nama_siswa FROM calon_pendaftar WHERE no_pendaftaran = ?",
                                (u_p.strip(),),
                            ).fetchone()
                        if r_p:
                            auth_row = (r_p[0], r_p[1], "pendaftar", r_p[0])
                if auth_row:
                    st.session_state.logged_in = True
                    st.session_state.username = auth_row[0]
                    st.session_state.nama_lengkap = auth_row[1]
                    st.session_state.user_role = "pendaftar"
                    st.session_state.no_pendaftaran = auth_row[3]
                    st.rerun()
                else:
                    st.error("Nomor Pendaftaran atau PIN salah.")

    with c_reg:
        st.markdown("#### 📝 Registrasi Pendaftar Baru")
        with st.form("reg_pendaftar_form"):
            reg_nama = st.text_input("Nama Lengkap Sesuai KTP/Ijazah")
            reg_nik = st.text_input("NIK (16 Digit Angka)")
            reg_pw = st.text_input("Buat PIN / Password Akun (min. 4 karakter)", type="password")
            if st.form_submit_button("Daftar & Dapatkan No. Pendaftaran", use_container_width=True):
                nik_digits = re.sub(r"\D", "", reg_nik)
                if not reg_nama.strip():
                    st.error("Nama lengkap wajib diisi.")
                elif len(nik_digits) != 16:
                    st.error("NIK harus terdiri atas tepat 16 digit angka.")
                elif len(reg_pw.strip()) < 4:
                    st.error("PIN/Password minimal 4 karakter.")
                else:
                    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    with sqlite_wal_connection(str(DB_FILE)) as conn:
                        cur = conn.cursor()
                        urut = cur.execute("SELECT COUNT(*) FROM calon_pendaftar").fetchone()[0] + 1
                        no_pend_baru = f"KIP2026-{str(urut).zfill(4)}"
                        while cur.execute("SELECT 1 FROM calon_pendaftar WHERE no_pendaftaran = ?", (no_pend_baru,)).fetchone():
                            urut += 1
                            no_pend_baru = f"KIP2026-{str(urut).zfill(4)}"

                        cur.execute(
                            "INSERT INTO users (username, password_hash, nama_lengkap, role, no_pendaftaran, created_at) VALUES (?, ?, ?, 'pendaftar', ?, ?)",
                            (no_pend_baru, hash_pwd(reg_pw.strip()), reg_nama.strip(), no_pend_baru, now_str),
                        )
                        cur.execute(
                            "INSERT INTO calon_pendaftar (no_pendaftaran, nik, nama_siswa, status_verifikasi, updated_at) VALUES (?, ?, ?, 'Belum Melengkapi Biodata', ?)",
                            (no_pend_baru, nik_digits, reg_nama.strip(), now_str),
                        )
                    invalidate_app_caches()
                    st.success(f"Registrasi berhasil! Nomor Pendaftaran Anda: **{no_pend_baru}**. Silakan login pada form di sebelah kiri.")
    return False


# ==============================================================================
# BOOTSTRAP STARTUP (DATABASE OTOMATIS & CACHE)
# ==============================================================================
bootstrap_info = bootstrap_database(str(DB_FILE), str(CONFIG_PATH))
cfg_mtime = CONFIG_PATH.stat().st_mtime if CONFIG_PATH.exists() else 0.0
cfg = load_rules_cached(str(CONFIG_PATH), cfg_mtime)

if "logged_in" not in st.session_state:
    st.session_state.logged_in = False
    st.session_state.user_role = "publik"
    st.session_state.username = ""
    st.session_state.nama_lengkap = "Pengunjung Publik"
    st.session_state.no_pendaftaran = None
if "last_sync" not in st.session_state:
    st.session_state.last_sync = datetime.now().strftime("%H:%M:%S")

_, smin_dyn, smax_dyn = hitung_batas_dimensi(cfg)
st.markdown(
    f"""
<div class="hero-header">
    <div class="realtime-pill">🟢 SQLite WAL &amp; Mamdani FDSS 4-Dimensi Aktif • Rentang Dinamis [{smin_dyn:.0f}, {smax_dyn:.0f}] • Sinkron: {st.session_state.last_sync} WIB</div>
    <h1>🎓 Sistem Pendukung Keputusan Seleksi KIP Kuliah</h1>
    <p><b>Universitas Lembah Dempo</b> • 15 Kriteria (Termasuk Jarak Pusat Kota KM) &amp; Defuzzifikasi Centroid</p>
</div>
""",
    unsafe_allow_html=True,
)

with st.sidebar:
    st.markdown("### 🏛️ SPK KIP-Kuliah UNIVED")
    if st.session_state.logged_in:
        role_color = {"admin": "#DC2626", "operator": "#2563EB", "pendaftar": "#059669"}.get(st.session_state.user_role, "#475569")
        st.markdown(
            f"<span class='role-badge' style='background:{role_color}; color:white;'>AKSES: {st.session_state.user_role.upper()}</span>",
            unsafe_allow_html=True,
        )
        st.markdown(f"**{st.session_state.nama_lengkap}**")
        if st.button("🚪 Keluar (Logout)", use_container_width=True):
            st.session_state.logged_in = False
            st.session_state.user_role = "publik"
            st.session_state.username = ""
            st.session_state.nama_lengkap = "Pengunjung Publik"
            st.session_state.no_pendaftaran = None
            st.rerun()
    else:
        st.markdown("<span class='role-badge' style='background:#475569; color:white;'>AKSES: PUBLIK</span>", unsafe_allow_html=True)
        st.caption("Pilih portal di bawah ini. Portal non-publik dilindungi login/PIN peran.")

    st.divider()
    portal_options = [
        "🌐 Portal Publik & Transparansi",
        "🎓 Portal Calon Pendaftar",
        "📋 Portal Operator Kemahasiswaan",
        "🛡️ Portal Administrator",
    ]
    selected_portal = st.radio("Navigasi Portal:", portal_options)

    st.divider()
    st.markdown("**⚡ Kontrol Cache & Sinkronisasi**")
    if st.button("🔄 Sinkronkan & Segarkan Cache", use_container_width=True):
        invalidate_app_caches()
        st.session_state.last_sync = datetime.now().strftime("%H:%M:%S")
        st.rerun()
    st.caption(f"Config `v{cfg['version']}` | Hash: `{compute_config_hash(cfg)[:10]}`")
    st.caption(f"DB Source: `{bootstrap_info['source']}` ({bootstrap_info['total_records']} rec)")


# ==============================================================================
# PORTAL 1: PORTAL PUBLIK & TRANSPARANSI HASIL
# ==============================================================================
if selected_portal == "🌐 Portal Publik & Transparansi":
    portal_data = load_portal_data(str(DB_FILE))
    df_pub = portal_data["pub"]
    df_final_pub = portal_data["final"]

    st.subheader("📢 Portal Publik & Transparansi Hasil Seleksi KIP Kuliah")
    k1, k2, k3, k4 = st.columns(4)
    total_n = len(df_pub)
    terverif = int((df_pub["status_verifikasi"] == "Terverifikasi").sum()) if not df_pub.empty else 0
    layak_n = int(df_pub["kategori_keputusan"].isin(["SANGAT LAYAK", "LAYAK"]).sum()) if not df_pub.empty else 0
    with k1:
        st.markdown(f"<div class='kpi-card'><span>Total Pendaftar</span><h2>{total_n}</h2></div>", unsafe_allow_html=True)
    with k2:
        st.markdown(f"<div class='kpi-card'><span>Terverifikasi</span><h2 style='color:#2563EB;'>{terverif}</h2></div>", unsafe_allow_html=True)
    with k3:
        st.markdown(f"<div class='kpi-card'><span>Layak / Sangat Layak</span><h2 style='color:#059669;'>{layak_n}</h2></div>", unsafe_allow_html=True)
    with k4:
        st.markdown(f"<div class='kpi-card'><span>Ditetapkan SK</span><h2 style='color:#D97706;'>{len(df_final_pub)}</h2></div>", unsafe_allow_html=True)

    st.markdown("<br>", unsafe_allow_html=True)
    t_grafik, t_cek, t_sk = st.tabs([
        "📊 Distribusi Keputusan FDSS",
        "🔎 Cek Status (Privasi NIK Terjaga)",
        "🏆 Daftar Penerima SK Resmi",
    ])

    with t_grafik:
        if df_pub.empty:
            st.info("Belum ada data pendaftar di database.")
        else:
            c1, c2 = st.columns(2)
            with c1:
                kat_counts = df_pub["kategori_keputusan"].fillna("Belum Dievaluasi").value_counts().reset_index()
                kat_counts.columns = ["Kategori", "Jumlah"]
                fig_kat = px.bar(
                    kat_counts,
                    x="Kategori",
                    y="Jumlah",
                    color="Kategori",
                    text_auto=True,
                    title="Distribusi Keputusan FDSS (4 Kategori + Gugur Mutlak)",
                    color_discrete_map={
                        "SANGAT LAYAK": "#0F766E",
                        "LAYAK": "#2563EB",
                        "DIPERTIMBANGKAN": "#D97706",
                        "KURANG LAYAK": "#EA580C",
                        "TIDAK MEMENUHI SYARAT": "#DC2626",
                    },
                )
                fig_kat.update_layout(showlegend=False)
                st.plotly_chart(fig_kat, use_container_width=True)
            with c2:
                df_valid_pub = df_pub[df_pub["flag_gugur"] == 0]
                fig_hist = px.histogram(
                    df_valid_pub,
                    x="indeks_fuzzy",
                    color="kategori_keputusan",
                    nbins=20,
                    title="Sebaran Indeks Kelayakan Fuzzy (Kandidat Lolos Administrasi)",
                    labels={"indeks_fuzzy": "Indeks Fuzzy [0, 1]"},
                )
                fig_hist.add_vline(x=cfg["fuzzy_membership"]["layak_min"], line_dash="dash", line_color="#DC2626", annotation_text="Layak")
                fig_hist.add_vline(x=cfg["fuzzy_membership"]["sangat_layak_min"], line_dash="dot", line_color="#0F766E", annotation_text="Sangat Layak")
                st.plotly_chart(fig_hist, use_container_width=True)

    with t_cek:
        cari_no = st.text_input("Masukkan Nomor Pendaftaran:", placeholder="Contoh: KIP2026-0001")
        if st.button("🔍 Cari Status Seleksi") or cari_no.strip():
            q_no = cari_no.strip()
            if q_no:
                with sqlite_wal_connection(str(DB_FILE)) as conn:
                    df_cek = pd.read_sql_query(
                        """
                        SELECT p.no_pendaftaran, p.nik, p.nama_siswa, p.prodi, p.status_verifikasi,
                               e.skor_pakar, e.indeks_fuzzy, e.kategori_keputusan, e.flag_gugur,
                               f.status_penetapan, f.nomor_sk
                        FROM calon_pendaftar p
                        LEFT JOIN hasil_evaluasi_fdss e ON p.no_pendaftaran = e.no_pendaftaran
                        LEFT JOIN penetapan_final f ON p.no_pendaftaran = f.no_pendaftaran
                        WHERE p.no_pendaftaran = ?
                        """,
                        conn,
                        params=(q_no,),
                    )
                if df_cek.empty:
                    st.error("Nomor Pendaftaran tidak ditemukan.")
                else:
                    r = df_cek.iloc[0]
                    nik_masked = mask_nik(r["nik"])
                    status_kel = "GUGUR ADMINISTRATIF" if r["flag_gugur"] == 1 else (r["kategori_keputusan"] or "Belum Dievaluasi")
                    st.success(f"Ditemukan: **{r['nama_siswa']}** | NIK: `{nik_masked}` | Prodi: **{r['prodi']}**")
                    m1, m2, m3, m4 = st.columns(4)
                    m1.metric("No. Pendaftaran", r["no_pendaftaran"])
                    m2.metric("NIK (Dimasking)", nik_masked)
                    m3.metric("Indeks FDSS", f"{r['indeks_fuzzy'] if pd.notna(r['indeks_fuzzy']) else 0:.4f}")
                    m4.metric("Status Kelayakan", status_kel)
                    st.info(
                        f"**Verifikasi Berkas:** {r['status_verifikasi']} • "
                        f"**Penetapan Final:** {r['status_penetapan'] if pd.notna(r['status_penetapan']) else 'Dalam Proses Seleksi'}"
                    )

    with t_sk:
        if df_final_pub.empty:
            st.info("SK Penetapan Final belum diterbitkan oleh Administrator.")
        else:
            df_show_sk = df_final_pub[["nomor_sk", "no_pendaftaran", "nama_siswa", "asal_sekolah", "prodi", "indeks_fuzzy", "status_penetapan", "tanggal_penetapan"]].copy()
            if not df_pub.empty:
                nik_map = {row["no_pendaftaran"]: mask_nik(row["nik"]) for _, row in df_pub.iterrows()}
                df_show_sk.insert(2, "NIK (Masked)", df_show_sk["no_pendaftaran"].map(lambda x: nik_map.get(x, "****")))
            df_show_sk.insert(0, "No", range(1, len(df_show_sk) + 1))
            st.dataframe(df_show_sk, use_container_width=True, hide_index=True)


# ==============================================================================
# PORTAL 2: PORTAL CALON PENDAFTAR
# ==============================================================================
elif selected_portal == "🎓 Portal Calon Pendaftar":
    st.subheader("🎓 Portal Calon Pendaftar KIP Kuliah")
    if render_role_auth_box("pendaftar", "Portal Calon Pendaftar"):
        no_pend = st.session_state.no_pendaftaran
        with sqlite_wal_connection(str(DB_FILE)) as conn:
            df_me = pd.read_sql_query("SELECT * FROM calon_pendaftar WHERE no_pendaftaran = ?", conn, params=(no_pend,))
            df_eval_me = pd.read_sql_query("SELECT * FROM hasil_evaluasi_fdss WHERE no_pendaftaran = ?", conn, params=(no_pend,))
            df_sk_me = pd.read_sql_query("SELECT * FROM penetapan_final WHERE no_pendaftaran = ?", conn, params=(no_pend,))

        me = df_me.iloc[0].to_dict() if not df_me.empty else {}
        st.caption(f"Nomor Pendaftaran Aktif: `{no_pend}`")

        t_form, t_hasil = st.tabs(["📝 Formulir & Profil Ekonomi/Hunian (15 Kriteria)", "📊 Hasil Evaluasi FDSS Real-Time"])
        with t_form:
            with st.form("form_pendaftar_15"):
                c1, c2, c3 = st.columns(3)
                with c1:
                    nama_s = st.text_input("Nama Lengkap *", value=str(me.get("nama_siswa") or st.session_state.nama_lengkap))
                    nik_s = st.text_input("NIK (16 Digit) *", value=str(me.get("nik") or ""))
                    sekolah_s = st.text_input("Asal Sekolah *", value=str(me.get("asal_sekolah") or ""))
                    prodi_opts = ["Informatika", "Sistem Informasi", "Manajemen", "Akuntansi", "Bisnis Digital", "S1 Manajemen", "S1 Sistem Informasi", "S1 Rekayasa Perangkat Lunak", "S1 Bisnis Digital"]
                    prodi_def = me.get("prodi") if me.get("prodi") in prodi_opts else prodi_opts[0]
                    prodi_s = st.selectbox("Pilihan Prodi 1", prodi_opts, index=prodi_opts.index(prodi_def))
                    dtsen_s = st.selectbox("Status Aktif DTSEN", ["Aktif", "Tidak Aktif"], index=0 if str(me.get("aktif_dtsen", "Aktif")).lower() == "aktif" else 1)
                    desil_opts = ["Desil 1", "Desil 2", "Desil 3", "Desil 4", "Desil 5", "Desil 6", "Desil 7", "Desil 8", "Desil 9", "Desil 10", "Tidak Terdaftar"]
                    desil_def = me.get("desil_dtsen") if me.get("desil_dtsen") in desil_opts else "Desil 1"
                    desil_s = st.selectbox("Desil DTSEN", desil_opts, index=desil_opts.index(desil_def))
                    kip_s = st.text_input("No. KIP (Isi '-' jika tidak ada)", value=str(me.get("no_kip") or "-"))
                    kks_s = st.text_input("No. KKS (Isi '-' jika tidak ada)", value=str(me.get("no_kks") or "-"))

                with c2:
                    pk_list = [
                        "Belum / Tidak Bekerja", "Ibu Rumah Tangga", "Buruh Harian Lepas", "Buruh Tani / Perkebunan",
                        "Tukang Batu", "Tukang Kayu", "Tukang Jahit", "Mekanik", "Sopir", "Pedagang",
                        "Petani / Pekebun", "Guru", "Karyawan Swasta", "Karyawan Honorer", "Pensiunan", "Lainnya",
                    ]
                    pk_a_opts = [p for p in pk_list if p != "Ibu Rumah Tangga"]
                    pk_a_def = me.get("pekerjaan_ayah") if me.get("pekerjaan_ayah") in pk_a_opts else "Petani / Pekebun"
                    pk_i_def = me.get("pekerjaan_ibu") if me.get("pekerjaan_ibu") in pk_list else "Ibu Rumah Tangga"
                    pk_ayah = st.selectbox("Pekerjaan Ayah", pk_a_opts, index=pk_a_opts.index(pk_a_def))
                    pk_ibu = st.selectbox("Pekerjaan Ibu", pk_list, index=pk_list.index(pk_i_def))

                    ph_opts = [
                        "Tidak Berpenghasilan", "< Rp 1.000.000 / bulan",
                        "Rp 1.000.000 – Rp 2.500.000 / bulan", "Rp 2.500.001 – Rp 4.000.000 / bulan",
                        "> Rp 4.000.000 / bulan",
                    ]
                    ph_a_def = me.get("penghasilan_ayah") if me.get("penghasilan_ayah") in ph_opts else ph_opts[1]
                    ph_i_def = me.get("penghasilan_ibu") if me.get("penghasilan_ibu") in ph_opts else ph_opts[0]
                    ph_ayah = st.selectbox("Penghasilan Ayah", ph_opts, index=ph_opts.index(ph_a_def))
                    ph_ibu = st.selectbox("Penghasilan Ibu", ph_opts, index=ph_opts.index(ph_i_def))

                    tang_opts = [">6", "5", "4", "3", "2", "1"]
                    tang_def = str(me.get("jumlah_tanggungan") or "3")
                    if tang_def not in tang_opts:
                        tang_def = "3"
                    tanggungan_s = st.selectbox("Jumlah Tanggungan", tang_opts, index=tang_opts.index(tang_def))
                    pres_opts = ["Tingkat Nasional", "Tingkat Provinsi", "Tingkat Kabupaten/Kota", "Tingkat Sekolah", "Tidak Ada Prestasi"]
                    pres_def = me.get("prestasi_siswa") if me.get("prestasi_siswa") in pres_opts else "Tidak Ada Prestasi"
                    prestasi_s = st.selectbox("Prestasi Siswa", pres_opts, index=pres_opts.index(pres_def))

                with c3:
                    rumah_opts = ["Bebas Sewa / Menumpang", "Kontrak / Sewa", "Milik Sendiri", "Rumah Dinas"]
                    listrik_opts = ["Tidak Ada Listrik", "Menumpang (Sambungan dari pihak lain)", "Genset / Mandiri", "PLN"]
                    tanah_opts = ["Tidak Memiliki Tanah (0 M2)", "Sangat Sempit / Padat (< 50 M2)", "Sederhana / Standar Subsidi (50-100 M2)", "Menengah Luas (101-200 M2)", "Sangat Luas (> 200 M2)"]
                    bang_opts = ["Sangat Sempit / Hunian Darurat (< 21 M2)", "Kecil / Standar MBR (21 - 36 M2)", "Sederhana Menengah (37-60 M2)", "Menengah Luas (61-100 M2)", "Besar (> 100 M2)"]
                    air_opts = ["Mata Air", "Sungai / Danau / Waduk", "Air Hujan", "Sumur Gali Terlindung", "Sumur Bor / Pompa Listrik", "Leding / PDAM"]
                    mck_opts = ["Berbagi Pakai", "Kepemilikan Sendiri Diluar", "Kepemilikan Sendiri Didalam"]

                    rumah_s = st.selectbox("Kepemilikan Rumah", rumah_opts, index=rumah_opts.index(me["kepemilikan_rumah"]) if me.get("kepemilikan_rumah") in rumah_opts else 0)
                    listrik_s = st.selectbox("Sumber Listrik", listrik_opts, index=listrik_opts.index(me["sumber_listrik"]) if me.get("sumber_listrik") in listrik_opts else 3)
                    tanah_s = st.selectbox("Luas Tanah", tanah_opts, index=tanah_opts.index(me["luas_tanah"]) if me.get("luas_tanah") in tanah_opts else 1)
                    bangunan_s = st.selectbox("Luas Bangunan", bang_opts, index=bang_opts.index(me["luas_bangunan"]) if me.get("luas_bangunan") in bang_opts else 1)
                    air_s = st.selectbox("Sumber Air", air_opts, index=air_opts.index(me["sumber_air"]) if me.get("sumber_air") in air_opts else 3)
                    mck_s = st.selectbox("MCK", mck_opts, index=mck_opts.index(me["mck"]) if me.get("mck") in mck_opts else 0)
                    jarak_def = float(me.get("jarak_pusat_kota")) if pd.notna(me.get("jarak_pusat_kota")) else 10.0
                    jarak_s = st.number_input("Jarak Pusat Kota Pagar Alam (KM) *", min_value=0.0, max_value=300.0, value=jarak_def, step=0.5)

                submitted = st.form_submit_button("💾 Simpan & Hitung Kelayakan FDSS Real-Time", use_container_width=True)

            if submitted:
                errs = []
                nik_clean = re.sub(r"\D", "", nik_s)
                if not nama_s.strip():
                    errs.append("Nama lengkap tidak boleh kosong.")
                if len(nik_clean) != 16:
                    errs.append("NIK harus tepat 16 digit angka.")
                if not sekolah_s.strip():
                    errs.append("Asal sekolah wajib diisi.")
                if errs:
                    for e in errs:
                        st.error(e)
                else:
                    payload = {
                        "Aktif DTSEN": dtsen_s, "Desil DTSEN": desil_s, "No. KIP": kip_s.strip() or "-", "No. KKS": kks_s.strip() or "-",
                        "Pekerjaan Ayah": pk_ayah, "Pekerjaan Ibu": pk_ibu,
                        "Penghasilan Ayah": ph_ayah, "Penghasilan Ibu": ph_ibu,
                        "Kepemilikan Rumah": rumah_s, "Sumber Listrik": listrik_s,
                        "Luas Tanah": tanah_s, "Luas Bangunan": bangunan_s,
                        "Sumber Air": air_s, "MCK": mck_s,
                        "Prestasi Siswa": prestasi_s, "Jumlah Tanggungan": tanggungan_s,
                        "Jarak Pusat Kota (KM)": float(jarak_s),
                    }
                    res = evaluate_applicant(payload, cfg)
                    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    with sqlite_wal_connection(str(DB_FILE)) as conn:
                        conn.execute(
                            """
                            INSERT OR REPLACE INTO calon_pendaftar (
                                no_pendaftaran, nik, nama_siswa, asal_sekolah, prodi, aktif_dtsen, desil_dtsen,
                                no_kip, no_kks, pekerjaan_ayah, pekerjaan_ibu, penghasilan_ayah, penghasilan_ibu,
                                kepemilikan_rumah, sumber_listrik, luas_tanah, luas_bangunan, sumber_air, mck,
                                prestasi_siswa, jumlah_tanggungan, jarak_pusat_kota, status_verifikasi, updated_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Menunggu Verifikasi', ?)
                            """,
                            (
                                no_pend, nik_clean, nama_s.strip(), sekolah_s.strip(), prodi_s, dtsen_s, desil_s,
                                kip_s.strip() or "-", kks_s.strip() or "-", pk_ayah, pk_ibu, ph_ayah, ph_ibu,
                                rumah_s, listrik_s, tanah_s, bangunan_s, air_s, mck_s, prestasi_s, tanggungan_s,
                                float(jarak_s), now_str,
                            ),
                        )
                        conn.execute(
                            """
                            INSERT OR REPLACE INTO hasil_evaluasi_fdss (
                                no_pendaftaran, skor_pakar, indeks_fuzzy, kategori_keputusan,
                                flag_gugur, keterangan, rincian_json, evaluated_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                no_pend, res["Skor_Pakar"], res["Indeks_Fuzzy"], res["Kategori_Keputusan"],
                                1 if res["Flag_Gugur"] else 0, res["Keterangan"], json.dumps(res["Detail_Poin"]), now_str,
                            ),
                        )
                    invalidate_app_caches()
                    st.success("Profil diperbarui & dihitung secara real-time oleh mesin FDSS 4-Dimensi!")
                    st.rerun()

        with t_hasil:
            if df_eval_me.empty:
                st.info("Silakan lengkapi formulir di tab sebelah untuk melihat evaluasi FDSS Anda.")
            else:
                ev = df_eval_me.iloc[0]
                col_g, col_r = st.columns([1, 1.2])
                with col_g:
                    fig_g = go.Figure(
                        go.Indicator(
                            mode="gauge+number",
                            value=float(ev["indeks_fuzzy"]),
                            title={"text": f"Indeks Fuzzy ({ev['kategori_keputusan']})"},
                            gauge={
                                "axis": {"range": [0, 1]},
                                "bar": {"color": "#0F766E"},
                                "steps": [
                                    {"range": [0, cfg["fuzzy_membership"]["dipertimbangkan_min"]], "color": "#FEE2E2"},
                                    {"range": [cfg["fuzzy_membership"]["dipertimbangkan_min"], cfg["fuzzy_membership"]["layak_min"]], "color": "#FEF3C7"},
                                    {"range": [cfg["fuzzy_membership"]["layak_min"], cfg["fuzzy_membership"]["sangat_layak_min"]], "color": "#DBEAFE"},
                                    {"range": [cfg["fuzzy_membership"]["sangat_layak_min"], 1.0], "color": "#D1FAE5"},
                                ],
                            },
                        )
                    )
                    fig_g.update_layout(height=300, margin=dict(t=45, b=10))
                    st.plotly_chart(fig_g, use_container_width=True)
                    st.metric("Skor Pakar Total", f"{ev['skor_pakar']:.1f} Poin")
                with col_r:
                    rincian = json.loads(ev["rincian_json"])
                    dim_norm = rincian.get("Dimensi_Norm_0_100", {})
                    if dim_norm:
                        df_rad = pd.DataFrame({"Dimensi": list(dim_norm.keys()), "Skor_0_100": list(dim_norm.values())})
                        fig_rad = px.line_polar(df_rad, r="Skor_0_100", theta="Dimensi", line_close=True, title="Profil 4 Dimensi Fuzzy (C1-C4)")
                        fig_rad.update_traces(fill="toself", line_color="#2563EB")
                        st.plotly_chart(fig_rad, use_container_width=True)
                    st.info(f"**Keterangan:** {ev['keterangan']} | **Verifikasi:** {me.get('status_verifikasi', '-')}")
                if not df_sk_me.empty:
                    st.success(f"🎉 Selamat! Anda tercantum dalam SK Nomor **{df_sk_me.iloc[0]['nomor_sk']}**.")


# ==============================================================================
# PORTAL 3: PORTAL OPERATOR KEMAHASISWAAN
# ==============================================================================
elif selected_portal == "📋 Portal Operator Kemahasiswaan":
    st.subheader("📋 Portal Operator Kemahasiswaan")
    if render_role_auth_box("operator", "Portal Operator Kemahasiswaan"):
        portal_data = load_portal_data(str(DB_FILE))
        df_all_op = portal_data["pub"]

        if not df_all_op.empty:
            df_ranked = terapkan_ranking_tie_breaking(
                df_all_op.rename(columns={"skor_pakar": "Skor_Pakar", "indeks_fuzzy": "Indeks_Fuzzy", "kategori_keputusan": "Kategori_FDSS", "flag_gugur": "Flag_Gugur"})
            )
        else:
            df_ranked = pd.DataFrame()

        t_verif, t_whatif, t_nom, t_imp = st.tabs([
            "✅ Verifikasi Berkas Lapangan",
            "🎚️ Simulasi What-If Analysis",
            "🏅 Ekspor Nominasi (calon_penerima)",
            "📂 Import Massal Excel",
        ])

        with t_verif:
            if df_ranked.empty:
                st.info("Data pendaftar kosong.")
            else:
                cols_show = ["Peringkat", "no_pendaftaran", "nama_siswa", "prodi", "desil_dtsen", "jarak_pusat_kota", "Skor_Pakar", "Indeks_Fuzzy", "Status_Kelayakan", "status_verifikasi"]
                st.dataframe(df_ranked[cols_show], use_container_width=True, hide_index=True)

                st.markdown("#### Form Verifikasi Lapangan / Visitasi Rumah")
                c1, c2, c3 = st.columns([1.2, 1, 1.5])
                with c1:
                    pilih_id = st.selectbox("Pilih No. Pendaftaran:", df_ranked["no_pendaftaran"].tolist())
                with c2:
                    status_v = st.selectbox("Status Verifikasi:", ["Terverifikasi", "Perlu Visitasi Rumah", "Berkas Tidak Valid", "Menunggu Verifikasi"])
                with c3:
                    catatan_v = st.text_input("Catatan Operator:", value="Dokumen fisik, DTSEN, & kondisi rumah sesuai")
                if st.button("💾 Simpan Status Verifikasi", use_container_width=True):
                    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    with sqlite_wal_connection(str(DB_FILE)) as conn:
                        conn.execute(
                            "UPDATE calon_pendaftar SET status_verifikasi = ?, catatan_operator = ?, updated_at = ? WHERE no_pendaftaran = ?",
                            (status_v, catatan_v, now_str, pilih_id),
                        )
                    invalidate_app_caches()
                    st.success(f"Verifikasi untuk {pilih_id} berhasil diperbarui.")
                    st.rerun()

        with t_whatif:
            st.markdown("#### 🎚️ Simulasi What-If Ambang Batas `fuzzy_membership` & Kuota")
            if df_ranked.empty:
                st.info("Belum ada data untuk disimulasikan.")
            else:
                fm = cfg["fuzzy_membership"]
                sw1, sw2, sw3, sw4 = st.columns(4)
                with sw1:
                    sim_sl = st.slider("Ambang Sangat Layak", 0.55, 0.95, float(fm["sangat_layak_min"]), 0.01)
                with sw2:
                    sim_l = st.slider("Ambang Layak", 0.35, min(0.85, sim_sl - 0.01), float(min(fm["layak_min"], sim_sl - 0.02)), 0.01)
                with sw3:
                    sim_d = st.slider("Ambang Dipertimbangkan", 0.15, min(0.65, sim_l - 0.01), float(min(fm["dipertimbangkan_min"], sim_l - 0.02)), 0.01)
                with sw4:
                    sim_kuota = st.number_input("Simulasi Kuota Lolos", min_value=1, max_value=max(1, len(df_ranked)), value=min(21, max(1, len(df_ranked))))

                df_wi = df_ranked.copy()
                def _rekat(row):
                    if row["Flag_Gugur"]:
                        return "TIDAK MEMENUHI SYARAT"
                    v = float(row["Indeks_Fuzzy"])
                    if v >= sim_sl:
                        return "SANGAT LAYAK"
                    if v >= sim_l:
                        return "LAYAK"
                    if v >= sim_d:
                        return "DIPERTIMBANGKAN"
                    return "KURANG LAYAK"

                df_wi["Kategori_Simulasi"] = df_wi.apply(_rekat, axis=1)
                lolos_sl = int((df_wi["Kategori_Simulasi"] == "SANGAT LAYAK").sum())
                lolos_layak = int(df_wi["Kategori_Simulasi"].isin(["SANGAT LAYAK", "LAYAK"]).sum())
                zona_abu = int((df_wi["Kategori_Simulasi"] == "DIPERTIMBANGKAN").sum())
                terpilih_kuota = df_wi[(~df_wi["Flag_Gugur"]) & (df_wi["Indeks_Fuzzy"] >= sim_l)].head(int(sim_kuota))

                wm1, wm2, wm3, wm4 = st.columns(4)
                wm1.metric("Sangat Layak (Simulasi)", lolos_sl, delta=lolos_sl - int((df_ranked["Kategori_FDSS"] == "SANGAT LAYAK").sum()))
                wm2.metric("Total Layak + Sangat Layak", lolos_layak, delta=lolos_layak - int(df_ranked["Kategori_FDSS"].isin(["SANGAT LAYAK", "LAYAK"]).sum()))
                wm3.metric("Zona Abu-Abu (Visitasi)", zona_abu)
                wm4.metric("Masuk Kuota Lolos", len(terpilih_kuota))

                fig_wi = px.bar(
                    df_wi["Kategori_Simulasi"].value_counts().reset_index(),
                    x="Kategori_Simulasi",
                    y="count",
                    color="Kategori_Simulasi",
                    text_auto=True,
                    title="Dampak Perubahan Ambang Fuzzy Terhadap Distribusi Kategori (Real-Time)",
                )
                fig_wi.update_layout(showlegend=False)
                st.plotly_chart(fig_wi, use_container_width=True)

        with t_nom:
            st.markdown("#### Ekspor Kandidat Terverifikasi ke Tabel `calon_penerima`")
            kandidat_verif = df_ranked[(df_ranked["status_verifikasi"] == "Terverifikasi") & (~df_ranked["Flag_Gugur"])] if not df_ranked.empty else pd.DataFrame()
            st.write(f"Kandidat berstatus **Terverifikasi** & lolos administrasi: **{len(kandidat_verif)}** mahasiswa.")
            if st.button("🏅 Sinkronkan & Ekspor ke Tabel calon_penerima", use_container_width=True) and not kandidat_verif.empty:
                now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                with sqlite_wal_connection(str(DB_FILE)) as conn:
                    conn.execute("DELETE FROM calon_penerima")
                    for _, r in kandidat_verif.iterrows():
                        conn.execute(
                            """
                            INSERT OR REPLACE INTO calon_penerima (
                                no_pendaftaran, nama_siswa, prodi, indeks_fuzzy, peringkat_prodi,
                                diverifikasi_oleh, tanggal_nominasi, status_rekomendasi
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'Direkomendasikan')
                            """,
                            (r["no_pendaftaran"], r["nama_siswa"], r["prodi"], float(r["Indeks_Fuzzy"]), int(r["Peringkat"]), st.session_state.username, now_str),
                        )
                invalidate_app_caches()
                st.success(f"{len(kandidat_verif)} kandidat berhasil diekspor ke tabel `calon_penerima`!")

            df_nom_db = load_portal_data(str(DB_FILE))["nom"]
            st.dataframe(df_nom_db, use_container_width=True, hide_index=True)

        with t_imp:
            up_file = st.file_uploader("Unggah File Excel Pendaftar (.xlsx)", type=["xlsx"])
            if up_file and st.button("🚀 Bersihkan & Evaluasi Massal"):
                df_u_raw = pd.read_excel(up_file)
                df_u_clean, rep_u = profile_and_clean_dataset(df_u_raw)
                now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                with sqlite_wal_connection(str(DB_FILE)) as conn:
                    for i, r in df_u_clean.iterrows():
                        no_p = str(r.get("No_Pendaftaran", r.get("No. Pendaftaran", f"IMP-{i+1}")))
                        res = evaluate_applicant(r, cfg)
                        conn.execute(
                            """
                            INSERT OR REPLACE INTO calon_pendaftar (
                                no_pendaftaran, nik, nama_siswa, asal_sekolah, prodi, aktif_dtsen, desil_dtsen,
                                no_kip, no_kks, pekerjaan_ayah, pekerjaan_ibu, penghasilan_ayah, penghasilan_ibu,
                                kepemilikan_rumah, sumber_listrik, luas_tanah, luas_bangunan, sumber_air, mck,
                                prestasi_siswa, jumlah_tanggungan, jarak_pusat_kota, status_verifikasi, updated_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'Menunggu Verifikasi', ?)
                            """,
                            (
                                no_p, str(r.get("NIK", "-")), str(r.get("Nama Siswa", "-")), str(r.get("Asal Sekolah", "-")),
                                str(r.get("Pilihan Prodi 1", "-")), str(r.get("Aktif DTSEN", "-")), str(r.get("Desil DTSEN", "-")),
                                str(r.get("No. KIP", "-")), str(r.get("No. KKS", "-")), str(r.get("Pekerjaan Ayah", "-")),
                                str(r.get("Pekerjaan Ibu", "-")), str(r.get("Penghasilan Ayah", "-")), str(r.get("Penghasilan Ibu", "-")),
                                str(r.get("Kepemilikan Rumah", "-")), str(r.get("Sumber Listrik", "-")), str(r.get("Luas Tanah", "-")),
                                str(r.get("Luas Bangunan", "-")), str(r.get("Sumber Air", "-")), str(r.get("MCK", "-")),
                                str(r.get("Prestasi Siswa", "-")), str(r.get("Jumlah Tanggungan", "-")),
                                float(r.get("Jarak Pusat Kota (KM)", 10.0)), now_str,
                            ),
                        )
                        conn.execute(
                            """
                            INSERT OR REPLACE INTO hasil_evaluasi_fdss (
                                no_pendaftaran, skor_pakar, indeks_fuzzy, kategori_keputusan,
                                flag_gugur, keterangan, rincian_json, evaluated_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (no_p, res["Skor_Pakar"], res["Indeks_Fuzzy"], res["Kategori_Keputusan"], 1 if res["Flag_Gugur"] else 0, res["Keterangan"], json.dumps(res["Detail_Poin"]), now_str),
                        )
                invalidate_app_caches()
                st.success(f"Import & cleaning selesai: {rep_u['rows_after']} baris (NaN: {rep_u['total_nan_before']} → {rep_u['total_nan_after']}).")
                st.rerun()


# ==============================================================================
# PORTAL 4: PORTAL ADMINISTRATOR UTAMA
# ==============================================================================
elif selected_portal == "🛡️ Portal Administrator":
    st.subheader("🛡️ Portal Administrator Utama")
    if render_role_auth_box("admin", "Portal Administrator Utama"):
        st.warning(
            "⚠️ **Catatan Streamlit Cloud:** Perubahan data, konfigurasi, dan file pada filesystem Streamlit Cloud bersifat sementara "
            "dan akan hilang saat aplikasi *restart/reboot*. Gunakan tombol **Unduh Backup / Ekspor** di bawah untuk menyimpan perubahan secara permanen."
        )

        t_adm_cfg, t_adm_sk, t_adm_audit = st.tabs([
            "⚙️ Editor Bobot & Batch Re-Evaluation",
            "📜 Penerbitan SK (penetapan_final)",
            "🛡️ Audit Trail, Unduh Backup & Ekspor",
        ])

        with t_adm_cfg:
            st.markdown("#### Editor Visual `rules_config.json` (Auto-Backup ke `05_SISTEM_UPDATE_AMAN`)")
            c_a, c_b, c_c = st.columns(3)
            with c_a:
                b_dtsen = st.number_input("Bobot Aktif DTSEN", value=int(cfg["bobot_khusus"]["aktif_dtsen"]), min_value=0)
                b_kip = st.number_input("Bobot No. KIP", value=int(cfg["bobot_khusus"]["no_kip"]), min_value=0)
                b_kks = st.number_input("Bobot No. KKS", value=int(cfg["bobot_khusus"]["no_kks"]), min_value=0)
                d1 = st.number_input("Bobot Desil 1", value=int(cfg["bobot_khusus"]["desil"]["1"]), min_value=0)
                d2 = st.number_input("Bobot Desil 2", value=int(cfg["bobot_khusus"]["desil"]["2"]), min_value=0)
                d3 = st.number_input("Bobot Desil 3", value=int(cfg["bobot_khusus"]["desil"]["3"]), min_value=0)
                d4 = st.number_input("Bobot Desil 4", value=int(cfg["bobot_khusus"]["desil"]["4"]), min_value=0)
            with c_b:
                m_pek_a = st.number_input("Pengali Pekerjaan Ayah", value=float(cfg["bobot_kriteria"]["pekerjaan_ayah"]), min_value=0.1, step=0.1)
                m_pek_i = st.number_input("Pengali Pekerjaan Ibu", value=float(cfg["bobot_kriteria"]["pekerjaan_ibu"]), min_value=0.1, step=0.1)
                m_peng_a = st.number_input("Pengali Penghasilan Ayah", value=float(cfg["bobot_kriteria"]["penghasilan_ayah"]), min_value=0.1, step=0.1)
                m_peng_i = st.number_input("Pengali Penghasilan Ibu", value=float(cfg["bobot_kriteria"]["penghasilan_ibu"]), min_value=0.1, step=0.1)
                m_jarak = st.number_input("Pengali Jarak Pusat Kota (KM)", value=float(cfg["bobot_kriteria"]["jarak_pusat_kota"]), min_value=0.1, step=0.1)
            with c_c:
                f_sl = st.slider("Batas Minimum Sangat Layak", 0.55, 0.95, float(cfg["fuzzy_membership"]["sangat_layak_min"]), 0.01)
                f_l = st.slider("Batas Minimum Layak", 0.35, 0.80, float(cfg["fuzzy_membership"]["layak_min"]), 0.01)
                f_d = st.slider("Batas Minimum Dipertimbangkan", 0.15, 0.60, float(cfg["fuzzy_membership"]["dipertimbangkan_min"]), 0.01)

            col_btn1, col_btn2 = st.columns(2)
            with col_btn1:
                if st.button("💾 Simpan Config (Auto-Backup) & Batch Re-Evaluation", use_container_width=True):
                    backup_path = backup_config_and_db(reason="admin_edit")
                    cfg["bobot_khusus"]["aktif_dtsen"] = int(b_dtsen)
                    cfg["bobot_khusus"]["no_kip"] = int(b_kip)
                    cfg["bobot_khusus"]["no_kks"] = int(b_kks)
                    cfg["bobot_khusus"]["desil"] = {"1": int(d1), "2": int(d2), "3": int(d3), "4": int(d4)}
                    cfg["bobot_kriteria"]["pekerjaan_ayah"] = float(m_pek_a)
                    cfg["bobot_kriteria"]["pekerjaan_ibu"] = float(m_pek_i)
                    cfg["bobot_kriteria"]["penghasilan_ayah"] = float(m_peng_a)
                    cfg["bobot_kriteria"]["penghasilan_ibu"] = float(m_peng_i)
                    cfg["bobot_kriteria"]["jarak_pusat_kota"] = float(m_jarak)
                    cfg["fuzzy_membership"] = {"sangat_layak_min": float(f_sl), "layak_min": float(f_l), "dipertimbangkan_min": float(f_d)}
                    cfg["last_updated"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                        json.dump(cfg, f, indent=4)

                    res_re = batch_re_evaluate_db(str(DB_FILE), cfg, triggered_by=st.session_state.username, force=True)
                    invalidate_app_caches()
                    st.success(f"Config dicadangkan ke `{backup_path.name}` & {res_re['count']} pendaftar dievaluasi ulang ({res_re['timestamp']}).")
            with col_btn2:
                if st.button("🔄 Jalankan Batch Re-Evaluation Sekarang", use_container_width=True):
                    res_re = batch_re_evaluate_db(str(DB_FILE), cfg, triggered_by=st.session_state.username, force=True)
                    invalidate_app_caches()
                    st.success(f"Batch Re-Evaluation selesai untuk {res_re['count']} pendaftar pada {res_re['timestamp']}.")

        with t_adm_sk:
            with sqlite_wal_connection(str(DB_FILE)) as conn:
                df_kandidat_siap = pd.read_sql_query(
                    """
                    SELECT c.no_pendaftaran, c.nama_siswa, p.asal_sekolah, c.prodi, c.indeks_fuzzy
                    FROM calon_penerima c
                    JOIN calon_pendaftar p ON c.no_pendaftaran = p.no_pendaftaran
                    ORDER BY c.indeks_fuzzy DESC
                    """,
                    conn,
                )
            c_sk1, c_sk2 = st.columns(2)
            with c_sk1:
                nomor_sk_input = st.text_input("Nomor SK Rektor:", value="SK/042/UNIVED-KIP/2026")
            with c_sk2:
                kuota_input = st.number_input("Jumlah Kuota Penerima:", min_value=1, max_value=500, value=min(21, max(1, len(df_kandidat_siap))))

            if st.button("🏅 Terbitkan SK ke Tabel penetapan_final", use_container_width=True):
                if df_kandidat_siap.empty:
                    st.warning("Belum ada calon penerima di tabel calon_penerima.")
                else:
                    terpilih = df_kandidat_siap.head(int(kuota_input))
                    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    with sqlite_wal_connection(str(DB_FILE)) as conn:
                        conn.execute("DELETE FROM penetapan_final")
                        for _, r in terpilih.iterrows():
                            conn.execute(
                                """
                                INSERT INTO penetapan_final (
                                    nomor_sk, no_pendaftaran, nama_siswa, asal_sekolah, prodi,
                                    indeks_fuzzy, status_penetapan, ditetapkan_oleh, tanggal_penetapan
                                ) VALUES (?, ?, ?, ?, ?, ?, 'DITETAPKAN SEBAGAI PENERIMA KIP KULIAH', ?, ?)
                                """,
                                (nomor_sk_input, r["no_pendaftaran"], r["nama_siswa"], r["asal_sekolah"], r["prodi"], float(r["indeks_fuzzy"]), st.session_state.username, now_str),
                            )
                    invalidate_app_caches()
                    st.success(f"{len(terpilih)} mahasiswa ditetapkan dalam SK `{nomor_sk_input}`.")
                    st.rerun()

        with t_adm_audit:
            with sqlite_wal_connection(str(DB_FILE)) as conn:
                df_audit = pd.read_sql_query("SELECT * FROM audit_config_sync ORDER BY id DESC LIMIT 20", conn)
                df_exp = pd.read_sql_query(
                    """
                    SELECT p.*, e.skor_pakar, e.indeks_fuzzy, e.kategori_keputusan, f.nomor_sk, f.status_penetapan
                    FROM calon_pendaftar p
                    LEFT JOIN hasil_evaluasi_fdss e ON p.no_pendaftaran = e.no_pendaftaran
                    LEFT JOIN penetapan_final f ON p.no_pendaftaran = f.no_pendaftaran
                    """,
                    conn,
                )
            st.markdown("#### Riwayat Sinkronisasi Hash `rules_config.json` & Evaluasi Massal")
            st.dataframe(df_audit, use_container_width=True, hide_index=True)

            st.markdown("#### 💾 Unduh Backup & Ekspor Permanen")
            dl1, dl2, dl3 = st.columns(3)
            with dl1:
                if CONFIG_PATH.exists():
                    st.download_button(
                        "⬇️ Unduh rules_config.json",
                        data=CONFIG_PATH.read_bytes(),
                        file_name=f"rules_config_{datetime.now().strftime('%Y%m%d_%H%M')}.json",
                        mime="application/json",
                        use_container_width=True,
                    )
            with dl2:
                if DB_FILE.exists():
                    with sqlite_wal_connection(str(DB_FILE)) as chk_conn:
                        chk_conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
                    st.download_button(
                        "🛡️ Unduh Database SQLite (.db)",
                        data=DB_FILE.read_bytes(),
                        file_name=f"Backup_KIP_Unived_{datetime.now().strftime('%Y%m%d_%H%M')}.db",
                        use_container_width=True,
                    )
            with dl3:
                buf_xlsx = io.BytesIO()
                with pd.ExcelWriter(buf_xlsx, engine="openpyxl") as writer:
                    df_exp.to_excel(writer, index=False, sheet_name="Database_Lengkap_KIP")
                st.download_button(
                    "📥 Ekspor Laporan Lengkap (.xlsx)",
                    data=buf_xlsx.getvalue(),
                    file_name=f"Laporan_Final_KIP_Unived_{datetime.now().strftime('%Y%m%d_%H%M')}.xlsx",
                    use_container_width=True,
                )

            backup_files = sorted(BACKUP_AUTO_DIR.glob("rules_config_*"), reverse=True) if BACKUP_AUTO_DIR.exists() else []
            st.markdown(f"**Arsip Auto-Backup Lokal (`05_SISTEM_UPDATE_AMAN/backup_otomatis`):** {len(backup_files)} berkas konfigurasi")
            if backup_files:
                latest_bkp = backup_files[0]
                st.download_button(
                    f"📦 Unduh Backup Config Terbaru ({latest_bkp.name})",
                    data=latest_bkp.read_bytes(),
                    file_name=latest_bkp.name,
                    mime="application/json",
                )
