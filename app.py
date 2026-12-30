import csv
import io
import os
import secrets
import sqlite3
import tempfile
from datetime import datetime, timedelta
from urllib.parse import quote
from dotenv import load_dotenv
from flask import (
    Flask,
    Response,
    after_this_request,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from werkzeug.utils import secure_filename

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(BASE_DIR, ".env"), override=True)

try:
    import pymysql
    from pymysql.cursors import DictCursor
except ImportError:
    pymysql = None
    DictCursor = None

try:
    import cloudinary
    import cloudinary.uploader
except ImportError:
    cloudinary = None

try:
    from PIL import Image, ImageOps
except ImportError:
    Image = None
    ImageOps = None

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

app = Flask(__name__)

# --- 1. Environment-Based Security & Roles ---
SECRET_KEY = os.environ.get("SECRET_KEY", "").strip()
ADMIN_USERNAME = os.environ.get("VILLAGE_ADMIN_USER", "").strip()
ADMIN_PASSWORD = os.environ.get("VILLAGE_ADMIN_PASS", "").strip()

if not (SECRET_KEY and ADMIN_USERNAME and ADMIN_PASSWORD):
    raise RuntimeError(
        "Missing required env vars: SECRET_KEY, VILLAGE_ADMIN_USER, and VILLAGE_ADMIN_PASS must be set."
    )

CLERK_USERNAME = os.environ.get("CLERK_USER", ADMIN_USERNAME).strip()
CLERK_PASSWORD = os.environ.get("CLERK_PASS", ADMIN_PASSWORD)
SARPANCH_USERNAME = os.environ.get("SARPANCH_USER", ADMIN_USERNAME).strip()
SARPANCH_PASSWORD = os.environ.get("SARPANCH_PASS", ADMIN_PASSWORD)

try:
    APPROVAL_THRESHOLD = float(os.environ.get("APPROVAL_THRESHOLD", "10000"))
except ValueError:
    APPROVAL_THRESHOLD = 10000.0

VILLAGE_UPI_ID = os.environ.get("VILLAGE_UPI_ID", "devichintapadu@sbi").strip()
VILLAGE_UPI_NAME = os.environ.get("VILLAGE_UPI_NAME", "Devi Chintapadu Village Treasure").strip()

app.secret_key = SECRET_KEY
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"

VILLAGE_NAME = "Devi Chintapadu"
UPLOAD_FOLDER = os.path.join(BASE_DIR, "static", "receipts")
BANNER_FOLDER = os.path.join(BASE_DIR, "static", "banners")
FONT_FOLDER = os.path.join(BASE_DIR, "static", "fonts")
TELUGU_FONT_PATH = os.environ.get(
    "TELUGU_FONT_PATH",
    os.path.join(FONT_FOLDER, "NotoSansTelugu-Regular.ttf"),
)

if os.path.isfile(UPLOAD_FOLDER):
    raise RuntimeError(f"{UPLOAD_FOLDER} is a file, not a directory. Delete or rename it.")
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
os.makedirs(BANNER_FOLDER, exist_ok=True)
os.makedirs(FONT_FOLDER, exist_ok=True)

app.config["UPLOAD_FOLDER"] = UPLOAD_FOLDER
app.config["BANNER_FOLDER"] = BANNER_FOLDER
app.config["MAX_CONTENT_LENGTH"] = 25 * 1024 * 1024  # 25 MB for photos/short videos

SQLITE_PATH = os.path.join(BASE_DIR, "village.db")
ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "webp", "pdf"}
IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "webp"}
VIDEO_EXTENSIONS = {"mp4", "webm", "ogg", "mov"}
BANNER_EXTENSIONS = IMAGE_EXTENSIONS | VIDEO_EXTENSIONS
CATEGORIES = [
    "Roads", "Water", "Electricity", "Festival",
    "Education", "Sanitation", "Auction/Profit", "General",
]

# --- 2. Database & Persistent Upload Config ---
MYSQL_HOST = os.environ.get("MYSQL_HOST", "").strip()
try:
    MYSQL_PORT = int(os.environ.get("MYSQL_PORT", "3306"))
except ValueError:
    MYSQL_PORT = 3306
MYSQL_USER = os.environ.get("MYSQL_USER", "").strip()
MYSQL_PASSWORD = os.environ.get("MYSQL_PASSWORD", "")
MYSQL_DB = os.environ.get("MYSQL_DB", "").strip()
USE_MYSQL = bool(MYSQL_HOST and MYSQL_USER and MYSQL_DB and pymysql)

CLOUDINARY_URL = os.environ.get("CLOUDINARY_URL", "").strip()
USE_CLOUDINARY = bool(CLOUDINARY_URL and cloudinary)

RESET_TOKEN_TTL_MINUTES = 30


def allowed_file(filename: str) -> bool:
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


def allowed_image(filename: str) -> bool:
    return "." in filename and filename.rsplit(".", 1)[1].lower() in IMAGE_EXTENSIONS


def allowed_banner(filename: str) -> bool:
    return "." in filename and filename.rsplit(".", 1)[1].lower() in BANNER_EXTENSIONS


def _delete_local_media(folder: str, ref: str):
    """Safely remove a local uploaded file if ref is not a remote URL."""
    if not ref:
        return
    clean = str(ref).strip()
    if not clean or clean.startswith("http://") or clean.startswith("https://"):
        return
    safe_name = os.path.basename(clean)
    if not safe_name:
        return
    full_path = os.path.abspath(os.path.join(folder, safe_name))
    folder_abs = os.path.abspath(folder)
    if full_path.startswith(folder_abs + os.sep) and os.path.isfile(full_path):
        try:
            os.remove(full_path)
        except OSError as exc:
            app.logger.warning("Failed to delete orphan file %s: %s", full_path, exc)


def compress_image(file_storage, max_dim: int = 1280, quality: int = 75):
    """Resize and compress uploaded phone photos for fast village mobile loading."""
    if not Image:
        return None
    try:
        file_storage.stream.seek(0)
        img = Image.open(file_storage.stream)
        if ImageOps:
            img = ImageOps.exif_transpose(img)
        if img.mode in ("RGBA", "P", "LA"):
            bg = Image.new("RGB", img.size, (255, 255, 255))
            alpha = img.convert("RGBA").split()[-1]
            bg.paste(img.convert("RGBA"), mask=alpha)
            img = bg
        else:
            img = img.convert("RGB")
        img.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
        out = io.BytesIO()
        img.save(out, format="JPEG", quality=quality, optimize=True)
        out.seek(0)
        return out
    except Exception:
        file_storage.stream.seek(0)
        return None


def upload_receipt(file_storage) -> str:
    ext = file_storage.filename.rsplit(".", 1)[1].lower() if "." in file_storage.filename else ""
    compressed = compress_image(file_storage) if ext in IMAGE_EXTENSIONS else None

    if USE_CLOUDINARY:
        upload_source = compressed if compressed is not None else file_storage
        res = cloudinary.uploader.upload(
            upload_source,
            folder="devi_chintapadu_receipts",
            resource_type="auto",
        )
        return res["secure_url"]

    base_name = secure_filename(file_storage.filename.rsplit(".", 1)[0]) or "receipt"
    if compressed is not None:
        safe_name = f"{int(datetime.now().timestamp())}_{base_name}.jpg"
        with open(os.path.join(app.config["UPLOAD_FOLDER"], safe_name), "wb") as f:
            f.write(compressed.read())
        return safe_name

    safe_name = f"{int(datetime.now().timestamp())}_{secure_filename(file_storage.filename)}"
    file_storage.stream.seek(0)
    file_storage.save(os.path.join(app.config["UPLOAD_FOLDER"], safe_name))
    return safe_name


def upload_banner_media(file_storage):
    """Save a festival/wish banner image or video and return (media_type, media_ref)."""
    ext = file_storage.filename.rsplit(".", 1)[1].lower() if "." in file_storage.filename else ""
    media_type = "video" if ext in VIDEO_EXTENSIONS else "image"
    compressed = compress_image(file_storage, max_dim=1600, quality=80) if media_type == "image" else None

    if USE_CLOUDINARY:
        upload_source = compressed if compressed is not None else file_storage
        res = cloudinary.uploader.upload(
            upload_source,
            folder="devi_chintapadu_banners",
            resource_type="video" if media_type == "video" else "image",
        )
        return media_type, res["secure_url"]

    base_name = secure_filename(file_storage.filename.rsplit(".", 1)[0]) or "banner"
    stamp = int(datetime.now().timestamp() * 1000)
    if compressed is not None:
        safe_name = f"{stamp}_{base_name}.jpg"
        with open(os.path.join(app.config["BANNER_FOLDER"], safe_name), "wb") as f:
            f.write(compressed.read())
        return media_type, safe_name

    safe_name = f"{stamp}_{secure_filename(file_storage.filename)}"
    file_storage.stream.seek(0)
    file_storage.save(os.path.join(app.config["BANNER_FOLDER"], safe_name))
    return media_type, safe_name


def get_fy_from_month(month_key: str) -> str:
    try:
        year, month = int(month_key[:4]), int(month_key[5:7])
        if month >= 4:
            return f"{year}-{str(year + 1)[-2:]}"
        return f"{year - 1}-{str(year)[-2:]}"
    except Exception:
        return "2026-27"


def fy_bounds(fy: str):
    try:
        start_year = int(fy.split("-")[0])
        return f"{start_year}-04", f"{start_year + 1}-03"
    except Exception:
        return "0000-01", "9999-12"


def get_mysql_conn():
    return pymysql.connect(
        host=MYSQL_HOST,
        port=MYSQL_PORT,
        user=MYSQL_USER,
        password=MYSQL_PASSWORD,
        database=MYSQL_DB,
        cursorclass=DictCursor,
        autocommit=False,
    )


def get_sqlite_conn():
    conn = sqlite3.connect(SQLITE_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    if USE_MYSQL:
        conn = get_mysql_conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS users (
                        id INT AUTO_INCREMENT PRIMARY KEY,
                        full_name VARCHAR(120) NOT NULL,
                        email VARCHAR(180) NOT NULL UNIQUE,
                        password VARCHAR(255) NOT NULL,
                        role VARCHAR(32) NOT NULL DEFAULT 'VIEWER',
                        reset_token VARCHAR(128),
                        reset_expires_at VARCHAR(32),
                        reset_requested_at VARCHAR(32),
                        created_at VARCHAR(32) NOT NULL
                    )
                    """
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS transactions (
                        id INT AUTO_INCREMENT PRIMARY KEY,
                        tx_type ENUM('INCOME', 'PROFIT', 'EXPENSE') NOT NULL,
                        status ENUM('PENDING', 'APPROVED') NOT NULL DEFAULT 'APPROVED',
                        title VARCHAR(200) NOT NULL,
                        category VARCHAR(80) NOT NULL,
                        amount DECIMAL(12, 2) NOT NULL,
                        description TEXT,
                        person_name VARCHAR(120) NOT NULL,
                        receipt_file VARCHAR(500),
                        before_photo VARCHAR(500),
                        after_photo VARCHAR(500),
                        location_tag VARCHAR(160),
                        month_key VARCHAR(7) NOT NULL,
                        created_at VARCHAR(32) NOT NULL,
                        approved_by VARCHAR(120),
                        INDEX idx_month_key (month_key)
                    )
                    """
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS audit_logs (
                        id INT AUTO_INCREMENT PRIMARY KEY,
                        action_type ENUM('CREATE', 'EDIT', 'DELETE', 'APPROVE') NOT NULL,
                        tx_id INT,
                        actor_user VARCHAR(120) NOT NULL,
                        details TEXT NOT NULL,
                        created_at VARCHAR(32) NOT NULL
                    )
                    """
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS villager_questions (
                        id INT AUTO_INCREMENT PRIMARY KEY,
                        tx_id INT,
                        villager_name VARCHAR(120) NOT NULL,
                        question TEXT NOT NULL,
                        reply TEXT,
                        replied_by VARCHAR(120),
                        created_at VARCHAR(32) NOT NULL,
                        replied_at VARCHAR(32)
                    )
                    """
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS announcements (
                        id INT AUTO_INCREMENT PRIMARY KEY,
                        title VARCHAR(180) NOT NULL,
                        message TEXT NOT NULL,
                        category VARCHAR(40) NOT NULL DEFAULT 'Notice',
                        is_active TINYINT(1) NOT NULL DEFAULT 1,
                        created_by VARCHAR(120) NOT NULL,
                        created_at VARCHAR(32) NOT NULL
                    )
                    """
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS wish_banners (
                        id INT AUTO_INCREMENT PRIMARY KEY,
                        title VARCHAR(180) NOT NULL,
                        subtitle VARCHAR(260),
                        media_type ENUM('image', 'video') NOT NULL DEFAULT 'image',
                        media_ref VARCHAR(500) NOT NULL,
                        is_active TINYINT(1) NOT NULL DEFAULT 1,
                        created_by VARCHAR(120) NOT NULL,
                        created_at VARCHAR(32) NOT NULL
                    )
                    """
                )
            conn.commit()
        finally:
            conn.close()
    else:
        with get_sqlite_conn() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS users (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    full_name TEXT NOT NULL,
                    email TEXT NOT NULL UNIQUE,
                    password TEXT NOT NULL,
                    role TEXT NOT NULL DEFAULT 'VIEWER',
                    reset_token TEXT,
                    reset_expires_at TEXT,
                    reset_requested_at TEXT,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS transactions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tx_type TEXT NOT NULL CHECK(tx_type IN ('INCOME', 'PROFIT', 'EXPENSE')),
                    status TEXT NOT NULL DEFAULT 'APPROVED' CHECK(status IN ('PENDING', 'APPROVED')),
                    title TEXT NOT NULL,
                    category TEXT NOT NULL,
                    amount REAL NOT NULL CHECK(amount > 0),
                    description TEXT,
                    person_name TEXT NOT NULL,
                    receipt_file TEXT,
                    before_photo TEXT,
                    after_photo TEXT,
                    location_tag TEXT,
                    month_key TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    approved_by TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    action_type TEXT NOT NULL CHECK(action_type IN ('CREATE', 'EDIT', 'DELETE', 'APPROVE')),
                    tx_id INTEGER,
                    actor_user TEXT NOT NULL,
                    details TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS villager_questions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tx_id INTEGER,
                    villager_name TEXT NOT NULL,
                    question TEXT NOT NULL,
                    reply TEXT,
                    replied_by TEXT,
                    created_at TEXT NOT NULL,
                    replied_at TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS announcements (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    message TEXT NOT NULL,
                    category TEXT NOT NULL DEFAULT 'Notice',
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_by TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS wish_banners (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    subtitle TEXT,
                    media_type TEXT NOT NULL DEFAULT 'image' CHECK(media_type IN ('image', 'video')),
                    media_ref TEXT NOT NULL,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_by TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            tx_cols = [c["name"] for c in conn.execute("PRAGMA table_info(transactions)").fetchall()]
            if "month_key" not in tx_cols:
                conn.execute("ALTER TABLE transactions ADD COLUMN month_key TEXT NOT NULL DEFAULT '2026-12'")
            if "status" not in tx_cols:
                conn.execute("ALTER TABLE transactions ADD COLUMN status TEXT NOT NULL DEFAULT 'APPROVED'")
            if "approved_by" not in tx_cols:
                conn.execute("ALTER TABLE transactions ADD COLUMN approved_by TEXT")
            if "before_photo" not in tx_cols:
                conn.execute("ALTER TABLE transactions ADD COLUMN before_photo TEXT")
            if "after_photo" not in tx_cols:
                conn.execute("ALTER TABLE transactions ADD COLUMN after_photo TEXT")
            if "location_tag" not in tx_cols:
                conn.execute("ALTER TABLE transactions ADD COLUMN location_tag TEXT")

            user_cols = [c["name"] for c in conn.execute("PRAGMA table_info(users)").fetchall()]
            if "reset_token" not in user_cols:
                conn.execute("ALTER TABLE users ADD COLUMN reset_token TEXT")
            if "reset_expires_at" not in user_cols:
                conn.execute("ALTER TABLE users ADD COLUMN reset_expires_at TEXT")
            if "reset_requested_at" not in user_cols:
                conn.execute("ALTER TABLE users ADD COLUMN reset_requested_at TEXT")
            conn.commit()


def _normalize_email(raw_email: str) -> str:
    return (raw_email or "").strip().lower()


def fetch_user_by_email(email: str):
    norm = _normalize_email(email)
    if not norm:
        return None
    if USE_MYSQL:
        conn = get_mysql_conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM users WHERE email = %s", (norm,))
                return cur.fetchone()
        finally:
            conn.close()
    with get_sqlite_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE email = ?", (norm,)).fetchone()
        return dict(row) if row else None


def fetch_user_by_reset_token(token: str):
    clean = (token or "").strip()
    if not clean:
        return None
    if USE_MYSQL:
        conn = get_mysql_conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM users WHERE reset_token = %s", (clean,))
                return cur.fetchone()
        finally:
            conn.close()
    with get_sqlite_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE reset_token = ?", (clean,)).fetchone()
        return dict(row) if row else None


def fetch_all_users():
    if USE_MYSQL:
        conn = get_mysql_conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, full_name, email, role, reset_token, reset_expires_at, reset_requested_at, created_at
                    FROM users ORDER BY id DESC
                    """
                )
                return cur.fetchall()
        finally:
            conn.close()
    with get_sqlite_conn() as conn:
        rows = conn.execute(
            """
            SELECT id, full_name, email, role, reset_token, reset_expires_at, reset_requested_at, created_at
            FROM users ORDER BY id DESC
            """
        ).fetchall()
        return [dict(r) for r in rows]


def create_user(full_name: str, email: str, password: str, role: str = "VIEWER") -> int:
    norm = _normalize_email(email)
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    if USE_MYSQL:
        conn = get_mysql_conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO users (full_name, email, password, role, created_at)
                    VALUES (%s, %s, %s, %s, %s)
                    """,
                    (full_name, norm, password, role, now_str),
                )
                user_id = cur.lastrowid
            conn.commit()
            return user_id
        finally:
            conn.close()
    with get_sqlite_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO users (full_name, email, password, role, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (full_name, norm, password, role, now_str),
        )
        conn.commit()
        return cur.lastrowid


def set_user_reset_token(email: str, token: str, expires_at: str, requested_at: str):
    norm = _normalize_email(email)
    if USE_MYSQL:
        conn = get_mysql_conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE users
                    SET reset_token=%s, reset_expires_at=%s, reset_requested_at=%s
                    WHERE email=%s
                    """,
                    (token, expires_at, requested_at, norm),
                )
            conn.commit()
        finally:
            conn.close()
    else:
        with get_sqlite_conn() as conn:
            conn.execute(
                """
                UPDATE users
                SET reset_token=?, reset_expires_at=?, reset_requested_at=?
                WHERE email=?
                """,
                (token, expires_at, requested_at, norm),
            )
            conn.commit()


def update_user_password_and_clear_token(user_id: int, new_password: str):
    if USE_MYSQL:
        conn = get_mysql_conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE users
                    SET password=%s, reset_token=NULL, reset_expires_at=NULL, reset_requested_at=NULL
                    WHERE id=%s
                    """,
                    (new_password, user_id),
                )
            conn.commit()
        finally:
            conn.close()
    else:
        with get_sqlite_conn() as conn:
            conn.execute(
                """
                UPDATE users
                SET password=?, reset_token=NULL, reset_expires_at=NULL, reset_requested_at=NULL
                WHERE id=?
                """,
                (new_password, user_id),
            )
            conn.commit()


def log_audit(action_type: str, tx_id, actor_user: str, details: str):
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    if USE_MYSQL:
        conn = get_mysql_conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO audit_logs (action_type, tx_id, actor_user, details, created_at) VALUES (%s, %s, %s, %s, %s)",
                    (action_type, tx_id, actor_user, details, now_str),
                )
            conn.commit()
        finally:
            conn.close()
    else:
        with get_sqlite_conn() as conn:
            conn.execute(
                "INSERT INTO audit_logs (action_type, tx_id, actor_user, details, created_at) VALUES (?, ?, ?, ?, ?)",
                (action_type, tx_id, actor_user, details, now_str),
            )
            conn.commit()


def fetch_transactions(month_key: str = "", approved_only: bool = False):
    if USE_MYSQL:
        conn = get_mysql_conn()
        try:
            with conn.cursor() as cur:
                clauses, params = [], []
                if month_key:
                    clauses.append("month_key = %s")
                    params.append(month_key)
                if approved_only:
                    clauses.append("status = 'APPROVED'")
                where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
                cur.execute(f"SELECT * FROM transactions {where_sql} ORDER BY id DESC", tuple(params))
                rows = cur.fetchall()
            for r in rows:
                r["amount"] = float(r["amount"])
            return rows
        finally:
            conn.close()

    with get_sqlite_conn() as conn:
        clauses, params = [], []
        if month_key:
            clauses.append("month_key = ?")
            params.append(month_key)
        if approved_only:
            clauses.append("status = 'APPROVED'")
        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = conn.execute(f"SELECT * FROM transactions {where_sql} ORDER BY id DESC", tuple(params)).fetchall()
        return [dict(r) for r in rows]


def fetch_transaction_by_id(tx_id: int):
    if USE_MYSQL:
        conn = get_mysql_conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM transactions WHERE id = %s", (tx_id,))
                row = cur.fetchone()
                if row:
                    row["amount"] = float(row["amount"])
                return row
        finally:
            conn.close()

    with get_sqlite_conn() as conn:
        row = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
        return dict(row) if row else None


def insert_transaction(payload: dict) -> int:
    params = (
        payload["tx_type"],
        payload["status"],
        payload["title"],
        payload["category"],
        payload["amount"],
        payload["description"],
        payload["person_name"],
        payload["receipt_file"],
        payload.get("before_photo"),
        payload.get("after_photo"),
        payload.get("location_tag"),
        payload["month_key"],
        payload["created_at"],
        payload.get("approved_by"),
    )
    if USE_MYSQL:
        conn = get_mysql_conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO transactions (
                        tx_type, status, title, category, amount, description, person_name,
                        receipt_file, before_photo, after_photo, location_tag, month_key, created_at, approved_by
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    params,
                )
                tx_id = cur.lastrowid
            conn.commit()
            return tx_id
        finally:
            conn.close()

    with get_sqlite_conn() as conn:
        cur = conn.execute(
            """
            INSERT INTO transactions (
                tx_type, status, title, category, amount, description, person_name,
                receipt_file, before_photo, after_photo, location_tag, month_key, created_at, approved_by
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            params,
        )
        conn.commit()
        return cur.lastrowid


def update_transaction_by_id(tx_id: int, payload: dict):
    params = (
        payload["tx_type"],
        payload["title"],
        payload["category"],
        payload["amount"],
        payload["description"],
        payload["person_name"],
        payload["month_key"],
        tx_id,
    )
    if USE_MYSQL:
        conn = get_mysql_conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE transactions
                    SET tx_type=%s, title=%s, category=%s, amount=%s, description=%s, person_name=%s, month_key=%s
                    WHERE id=%s
                    """,
                    params,
                )
            conn.commit()
        finally:
            conn.close()
    else:
        with get_sqlite_conn() as conn:
            conn.execute(
                """
                UPDATE transactions
                SET tx_type=?, title=?, category=?, amount=?, description=?, person_name=?, month_key=?
                WHERE id=?
                """,
                params,
            )
            conn.commit()


def approve_transaction_by_id(tx_id: int, approver: str):
    if USE_MYSQL:
        conn = get_mysql_conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE transactions SET status='APPROVED', approved_by=%s WHERE id=%s",
                    (approver, tx_id),
                )
            conn.commit()
        finally:
            conn.close()
    else:
        with get_sqlite_conn() as conn:
            conn.execute(
                "UPDATE transactions SET status='APPROVED', approved_by=? WHERE id=?",
                (approver, tx_id),
            )
            conn.commit()


def delete_transaction_by_id(tx_id: int):
    if USE_MYSQL:
        conn = get_mysql_conn()
        try:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM transactions WHERE id = %s", (tx_id,))
            conn.commit()
        finally:
            conn.close()
    else:
        with get_sqlite_conn() as conn:
            conn.execute("DELETE FROM transactions WHERE id = ?", (tx_id,))
            conn.commit()


def fetch_announcements(active_only: bool = False):
    if USE_MYSQL:
        conn = get_mysql_conn()
        try:
            with conn.cursor() as cur:
                if active_only:
                    cur.execute("SELECT * FROM announcements WHERE is_active = 1 ORDER BY id DESC")
                else:
                    cur.execute("SELECT * FROM announcements ORDER BY id DESC")
                return cur.fetchall()
        finally:
            conn.close()

    with get_sqlite_conn() as conn:
        if active_only:
            rows = conn.execute("SELECT * FROM announcements WHERE is_active = 1 ORDER BY id DESC").fetchall()
        else:
            rows = conn.execute("SELECT * FROM announcements ORDER BY id DESC").fetchall()
        return [dict(r) for r in rows]


def insert_announcement(title: str, message: str, category: str, created_by: str):
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    if USE_MYSQL:
        conn = get_mysql_conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO announcements (title, message, category, is_active, created_by, created_at) VALUES (%s, %s, %s, 1, %s, %s)",
                    (title, message, category, created_by, now_str),
                )
            conn.commit()
        finally:
            conn.close()
    else:
        with get_sqlite_conn() as conn:
            conn.execute(
                "INSERT INTO announcements (title, message, category, is_active, created_by, created_at) VALUES (?, ?, ?, 1, ?, ?)",
                (title, message, category, created_by, now_str),
            )
            conn.commit()


def toggle_announcement(ann_id: int):
    if USE_MYSQL:
        conn = get_mysql_conn()
        try:
            with conn.cursor() as cur:
                cur.execute("UPDATE announcements SET is_active = IF(is_active = 1, 0, 1) WHERE id = %s", (ann_id,))
            conn.commit()
        finally:
            conn.close()
    else:
        with get_sqlite_conn() as conn:
            conn.execute(
                "UPDATE announcements SET is_active = CASE WHEN is_active = 1 THEN 0 ELSE 1 END WHERE id = ?",
                (ann_id,),
            )
            conn.commit()


def delete_announcement(ann_id: int):
    if USE_MYSQL:
        conn = get_mysql_conn()
        try:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM announcements WHERE id = %s", (ann_id,))
            conn.commit()
        finally:
            conn.close()
    else:
        with get_sqlite_conn() as conn:
            conn.execute("DELETE FROM announcements WHERE id = ?", (ann_id,))
            conn.commit()


def fetch_banners(active_only: bool = False):
    if USE_MYSQL:
        conn = get_mysql_conn()
        try:
            with conn.cursor() as cur:
                if active_only:
                    cur.execute("SELECT * FROM wish_banners WHERE is_active = 1 ORDER BY id DESC")
                else:
                    cur.execute("SELECT * FROM wish_banners ORDER BY id DESC")
                return cur.fetchall()
        finally:
            conn.close()

    with get_sqlite_conn() as conn:
        if active_only:
            rows = conn.execute("SELECT * FROM wish_banners WHERE is_active = 1 ORDER BY id DESC").fetchall()
        else:
            rows = conn.execute("SELECT * FROM wish_banners ORDER BY id DESC").fetchall()
        return [dict(r) for r in rows]


def fetch_banner_by_id(banner_id: int):
    if USE_MYSQL:
        conn = get_mysql_conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM wish_banners WHERE id = %s", (banner_id,))
                return cur.fetchone()
        finally:
            conn.close()
    with get_sqlite_conn() as conn:
        row = conn.execute("SELECT * FROM wish_banners WHERE id = ?", (banner_id,)).fetchone()
        return dict(row) if row else None


def insert_banner(title: str, subtitle: str, media_type: str, media_ref: str, created_by: str):
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    if USE_MYSQL:
        conn = get_mysql_conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO wish_banners (title, subtitle, media_type, media_ref, is_active, created_by, created_at)
                    VALUES (%s, %s, %s, %s, 1, %s, %s)
                    """,
                    (title, subtitle, media_type, media_ref, created_by, now_str),
                )
            conn.commit()
        finally:
            conn.close()
    else:
        with get_sqlite_conn() as conn:
            conn.execute(
                """
                INSERT INTO wish_banners (title, subtitle, media_type, media_ref, is_active, created_by, created_at)
                VALUES (?, ?, ?, ?, 1, ?, ?)
                """,
                (title, subtitle, media_type, media_ref, created_by, now_str),
            )
            conn.commit()


def toggle_banner(banner_id: int):
    if USE_MYSQL:
        conn = get_mysql_conn()
        try:
            with conn.cursor() as cur:
                cur.execute("UPDATE wish_banners SET is_active = IF(is_active = 1, 0, 1) WHERE id = %s", (banner_id,))
            conn.commit()
        finally:
            conn.close()
    else:
        with get_sqlite_conn() as conn:
            conn.execute(
                "UPDATE wish_banners SET is_active = CASE WHEN is_active = 1 THEN 0 ELSE 1 END WHERE id = ?",
                (banner_id,),
            )
            conn.commit()


def delete_banner(banner_id: int):
    if USE_MYSQL:
        conn = get_mysql_conn()
        try:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM wish_banners WHERE id = %s", (banner_id,))
            conn.commit()
        finally:
            conn.close()
    else:
        with get_sqlite_conn() as conn:
            conn.execute("DELETE FROM wish_banners WHERE id = ?", (banner_id,))
            conn.commit()


def fetch_audit_logs(limit: int = 50):
    if USE_MYSQL:
        conn = get_mysql_conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM audit_logs ORDER BY id DESC LIMIT %s", (limit,))
                return cur.fetchall()
        finally:
            conn.close()

    with get_sqlite_conn() as conn:
        rows = conn.execute("SELECT * FROM audit_logs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]


def fetch_questions(limit: int = 50):
    if USE_MYSQL:
        conn = get_mysql_conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT * FROM villager_questions ORDER BY id DESC LIMIT %s", (limit,))
                return cur.fetchall()
        finally:
            conn.close()

    with get_sqlite_conn() as conn:
        rows = conn.execute("SELECT * FROM villager_questions ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]


def insert_question(tx_id, villager_name: str, question: str):
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    if USE_MYSQL:
        conn = get_mysql_conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO villager_questions (tx_id, villager_name, question, created_at) VALUES (%s, %s, %s, %s)",
                    (tx_id, villager_name, question, now_str),
                )
            conn.commit()
        finally:
            conn.close()
    else:
        with get_sqlite_conn() as conn:
            conn.execute(
                "INSERT INTO villager_questions (tx_id, villager_name, question, created_at) VALUES (?, ?, ?, ?)",
                (tx_id, villager_name, question, now_str),
            )
            conn.commit()


def reply_question_by_id(q_id: int, reply_text: str, replied_by: str):
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    if USE_MYSQL:
        conn = get_mysql_conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE villager_questions SET reply=%s, replied_by=%s, replied_at=%s WHERE id=%s",
                    (reply_text, replied_by, now_str, q_id),
                )
            conn.commit()
        finally:
            conn.close()
    else:
        with get_sqlite_conn() as conn:
            conn.execute(
                "UPDATE villager_questions SET reply=?, replied_by=?, replied_at=? WHERE id=?",
                (reply_text, replied_by, now_str, q_id),
            )
            conn.commit()


def fetch_available_months():
    rows = fetch_transactions()
    months = sorted({r["month_key"] for r in rows if r.get("month_key")}, reverse=True)
    current_month = datetime.now().strftime("%Y-%m")
    if current_month not in months:
        months.insert(0, current_month)
    return months


def fetch_available_fys(months):
    fys = sorted({get_fy_from_month(m) for m in months}, reverse=True)
    current_fy = get_fy_from_month(datetime.now().strftime("%Y-%m"))
    if current_fy not in fys:
        fys.insert(0, current_fy)
    return fys


def calculate_summary(rows):
    approved = [r for r in rows if r.get("status", "APPROVED") == "APPROVED"]
    total_income = sum(float(r["amount"]) for r in approved if r["tx_type"] == "INCOME")
    total_profit = sum(float(r["amount"]) for r in approved if r["tx_type"] == "PROFIT")
    total_expense = sum(float(r["amount"]) for r in approved if r["tx_type"] == "EXPENSE")
    pending_expense = sum(float(r["amount"]) for r in rows if r["tx_type"] == "EXPENSE" and r.get("status") == "PENDING")
    return {
        "total_income": total_income,
        "total_profit": total_profit,
        "total_expense": total_expense,
        "pending_expense": pending_expense,
        "balance": (total_income + total_profit) - total_expense,
    }


def resolve_role(username: str, password: str):
    if secrets.compare_digest(username, SARPANCH_USERNAME) and secrets.compare_digest(password, SARPANCH_PASSWORD):
        return "SARPANCH"
    if secrets.compare_digest(username, CLERK_USERNAME) and secrets.compare_digest(password, CLERK_PASSWORD):
        return "CLERK"
    if secrets.compare_digest(username, ADMIN_USERNAME) and secrets.compare_digest(password, ADMIN_PASSWORD):
        return "SARPANCH"
    return None


def parse_positive_int(raw_value: str) -> int:
    try:
        val = int(raw_value)
        return val if val > 0 else 0
    except (TypeError, ValueError):
        return 0


def build_monthly_whatsapp_digest(month_key: str) -> str:
    all_approved = fetch_transactions(approved_only=True)
    before_rows = [r for r in all_approved if r.get("month_key", "") < month_key]
    month_rows = [r for r in all_approved if r.get("month_key") == month_key]

    opening = calculate_summary(before_rows)["balance"]
    ms = calculate_summary(month_rows)
    closing = opening + ms["balance"]

    return (
        f"*{VILLAGE_NAME} — Monthly Fund Summary ({month_key})*\n"
        f"Opening Balance: ₹{opening:,.2f}\n"
        f"Total Income/Grants: +₹{ms['total_income']:,.2f}\n"
        f"Village Profit: +₹{ms['total_profit']:,.2f}\n"
        f"Total Expenses: -₹{ms['total_expense']:,.2f}\n"
        f"*Closing Balance: ₹{closing:,.2f}*\n"
        f"Transactions this month: {len(month_rows)}"
    )


def _register_telugu_font() -> str:
    """Register bundled Noto Sans Telugu if present; otherwise fall back to Helvetica."""
    font_name = "NotoSansTelugu"
    if font_name in pdfmetrics.getRegisteredFontNames():
        return font_name
    if os.path.isfile(TELUGU_FONT_PATH):
        try:
            pdfmetrics.registerFont(TTFont(font_name, TELUGU_FONT_PATH))
            return font_name
        except Exception as exc:
            app.logger.warning("Telugu TTF load failed (%s): %s", TELUGU_FONT_PATH, exc)
    return "Helvetica"


def _pdf_labels(lang: str):
    if lang == "te":
        return {
            "title": f"{VILLAGE_NAME} గ్రామ సభ — నిధి నివేదిక",
            "income": "ఆదాయం",
            "profit": "లాభం",
            "expense": "ఖర్చు",
            "balance": "నిల్వ",
            "cols": ["తేదీ", "రకం", "విభాగం", "వివరం", "మొత్తం (Rs.)", "నిర్వహణ"],
        }
    return {
        "title": f"{VILLAGE_NAME} Gram Sabha — Fund Report",
        "income": "Income",
        "profit": "Profit",
        "expense": "Expenses",
        "balance": "Balance",
        "cols": ["Date", "Type", "Category", "Title", "Amount (Rs.)", "By"],
    }


@app.route("/")
def public_ledger():
    if not session.get("admin_user"):
        return redirect(url_for("login"))

    category = request.args.get("category", "All")
    tx_type = request.args.get("type", "All")
    month = request.args.get("month", "All")
    fy = request.args.get("fy", "All")
    search = request.args.get("q", "").strip().lower()

    all_rows = fetch_transactions()
    approved_rows = [r for r in all_rows if r.get("status", "APPROVED") == "APPROVED"]
    months = fetch_available_months()
    fys = fetch_available_fys(months)
    summary = calculate_summary(all_rows)
    questions = fetch_questions()
    announcements = fetch_announcements(active_only=True)
    banners = fetch_banners(active_only=True)

    filtered = []
    for r in approved_rows:
        if fy != "All" and get_fy_from_month(r.get("month_key", "")) != fy:
            continue
        if month != "All" and r.get("month_key") != month:
            continue
        if category != "All" and r["category"] != category:
            continue
        if tx_type != "All" and r["tx_type"] != tx_type:
            continue
        if search:
            haystack = f"{r['title']} {r['description'] or ''} {r['person_name']} {r.get('location_tag') or ''}".lower()
            if search not in haystack:
                continue
        filtered.append(r)

    upi_uri = f"upi://pay?pa={quote(VILLAGE_UPI_ID)}&pn={quote(VILLAGE_UPI_NAME)}&cu=INR"
    qr_url = f"https://api.qrserver.com/v1/create-qr-code/?size=220x220&data={quote(upi_uri)}"
    current_fy = get_fy_from_month(datetime.now().strftime("%Y-%m"))

    return render_template(
        "index.html",
        village_name=VILLAGE_NAME,
        summary=summary,
        transactions=filtered,
        months=months,
        fys=fys,
        current_fy=current_fy,
        categories=CATEGORIES,
        questions=questions,
        announcements=announcements,
        banners=banners,
        upi_id=VILLAGE_UPI_ID,
        upi_name=VILLAGE_UPI_NAME,
        upi_uri=upi_uri,
        qr_url=qr_url,
        selected_month=month,
        selected_fy=fy,
        selected_category=category,
        selected_type=tx_type,
        search=search,
    )


@app.route("/print")
def print_notice():
    month = request.args.get("month", datetime.now().strftime("%Y-%m"))
    fy = request.args.get("fy", "All")
    all_rows = fetch_transactions(approved_only=True)

    if fy != "All":
        rows = [r for r in all_rows if get_fy_from_month(r.get("month_key", "")) == fy]
        period_label = f"Financial Year {fy}"
    elif month != "All":
        rows = [r for r in all_rows if r.get("month_key") == month]
        period_label = f"Month {month}"
    else:
        rows = all_rows
        period_label = "All Months"

    summary = calculate_summary(rows)
    return render_template(
        "print.html",
        village_name=VILLAGE_NAME,
        period_label=period_label,
        summary=summary,
        transactions=rows,
        generated_at=datetime.now().strftime("%Y-%m-%d %H:%M"),
    )


@app.route("/questions", methods=["POST"])
def submit_question():
    villager_name = request.form.get("villager_name", "").strip()
    question = request.form.get("question", "").strip()
    tx_raw = request.form.get("tx_id", "").strip()
    tx_id = parse_positive_int(tx_raw) or None

    if not villager_name or not question:
        flash("Please enter your name and question.", "error")
        return redirect(url_for("public_ledger"))

    insert_question(tx_id, villager_name, question)
    flash("Your question has been submitted for the Gram Sabha / Treasurer.", "success")
    return redirect(url_for("public_ledger") + "#questions")


@app.route("/api/summary")
def api_summary():
    rows = fetch_transactions()
    return jsonify({"village": VILLAGE_NAME, **calculate_summary(rows)})


@app.route("/reports/monthly.csv")
def download_monthly_csv():
    month = request.args.get("month", datetime.now().strftime("%Y-%m"))
    rows = fetch_transactions(month_key="" if month == "All" else month, approved_only=True)

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["ID", "Month", "Date", "Type", "Category", "Title", "Amount (INR)", "Handled By", "Location", "Description", "Receipt"])
    for r in rows:
        writer.writerow([
            r["id"], r.get("month_key", ""), r["created_at"], r["tx_type"], r["category"],
            r["title"], f"{float(r['amount']):.2f}", r["person_name"], r.get("location_tag") or "",
            r.get("description") or "", r.get("receipt_file") or "",
        ])

    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename=devi_chintapadu_ledger_{month}.csv"},
    )


@app.route("/reports/monthly.pdf")
def download_monthly_pdf():
    month = request.args.get("month", datetime.now().strftime("%Y-%m"))
    lang = "te" if request.args.get("lang", "en").lower() == "te" else "en"
    labels = _pdf_labels(lang)
    font_name = _register_telugu_font() if lang == "te" else "Helvetica"
    rows = fetch_transactions(month_key="" if month == "All" else month, approved_only=True)
    summary = calculate_summary(rows)

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, topMargin=28, bottomMargin=28, leftMargin=24, rightMargin=24)
    styles = getSampleStyleSheet()
    title_style = styles["Title"].clone("TeluguTitle")
    title_style.fontName = font_name
    normal_style = styles["Normal"].clone("TeluguNormal")
    normal_style.fontName = font_name

    story = [
        Paragraph(f"<b>{labels['title']} ({month})</b>", title_style),
        Spacer(1, 8),
        Paragraph(
            f"{labels['income']}: Rs. {summary['total_income']:.2f} | {labels['profit']}: Rs. {summary['total_profit']:.2f} | "
            f"{labels['expense']}: Rs. {summary['total_expense']:.2f} | <b>{labels['balance']}: Rs. {summary['balance']:.2f}</b>",
            normal_style,
        ),
        Spacer(1, 14),
    ]
    table_data = [labels["cols"]]
    for r in rows:
        sign = "-" if r["tx_type"] == "EXPENSE" else "+"
        table_data.append([r["created_at"], r["tx_type"], r["category"], r["title"][:36], f"{sign}{float(r['amount']):.2f}", r["person_name"][:18]])

    table = Table(table_data, repeatRows=1, colWidths=[92, 62, 72, 165, 76, 80])
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1b6b4a")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, -1), font_name),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
        ("ALIGN", (4, 1), (4, -1), "RIGHT"),
    ]))
    story.append(table)
    doc.build(story)
    buf.seek(0)
    return send_file(
        buf,
        mimetype="application/pdf",
        as_attachment=True,
        download_name=f"devi_chintapadu_ledger_{month}_{lang}.pdf",
    )


@app.route("/reports/annual.pdf")
def download_annual_pdf():
    fy = request.args.get("fy", get_fy_from_month(datetime.now().strftime("%Y-%m")))
    start_m, _ = fy_bounds(fy)
    try:
        start_year = int(fy.split("-")[0])
        end_year = start_year + 1
    except Exception:
        start_year, end_year = 2026, 2027
    all_approved = fetch_transactions(approved_only=True)

    before_rows = [r for r in all_approved if r.get("month_key", "") < start_m]
    fy_rows = [r for r in all_approved if get_fy_from_month(r.get("month_key", "")) == fy]

    opening_balance = calculate_summary(before_rows)["balance"]
    fy_summary = calculate_summary(fy_rows)
    closing_balance = opening_balance + fy_summary["balance"]

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, topMargin=30, bottomMargin=30, leftMargin=28, rightMargin=28)
    styles = getSampleStyleSheet()
    story = [
        Paragraph(f"<b>{VILLAGE_NAME} Gram Sabha — Annual Financial Summary (FY {fy})</b>", styles["Title"]),
        Spacer(1, 6),
        Paragraph(f"Period: April {start_year} to March {end_year} | Generated: {datetime.now().strftime('%Y-%m-%d %H:%M')}", styles["Normal"]),
        Spacer(1, 14),
    ]
    summary_data = [
        ["Metric", "Amount (Rs.)"],
        ["Opening Balance (as of Apr 1)", f"{opening_balance:.2f}"],
        ["Total Grants / Income", f"+{fy_summary['total_income']:.2f}"],
        ["Total Village Profit", f"+{fy_summary['total_profit']:.2f}"],
        ["Total Expenses", f"-{fy_summary['total_expense']:.2f}"],
        ["Closing Balance (as of Mar 31)", f"{closing_balance:.2f}"],
    ]
    summary_table = Table(summary_data, colWidths=[300, 180])
    summary_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1b6b4a")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
        ("BACKGROUND", (0, -1), (-1, -1), colors.HexColor("#eef4f1")),
        ("FONTSIZE", (0, 0), (-1, -1), 10),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
        ("ALIGN", (1, 1), (1, -1), "RIGHT"),
    ]))
    story.append(summary_table)
    story.append(Spacer(1, 16))

    story.append(Paragraph(f"<b>Transactions in FY {fy}</b>", styles["Heading3"]))
    table_data = [["Month", "Type", "Category", "Title", "Amount (Rs.)", "By"]]
    for r in fy_rows:
        sign = "-" if r["tx_type"] == "EXPENSE" else "+"
        table_data.append([r.get("month_key", ""), r["tx_type"], r["category"], r["title"][:34], f"{sign}{float(r['amount']):.2f}", r["person_name"][:18]])

    if len(table_data) == 1:
        table_data.append(["—", "—", "—", "No transactions in this FY", "0.00", "—"])

    tx_table = Table(table_data, repeatRows=1, colWidths=[60, 62, 74, 175, 76, 80])
    tx_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1f2933")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#cbd5e1")),
        ("ALIGN", (4, 1), (4, -1), "RIGHT"),
    ]))
    story.append(tx_table)
    doc.build(story)
    buf.seek(0)
    return send_file(buf, mimetype="application/pdf", as_attachment=True, download_name=f"devi_chintapadu_annual_FY_{fy}.pdf")


@app.route("/signup", methods=["POST"])
def signup():
    data = request.get_json(silent=True) or request.form
    full_name = (data.get("full_name") or "").strip()
    email = _normalize_email(data.get("email") or "")
    password = data.get("password") or ""

    if not full_name or not email or len(password) < 4:
        return jsonify({"ok": False, "error": "Name, email, and a 4+ char password are required."}), 400

    if fetch_user_by_email(email):
        return jsonify({"ok": False, "error": "An account with this email already exists."}), 409

    try:
        user_id = create_user(full_name, email, password, role="VIEWER")
    except Exception:
        return jsonify({"ok": False, "error": "Could not create account."}), 409

    return jsonify({"ok": True, "id": user_id, "role": "VIEWER"}), 201


@app.route("/forgot-password", methods=["POST"])
def forgot_password():
    data = request.get_json(silent=True) or request.form
    email = _normalize_email(data.get("email") or "")
    if not email:
        return jsonify({"ok": False, "error": "Please enter your registered email."}), 400

    user = fetch_user_by_email(email)
    if not user:
        return jsonify({"ok": False, "error": "No user account found with that email."}), 404

    now = datetime.now()
    token = secrets.token_urlsafe(12)
    expires_at = (now + timedelta(minutes=RESET_TOKEN_TTL_MINUTES)).strftime("%Y-%m-%d %H:%M")
    requested_at = now.strftime("%Y-%m-%d %H:%M")
    set_user_reset_token(email, token, expires_at, requested_at)

    return jsonify({
        "ok": True,
        "message": f"Reset token generated (valid for {RESET_TOKEN_TTL_MINUTES} min). Share with Sarpanch or enter below.",
        "reset_token": token,
        "expires_at": expires_at,
    })


@app.route("/reset-password", methods=["POST"])
def reset_password():
    data = request.get_json(silent=True) or request.form
    token = (data.get("token") or "").strip()
    new_password = data.get("new_password") or ""

    if not token or len(new_password) < 4:
        return jsonify({"ok": False, "error": "Valid reset token and a 4+ char password are required."}), 400

    user = fetch_user_by_reset_token(token)
    if not user:
        return jsonify({"ok": False, "error": "Invalid or already used reset token."}), 400

    expires_raw = (user.get("reset_expires_at") or "").strip()
    try:
        expires_dt = datetime.strptime(expires_raw, "%Y-%m-%d %H:%M")
        if datetime.now() > expires_dt:
            return jsonify({"ok": False, "error": "Reset token has expired. Request a new one."}), 400
    except ValueError:
        return jsonify({"ok": False, "error": "Invalid reset token expiry."}), 400

    update_user_password_and_clear_token(user["id"], new_password)
    return jsonify({"ok": True, "message": "Password updated! You can now log in."})


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        data = request.get_json(silent=True) or request.form
        identifier = (data.get("username") or "").strip()
        password = data.get("password") or ""

        role = resolve_role(identifier, password)
        user = None
        if not role:
            user = fetch_user_by_email(identifier)
            if user and secrets.compare_digest(str(user.get("password") or ""), password):
                role = user.get("role") or "VIEWER"

        if role:
            session["is_admin"] = role in ("CLERK", "SARPANCH")
            session["admin_user"] = user["email"] if user else identifier
            session["admin_role"] = role
            redirect_url = url_for("public_ledger")
            return jsonify({"ok": True, "role": role, "redirect": redirect_url})

        return jsonify({"ok": False, "error": "Invalid username/email or password."}), 401
    return render_template("login.html", village_name=VILLAGE_NAME)


@app.route("/login.html")
def login_html_redirect():
    return redirect(url_for("login"))


@app.route("/admin", methods=["GET", "POST"])
def admin_panel():
    if not session.get("is_admin") or session.get("admin_role") not in ("CLERK", "SARPANCH"):
        return redirect(url_for("login"))

    actor = session.get("admin_user", ADMIN_USERNAME)
    role = session.get("admin_role", "CLERK")
    action = request.form.get("action", "")

    if request.method == "POST" and action == "add_tx":
        tx_type = request.form.get("tx_type", "EXPENSE")
        title = request.form.get("title", "").strip()
        category = request.form.get("category", "General").strip()
        description = request.form.get("description", "").strip()
        person_name = request.form.get("person_name", "Village Committee").strip()
        month_key = request.form.get("month_key", datetime.now().strftime("%Y-%m")).strip()
        location_tag = request.form.get("location_tag", "").strip() or None

        try:
            amount = float(request.form.get("amount", "0"))
        except ValueError:
            amount = 0.0

        if tx_type not in ("INCOME", "PROFIT", "EXPENSE") or not title or amount <= 0:
            flash("Please enter a valid type, title, and positive amount.", "error")
            return redirect(url_for("admin_panel"))

        receipt_ref = None
        file = request.files.get("receipt")
        if file and file.filename:
            if not allowed_file(file.filename):
                flash("Unsupported file format.", "error")
                return redirect(url_for("admin_panel"))
            receipt_ref = upload_receipt(file)

        before_ref = None
        before_file = request.files.get("before_photo")
        if before_file and before_file.filename:
            if not allowed_image(before_file.filename):
                flash("Unsupported Before photo format (use PNG, JPG, JPEG, or WEBP).", "error")
                return redirect(url_for("admin_panel"))
            before_ref = upload_receipt(before_file)

        after_ref = None
        after_file = request.files.get("after_photo")
        if after_file and after_file.filename:
            if not allowed_image(after_file.filename):
                flash("Unsupported After photo format (use PNG, JPG, JPEG, or WEBP).", "error")
                return redirect(url_for("admin_panel"))
            after_ref = upload_receipt(after_file)

        needs_approval = tx_type == "EXPENSE" and amount >= APPROVAL_THRESHOLD and role != "SARPANCH"
        status = "PENDING" if needs_approval else "APPROVED"
        approved_by = actor if status == "APPROVED" else None

        tx_id = insert_transaction({
            "tx_type": tx_type,
            "status": status,
            "title": title,
            "category": category,
            "amount": amount,
            "description": description,
            "person_name": person_name,
            "receipt_file": receipt_ref,
            "before_photo": before_ref,
            "after_photo": after_ref,
            "location_tag": location_tag,
            "month_key": month_key,
            "created_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "approved_by": approved_by,
        })
        log_audit("CREATE", tx_id, actor, f"{status} {tx_type}: {title} (Rs. {amount:.2f})")
        flash(
            "Expense queued as PENDING for Sarpanch approval." if status == "PENDING" else "Transaction published.",
            "success",
        )
        return redirect(url_for("admin_panel"))

    if request.method == "POST" and action == "edit_tx":
        tx_id = parse_positive_int(request.form.get("tx_id", "0"))
        old = fetch_transaction_by_id(tx_id) if tx_id else None
        if old:
            new_type = request.form.get("tx_type", old["tx_type"])
            if new_type not in ("INCOME", "PROFIT", "EXPENSE"):
                new_type = old["tx_type"]
            new_title = request.form.get("title", old["title"]).strip() or old["title"]
            new_cat = request.form.get("category", old["category"]).strip() or old["category"]
            try:
                new_amount = float(request.form.get("amount", old["amount"]))
            except ValueError:
                new_amount = float(old["amount"])
            if new_amount <= 0:
                flash("Amount must be greater than 0.", "error")
                return redirect(url_for("admin_panel", edit_id=tx_id))
            new_month = request.form.get("month_key", old["month_key"]).strip() or old["month_key"]
            new_desc = request.form.get("description", old["description"] or "").strip()
            new_person = request.form.get("person_name", old["person_name"]).strip() or old["person_name"]

            update_transaction_by_id(tx_id, {
                "tx_type": new_type,
                "title": new_title,
                "category": new_cat,
                "amount": new_amount,
                "description": new_desc,
                "person_name": new_person,
                "month_key": new_month,
            })
            log_audit(
                "EDIT",
                tx_id,
                actor,
                f"OLD: [{old['tx_type']} | {old['category']} | Rs.{old['amount']:.2f} | {old['title']}] -> "
                f"NEW: [{new_type} | {new_cat} | Rs.{new_amount:.2f} | {new_title}]",
            )
            flash(f"Transaction #{tx_id} updated and old/new values logged.", "success")
        return redirect(url_for("admin_panel"))

    if request.method == "POST" and action == "approve_tx":
        if role != "SARPANCH":
            flash("Only Sarpanch Approver accounts can approve pending expenses.", "error")
            return redirect(url_for("admin_panel"))
        tx_id = parse_positive_int(request.form.get("tx_id", "0"))
        existing = fetch_transaction_by_id(tx_id) if tx_id else None
        if existing:
            approve_transaction_by_id(tx_id, actor)
            log_audit("APPROVE", tx_id, actor, f"Approved {existing['title']} (Rs. {existing['amount']:.2f})")
            flash(f"Transaction #{tx_id} approved.", "success")
        return redirect(url_for("admin_panel"))

    if request.method == "POST" and action == "delete_tx":
        tx_id = parse_positive_int(request.form.get("tx_id", "0"))
        existing = fetch_transaction_by_id(tx_id) if tx_id else None
        if existing:
            delete_transaction_by_id(tx_id)
            if not USE_CLOUDINARY:
                _delete_local_media(app.config["UPLOAD_FOLDER"], existing.get("receipt_file"))
                _delete_local_media(app.config["UPLOAD_FOLDER"], existing.get("before_photo"))
                _delete_local_media(app.config["UPLOAD_FOLDER"], existing.get("after_photo"))
            log_audit("DELETE", tx_id, actor, f"Deleted {existing['tx_type']}: {existing['title']} (Rs. {existing['amount']:.2f})")
            flash(f"Transaction #{tx_id} deleted, local files cleaned, and logged.", "success")
        return redirect(url_for("admin_panel"))

    if request.method == "POST" and action == "add_announcement":
        ann_title = request.form.get("ann_title", "").strip()
        ann_msg = request.form.get("ann_message", "").strip()
        ann_cat = request.form.get("ann_category", "Notice").strip()
        if ann_title and ann_msg:
            insert_announcement(ann_title, ann_msg, ann_cat, actor)
            flash("Announcement pinned to the public notice board.", "success")
        return redirect(url_for("admin_panel"))

    if request.method == "POST" and action == "toggle_announcement":
        ann_id = parse_positive_int(request.form.get("ann_id", "0"))
        if ann_id:
            toggle_announcement(ann_id)
            flash("Announcement visibility updated.", "success")
        return redirect(url_for("admin_panel"))

    if request.method == "POST" and action == "delete_announcement":
        ann_id = parse_positive_int(request.form.get("ann_id", "0"))
        if ann_id:
            delete_announcement(ann_id)
            flash("Announcement deleted.", "success")
        return redirect(url_for("admin_panel"))

    if request.method == "POST" and action == "reply_question":
        q_id = parse_positive_int(request.form.get("q_id", "0"))
        reply_text = request.form.get("reply_text", "").strip()
        if q_id and reply_text:
            reply_question_by_id(q_id, reply_text, f"{actor} ({role})")
            log_audit("EDIT", None, actor, f"Replied to villager question #{q_id}: {reply_text[:120]}")
            flash(f"Reply saved for question #{q_id}.", "success")
        else:
            flash("Please enter a valid reply.", "error")
        return redirect(url_for("admin_panel"))

    if request.method == "POST" and action == "add_banner":
        banner_title = (request.form.get("banner_title") or request.form.get("title") or "").strip()
        banner_subtitle = request.form.get("banner_subtitle", "").strip()
        files = request.files.getlist("banner_media")
        added = 0
        for f in files:
            if not f or not f.filename:
                continue
            if not allowed_banner(f.filename):
                continue
            media_type, media_ref = upload_banner_media(f)
            insert_banner(banner_title or "Village Wishes", banner_subtitle, media_type, media_ref, actor)
            added += 1
        if added:
            flash(f"Published {added} banner slide(s) to the top carousel.", "success")
        else:
            flash("Please upload at least one supported image or video file.", "error")
        return redirect(url_for("admin_panel"))

    if request.method == "POST" and action == "toggle_banner":
        banner_id = parse_positive_int(request.form.get("banner_id", "0"))
        if banner_id:
            toggle_banner(banner_id)
            flash("Banner visibility updated.", "success")
        return redirect(url_for("admin_panel"))

    if request.method == "POST" and action == "delete_banner":
        banner_id = parse_positive_int(request.form.get("banner_id", "0"))
        if banner_id:
            existing_banner = fetch_banner_by_id(banner_id)
            delete_banner(banner_id)
            if existing_banner and not USE_CLOUDINARY:
                _delete_local_media(app.config["BANNER_FOLDER"], existing_banner.get("media_ref"))
            flash("Banner deleted and local media cleaned.", "success")
        return redirect(url_for("admin_panel"))

    if request.method == "POST" and action == "admin_reset_user_password":
        if role != "SARPANCH":
            flash("Only Sarpanch can reset user passwords.", "error")
            return redirect(url_for("admin_panel"))
        user_id = parse_positive_int(request.form.get("user_id", "0"))
        new_pw = (request.form.get("new_password") or "").strip()
        if user_id and len(new_pw) >= 4:
            update_user_password_and_clear_token(user_id, new_pw)
            log_audit("EDIT", None, actor, f"Sarpanch reset password for user #{user_id}")
            flash(f"Password updated for user #{user_id}.", "success")
        else:
            flash("Enter a password of at least 4 characters.", "error")
        return redirect(url_for("admin_panel"))

    rows = fetch_transactions()
    logs = fetch_audit_logs()
    announcements = fetch_announcements()
    questions = fetch_questions(limit=100)
    banners = fetch_banners()
    users = fetch_all_users() if role == "SARPANCH" else []
    summary = calculate_summary(rows)
    edit_id = parse_positive_int(request.args.get("edit_id", ""))
    edit_tx = fetch_transaction_by_id(edit_id) if edit_id else None

    digest_month = request.args.get("digest_month", datetime.now().strftime("%Y-%m")).strip()
    whatsapp_digest = build_monthly_whatsapp_digest(digest_month)

    return render_template(
        "admin.html",
        logged_in=True,
        village_name=VILLAGE_NAME,
        role=role,
        approval_threshold=APPROVAL_THRESHOLD,
        storage_mode="Cloudinary" if USE_CLOUDINARY else "Local static/receipts",
        compression_active=bool(Image),
        telugu_font_ready=os.path.isfile(TELUGU_FONT_PATH),
        use_mysql=USE_MYSQL,
        digest_month=digest_month,
        whatsapp_digest=whatsapp_digest,
        default_month=datetime.now().strftime("%Y-%m"),
        categories=CATEGORIES,
        summary=summary,
        transactions=rows,
        edit_tx=edit_tx,
        audit_logs=logs,
        announcements=announcements,
        questions=questions,
        banners=banners,
        users=users,
    )


@app.route("/admin/backup-db")
def backup_db():
    if not session.get("is_admin") or session.get("admin_role") != "SARPANCH":
        flash("Only Sarpanch Approver accounts can download the database backup.", "error")
        return redirect(url_for("admin_panel"))
    if USE_MYSQL:
        flash("Database backup download is only available when using local SQLite (village.db).", "error")
        return redirect(url_for("admin_panel"))
    if not os.path.exists(SQLITE_PATH):
        flash("Database file not found.", "error")
        return redirect(url_for("admin_panel"))

    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    fd, tmp_path = tempfile.mkstemp(prefix="devi_chintapadu_backup_", suffix=".db")
    os.close(fd)

    src = sqlite3.connect(SQLITE_PATH)
    dst = sqlite3.connect(tmp_path)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()

    @after_this_request
    def _cleanup(response):
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        return response

    return send_file(
        tmp_path,
        mimetype="application/x-sqlite3",
        as_attachment=True,
        download_name=f"devi_chintapadu_backup_{stamp}.db",
    )


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


try:
    init_db()
except Exception as exc:
    app.logger.warning("DB init deferred/warning: %s", exc)

if __name__ == "__main__":
    init_db()
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")), debug=False)