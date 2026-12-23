import hmac
import os
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone
from functools import wraps
from zoneinfo import ZoneInfo

from flask import Flask, flash, g, jsonify, redirect, request, session, url_for
from flask_limiter import Limiter, RateLimitExceeded
from flask_limiter.util import get_remote_address
from flask_wtf import CSRFProtect
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

from .admin_sessions import admin_session_valid
from .config import ADMIN_SESSION_HOURS, BASE_DIR, SECRET_KEY, STATUS_LABELS
from .database import get_db
from .events import active_event

app = Flask("app", root_path=BASE_DIR)
app.secret_key = SECRET_KEY

# Behind a reverse proxy (Envoy Gateway or similar) – for correct client IPs
# in rate limiting and logging.
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    # Keep True behind HTTPS (the default case in the cluster); for local
    # testing without HTTPS, disable via SESSION_COOKIE_SECURE=false in .env.
    SESSION_COOKIE_SECURE=os.environ.get("SESSION_COOKIE_SECURE", "true").lower() == "true",
    PERMANENT_SESSION_LIFETIME=timedelta(hours=ADMIN_SESSION_HOURS),
    MAX_CONTENT_LENGTH=8 * 1024 * 1024,  # 8 MB – limits floor plan uploads, among other things
    WTF_CSRF_TIME_LIMIT=None,  # token should not expire in the middle of an admin session
)

csrf = CSRFProtect(app)
limiter = Limiter(get_remote_address, app=app, default_limits=["200 per hour"])


CSP_BASE = {
    "default-src": "'self'",
    "script-src": "'self'",
    "img-src": "'self' data:",
    "style-src": "'self' 'unsafe-inline'",
    "object-src": "'none'",
    "base-uri": "'none'",
    "frame-ancestors": "'none'",
}
CSP_DEFAULT = {**CSP_BASE, "form-action": "'self'"}
CSP_PAYPAL = {
    **CSP_BASE,
    "script-src": "'self' https://www.paypal.com https://www.paypalobjects.com "
    "https://www.sandbox.paypal.com 'unsafe-inline'",
    "frame-src": "https://www.paypal.com https://www.sandbox.paypal.com",
    "connect-src": "'self' https://www.paypal.com https://www.sandbox.paypal.com",
    "img-src": "'self' https://www.paypalobjects.com data:",
}


@app.after_request
def set_security_headers(response):
    policy = CSP_PAYPAL if request.endpoint == "index" else CSP_DEFAULT
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Content-Security-Policy"] = "; ".join(
        f"{name} {value}" for name, value in policy.items()
    )
    if request.path == "/admin" or request.path.startswith("/admin/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.teardown_appcontext
def close_db(exception=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


@app.errorhandler(HTTPException)
def http_error(error):
    if isinstance(error, RateLimitExceeded):
        error.description = (
            "Zu viele Anfragen von diesem Internetanschluss. Bitte versuche es später erneut."
        )
    if request.path.startswith(("/api/", "/admin/api/", "/webhooks/")):
        return jsonify(error=error.description), error.code
    return error


@app.errorhandler(sqlite3.OperationalError)
def database_error(error):
    if "locked" not in str(error).lower():
        raise error
    return jsonify(error="Bitte versuche es in wenigen Sekunden erneut."), 503


def browser_owner():
    if "booking_owner" not in session:
        session["booking_owner"] = secrets.token_urlsafe(32)
    return session["booking_owner"]


def owns_registration(reg):
    owner = session.get("booking_owner")
    return bool(reg and owner and reg["owner_id"] and hmac.compare_digest(owner, reg["owner_id"]))


def is_admin():
    return admin_session_valid(get_db(), session.get("admin_session"))


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not is_admin():
            return redirect(url_for("admin_login"))
        return view(*args, **kwargs)

    return wrapped


# Admin pages render a flashed message as a success notice by default; errors
# have to say so explicitly, otherwise a rejection looks like a confirmation.
def flash_error(message):
    flash(message, "error")


@app.template_filter("status_label")
def status_label(status):
    return STATUS_LABELS.get(status, status)


@app.context_processor
def admin_context():
    if request.endpoint and request.endpoint.startswith("admin_") and is_admin():
        return {"admin_event_name": active_event(get_db())["name"]}
    return {}


@app.template_filter("admin_datetime")
def admin_datetime(value):
    if not value:
        return "–"
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(ZoneInfo("Europe/Berlin")).strftime("%d.%m.%Y %H:%M")


@app.template_filter("admin_date")
def admin_date(value):
    return admin_datetime(value).split(" ")[0]


@app.template_filter("admin_money")
def admin_money(value):
    if value is None:
        return "–"
    return f"{value:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")
