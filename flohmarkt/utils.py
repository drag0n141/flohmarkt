import io
import re
import unicodedata
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

from PIL import Image, ImageOps
from flask import request
from werkzeug.exceptions import BadRequest, UnsupportedMediaType

from .config import ALLOWED_EXTENSIONS, IMAGE_FORMATS, MAX_IMAGE_PIXELS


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


BIDI_CONTROLS = frozenset("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")
LINK_PATTERN = re.compile(
    r"://|\{\{|\}\}|(?i:\bwww\.)|(?i:\b[a-z0-9-]+\.[a-z]{2,}/)|\b[A-Za-z0-9-]+\.[a-z]{3,}\b"
)


def has_unsafe_characters(value):
    return any(
        char in BIDI_CONTROLS or unicodedata.category(char) in ("Cc", "Cs", "Zl", "Zp")
        for char in value
    )


def text_field(data, key, limit, required=False):
    value = data.get(key, "")
    if not isinstance(value, str):
        raise BadRequest(f"Ungültiges Feld: {key}.")
    value = value.strip()
    if (required and not value) or len(value) > limit or has_unsafe_characters(value):
        raise BadRequest(f"Ungültiges Feld: {key}.")
    return value


def public_name(data):
    """The name is sent by email to an unverified address, so it must not carry links."""
    name = text_field(data, "name", 100, required=True)
    if LINK_PATTERN.search(name):
        raise BadRequest("Bitte gib nur deinen Namen an, ohne Links oder Platzhalter.")
    return name


def positive_id(data, key):
    value = data.get(key)
    if type(value) is not int or not 0 < value <= 2147483647:
        raise BadRequest(f"Ungültiges Feld: {key}.")
    return value


def allowed_file(filename):
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_EXTENSIONS


def clean_image(file_bytes):
    """Decode an uploaded image and return (bytes, extension) without its metadata."""
    try:
        with Image.open(io.BytesIO(file_bytes), formats=tuple(IMAGE_FORMATS)) as image:
            image_format = image.format
            if image.width * image.height > MAX_IMAGE_PIXELS:
                raise BadRequest("Das Bild ist zu groß. Bitte höchstens 25 Megapixel verwenden.")
            image.load()
            image = ImageOps.exif_transpose(image)
            image.info = {
                key: value
                for key, value in image.info.items()
                if key in ("icc_profile", "transparency")
            }
            output = io.BytesIO()
            options = {} if image_format == "PNG" else {"quality": 90}
            image.save(output, image_format, **options)
    except BadRequest:
        raise
    except Exception:
        raise BadRequest("Die Datei ist kein gültiges Bild.")
    return output.getvalue(), IMAGE_FORMATS[image_format]


def csv_safe_cell(value):
    """Keep user-controlled text literal when opened in spreadsheet software."""
    text = str(value)
    if text.lstrip().startswith(("=", "+", "-", "@")) or text.startswith(("\t", "\r", "\n")):
        return "'" + text
    return text
