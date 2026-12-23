import io
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from PIL import Image, UnidentifiedImageError
from flask import request
from werkzeug.exceptions import BadRequest, UnsupportedMediaType

from .config import ALLOWED_EXTENSIONS


def utcnow():
    """Return naive UTC for compatibility with existing SQLite timestamps."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def bounded_int(value, minimum, maximum):
    try:
        if len(str(value)) > 10 or not str(value).isdecimal():
            raise ValueError
        number = int(value)
        if not minimum <= number <= maximum:
            raise ValueError
        return number
    except (ValueError, TypeError):
        raise BadRequest(f"Bitte eine ganze Zahl zwischen {minimum} und {maximum} angeben.")


def money_cents(value):
    try:
        amount = Decimal(str(value).replace(",", "."))
        if (
            not amount.is_finite()
            or not Decimal("0.01") <= amount <= Decimal("99999.99")
            or amount != amount.quantize(Decimal("0.01"))
        ):
            raise ValueError
        return int(amount * 100)
    except (InvalidOperation, ValueError, TypeError):
        raise BadRequest(
            "Bitte einen Preis zwischen 0,01 und 99.999,99 mit höchstens zwei Nachkommastellen angeben."
        )


def json_object():
    if not request.is_json:
        raise UnsupportedMediaType("Content-Type muss application/json sein.")
    data = request.get_json()
    if not isinstance(data, dict):
        raise BadRequest("Ein JSON-Objekt wird erwartet.")
    return data


def text_field(data, key, limit, required=False):
    value = data.get(key, "")
    if not isinstance(value, str):
        raise BadRequest(f"Ungültiges Feld: {key}.")
    value = value.strip()
    if (required and not value) or len(value) > limit or any(ord(c) < 32 for c in value):
        raise BadRequest(f"Ungültiges Feld: {key}.")
    return value


def positive_id(data, key):
    value = data.get(key)
    if type(value) is not int or not 0 < value <= 2147483647:
        raise BadRequest(f"Ungültiges Feld: {key}.")
    return value


def allowed_file(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


def is_valid_image(file_bytes):
    """Checks the actual file content (not just the extension) to verify it's
    a genuine, decodable image."""
    try:
        img = Image.open(io.BytesIO(file_bytes))
        img.verify()
        return True
    except (UnidentifiedImageError, Exception):
        return False


def csv_safe_cell(value):
    """Keep user-controlled text literal when opened in spreadsheet software."""
    text = str(value)
    if text.lstrip().startswith(("=", "+", "-", "@")) or text.startswith(("\t", "\r", "\n")):
        return "'" + text
    return text
