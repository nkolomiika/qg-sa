"""Local account settings and read-only search credentials, keyed by the OIDC subject."""
import hashlib
import io
import secrets
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from PIL import Image, ImageOps

from .config import get_settings


def _initialize(db):
    if db.execute("PRAGMA user_version").fetchone()[0] >= 1:
        return
    db.execute("BEGIN IMMEDIATE")
    # Another worker may have finished the migration while this connection waited.
    if db.execute("PRAGMA user_version").fetchone()[0] >= 1:
        return
    db.execute("""CREATE TABLE IF NOT EXISTS accounts (
        subject TEXT PRIMARY KEY, theme TEXT NOT NULL DEFAULT 'light',
        language TEXT NOT NULL DEFAULT 'ru', avatar BLOB
    )""")
    db.execute("""CREATE TABLE api_keys (
        subject TEXT NOT NULL, id TEXT NOT NULL, key_hash TEXT NOT NULL UNIQUE,
        name TEXT, prefix TEXT, created TEXT DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY(subject, id)
    )""")
    if any(column["name"] == "key_hash" for column in db.execute("PRAGMA table_info(accounts)")):
        has_details = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='key_details'").fetchone()
        if has_details:
            db.execute("""INSERT INTO api_keys(subject,id,key_hash,name,prefix,created)
                SELECT a.subject,'legacy',a.key_hash,d.name,d.prefix,d.created FROM accounts a
                LEFT JOIN key_details d ON d.subject=a.subject WHERE a.key_hash IS NOT NULL""")
        else:
            db.execute("""INSERT INTO api_keys(subject,id,key_hash,created)
                SELECT subject,'legacy',key_hash,NULL FROM accounts WHERE key_hash IS NOT NULL""")
        db.execute("UPDATE accounts SET key_hash=NULL WHERE key_hash IS NOT NULL")
    db.execute("PRAGMA user_version=1")


@contextmanager
def connection():
    path = Path(get_settings().account_db)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    try:
        with db:
            _initialize(db)
            yield db
    finally:
        db.close()


def preferences(subject):
    if subject:
        with connection() as db:
            row = db.execute("""SELECT theme, language, avatar IS NOT NULL AS has_avatar FROM accounts WHERE subject=?""",
                             (subject,)).fetchone()
            if row:
                return dict(row)
    return dict(theme="light", language="ru", has_avatar=False)


def set_value(subject, column, value):
    if column not in {"theme", "language", "avatar"}:
        raise ValueError("Invalid account setting")
    with connection() as db:
        db.execute(f"""INSERT INTO accounts(subject,{column}) VALUES (?,?)
                       ON CONFLICT(subject) DO UPDATE SET {column}=excluded.{column}""",
                   (subject, value))


def avatar(subject):
    with connection() as db:
        row = db.execute("SELECT avatar FROM accounts WHERE subject=?", (subject,)).fetchone()
    return row[0] if row else None


MAX_UPLOAD = 10 * 1024 * 1024


def avatar_image(data):
    if len(data) > MAX_UPLOAD:
        raise ValueError("Image too large")
    with Image.open(io.BytesIO(data), formats=["PNG", "JPEG", "WEBP"]) as original:
        original.thumbnail((384, 384))
        image = ImageOps.exif_transpose(original)
        output = io.BytesIO()
        image = image.convert("RGBA")
        image.info.clear()
        image.save(output, "PNG")
        return output.getvalue()


def digest(key):
    return hashlib.sha256(key.encode()).hexdigest()


def list_keys(subject):
    with connection() as db:
        return db.execute("""SELECT id,name,prefix,created FROM api_keys
            WHERE subject=? ORDER BY created DESC, rowid DESC""", (subject,)).fetchall()


def create_key(subject, name, key_id):
    key = "qg_" + secrets.token_urlsafe(32)
    with connection() as db:
        inserted = db.execute("""INSERT INTO api_keys(subject,id,key_hash,name,prefix)
            VALUES (?,?,?,?,?) ON CONFLICT(subject,id) DO NOTHING""",
            (subject, key_id, digest(key), name, key[:9])).rowcount
    return key if inserted else None


def revoke_key(subject, key_id):
    with connection() as db:
        db.execute("DELETE FROM api_keys WHERE subject=? AND id=?", (subject, key_id))


def valid_key(key):
    if not key or len(key) != 46 or not key.startswith("qg_"):
        return False
    with connection() as db:
        return db.execute("SELECT 1 FROM api_keys WHERE key_hash=?", (digest(key),)).fetchone() is not None
