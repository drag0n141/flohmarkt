import hashlib

from itsdangerous import BadSignature, URLSafeSerializer

from .config import PUBLIC_URL, SECRET_KEY

BOOKING_SALT = "booking-link"
WAITLIST_SALT = "waitlist-link"
WAITLIST_CONFIRM_SALT = "waitlist-confirm"


def _serializer(salt):
    return URLSafeSerializer(SECRET_KEY, salt=salt)


def _fingerprint(email):
    return hashlib.sha256(email.casefold().encode()).hexdigest()[:16]


def booking_token(reg):
    """Changing the email address of a booking invalidates links sent to the old one."""
    return _serializer(BOOKING_SALT).dumps([reg["id"], _fingerprint(reg["email"])])


def booking_url(reg):
    return f"{PUBLIC_URL}/buchung/{booking_token(reg)}" if PUBLIC_URL else ""


def booking_from_token(db, token):
    try:
        registration_id, fingerprint = _serializer(BOOKING_SALT).loads(token)
    except (BadSignature, ValueError, TypeError):
        return None
    reg = db.execute(
        "SELECT r.*, t.number AS table_number FROM registrations r "
        "JOIN tables t ON t.id=r.table_id JOIN events e ON e.id=r.event_id "
        "WHERE r.id=? AND e.archived_at IS NULL",
        (registration_id,),
    ).fetchone()
    return reg if reg and _fingerprint(reg["email"]) == fingerprint else None


def _waitlist_token(entry, salt):
    return _serializer(salt).dumps([entry["id"], _fingerprint(entry["email"])])


def waitlist_url(entry):
    return f"{PUBLIC_URL}/warteliste/{_waitlist_token(entry, WAITLIST_SALT)}"


def waitlist_confirm_url(entry):
    token = _waitlist_token(entry, WAITLIST_CONFIRM_SALT)
    return f"{PUBLIC_URL}/warteliste/bestaetigen/{token}"


def waitlist_entry_from_token(db, token, salt=WAITLIST_SALT):
    try:
        entry_id, fingerprint = _serializer(salt).loads(token)
    except (BadSignature, ValueError, TypeError):
        return None
    entry = db.execute("SELECT * FROM waitlist WHERE id=?", (entry_id,)).fetchone()
    return entry if entry and _fingerprint(entry["email"]) == fingerprint else None
