import hashlib

from itsdangerous import BadSignature, URLSafeSerializer

from .config import PUBLIC_URL, SECRET_KEY

BOOKING_SALT = "booking-link"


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
        "JOIN tables t ON t.id=r.table_id WHERE r.id=?",
        (registration_id,),
    ).fetchone()
    return reg if reg and _fingerprint(reg["email"]) == fingerprint else None
