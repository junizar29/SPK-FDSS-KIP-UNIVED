import os
import shutil
import sqlite3
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, "database_kip.db")
BACKUP_DIR = os.path.join(BASE_DIR, "backup_otomatis")
DEPLOY_DIR = os.path.abspath(os.path.join(BASE_DIR, ".."))

def jalankan_safe_update():
    os.makedirs(BACKUP_DIR, exist_ok=True)
    if os.path.exists(DB_PATH):
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_target = os.path.join(BACKUP_DIR, f"backup_sebelum_update_{ts}.db")
        shutil.copy2(DB_PATH, backup_target)
        print(f"[BACKUP AMAN] Database dicadangkan ke: {backup_target}")

        with sqlite3.connect(DB_PATH, timeout=30) as conn:
            cur = conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA table_info(calon_pendaftar)")
            cols = [c[1] for c in cur.fetchall()]
            if "jalur_seleksi" not in cols:
                cur.execute("ALTER TABLE calon_pendaftar ADD COLUMN jalur_seleksi TEXT DEFAULT 'Reguler KIP'")
                conn.commit()
                print("[MIGRASI AMAN] Kolom 'jalur_seleksi' ditambahkan tanpa menghapus data lama.")
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        conn.close()

        shutil.copy2(DB_PATH, os.path.join(DEPLOY_DIR, "data_kip_persisten.db"))
        print("[SINKRONISASI] Database terbaru disinkronkan ke folder deploy.")

if __name__ == "__main__":
    jalankan_safe_update()
