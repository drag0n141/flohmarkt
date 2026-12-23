import hashlib
import hmac
import secrets
from datetime import timedelta

from .config import ADMIN_PASSWORD, ADMIN_SESSION_HOURS, SECRET_KEY
from .utils import utcnow
from .database import write_transaction


def _token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def _password_key():
    return hmac.new(SECRET_KEY.encode(), ADMIN_PASSWORD.encode(), hashlib.sha256).hexdigest()


def create_admin_session(db):
    token = secrets.token_urlsafe(32)
    now = utcnow()
    with write_transaction(db):
        db.execute("DELETE FROM admin_sessions WHERE expires_at<=?", (now.isoformat(),))
        db.execute(
            "INSERT INTO admin_sessions (token_hash, password_key, expires_at) VALUES (?, ?, ?)",
            (
                _token_hash(token),
                _password_key(),
                (now + timedelta(hours=ADMIN_SESSION_HOURS)).isoformat(),
            ),
        )
    return token


def admin_session_valid(db, token):
    if not token or not ADMIN_PASSWORD:
        return False
    row = db.execute(
        "SELECT password_key FROM admin_sessions WHERE token_hash=? AND expires_at>?",
        (_token_hash(token), utcnow().isoformat()),
    ).fetchone()
    return bool(row and hmac.compare_digest(row["password_key"], _password_key()))


def end_admin_session(db, token):
    if token:
        with write_transaction(db):
            db.execute("DELETE FROM admin_sessions WHERE token_hash=?", (_token_hash(token),))
