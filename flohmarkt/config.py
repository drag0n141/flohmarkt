import os

from dotenv import load_dotenv

load_dotenv()

CURRENCY = os.environ.get("CURRENCY", "EUR")

PAYPAL_CLIENT_ID = os.environ.get("PAYPAL_CLIENT_ID", "")
PAYPAL_CLIENT_SECRET = os.environ.get("PAYPAL_CLIENT_SECRET", "")
PAYPAL_MODE = os.environ.get("PAYPAL_MODE", "sandbox")  # "sandbox" or "live"

PAYPAL_API_BASE = (
    "https://api-m.sandbox.paypal.com" if PAYPAL_MODE == "sandbox" else "https://api-m.paypal.com"
)

HOLD_MINUTES = 10  # how long a PayPal table hold stays reserved for payment
DB_PATH = os.environ.get("DB_PATH", "flohmarkt.db")

ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")
SECRET_KEY = os.environ.get("SECRET_KEY", "")
if len(SECRET_KEY) < 32 or SECRET_KEY in {"please-change-in-.env", "a-random-long-string"}:
    raise RuntimeError("SECRET_KEY must be a private random value of at least 32 characters.")

SMTP_HOST = os.environ.get("SMTP_HOST", "")
SMTP_PORT = int(os.environ.get("SMTP_PORT", 587))
SMTP_USER = os.environ.get("SMTP_USER", "")
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
SMTP_FROM = os.environ.get("SMTP_FROM", SMTP_USER)
SMTP_USE_TLS = os.environ.get("SMTP_USE_TLS", "true").lower() == "true"

PUBLIC_URL = os.environ.get("PUBLIC_URL", "").strip().rstrip("/")
if PUBLIC_URL and not PUBLIC_URL.startswith(("https://", "http://")):
    raise RuntimeError("PUBLIC_URL must start with https:// or http://.")

PAYPAL_WEBHOOK_ID = os.environ.get("PAYPAL_WEBHOOK_ID", "")

# Which payment methods are offered, e.g. "paypal,sepa" or just "sepa".
# Unknown entries are ignored; an empty/invalid result falls back to both.
_VALID_PAYMENT_METHODS = ("paypal", "sepa")
_payment_methods_raw = [
    m.strip().lower()
    for m in os.environ.get("PAYMENT_METHODS", "paypal,sepa").split(",")
    if m.strip()
]
ENABLED_PAYMENT_METHODS = [m for m in _payment_methods_raw if m in _VALID_PAYMENT_METHODS]
# De-duplicate while preserving order (in case of "paypal,paypal").
ENABLED_PAYMENT_METHODS = list(dict.fromkeys(ENABLED_PAYMENT_METHODS))
if not ENABLED_PAYMENT_METHODS:
    print(
        f"[config] PAYMENT_METHODS={os.environ.get('PAYMENT_METHODS')!r} is empty/invalid – falling back to paypal,sepa."
    )
    ENABLED_PAYMENT_METHODS = ["paypal", "sepa"]
DEFAULT_PAYMENT_METHOD = ENABLED_PAYMENT_METHODS[0]

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UPLOAD_FOLDER = os.path.join(BASE_DIR, "static", "uploads")
ALLOWED_EXTENSIONS = {"png", "jpg", "jpeg", "webp"}
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

# Name of the very first event and of a new one started without an explicit name.
DEFAULT_EVENT_NAME = "Aktueller Flohmarkt"
ARCHIVED_REGISTRATION_MESSAGE = (
    "Diese Anmeldung gehört zu einem archivierten Flohmarkt und kann nicht mehr geändert werden."
)

# Default lead time of the payment reminder; configurable per event in the admin UI.
DEFAULT_REMINDER_HOURS = 24

# The database keeps the English status values; the interface is German.
STATUS_LABELS = {"pending": "offen", "paid": "bezahlt", "cancelled": "storniert", "free": "frei", "held": "reserviert", "booked": "vergeben"}

DEFAULT_EVENT_TITLE = "Flohmarkt – Tischvergabe"
DEFAULT_EVENT_INFO = ""
