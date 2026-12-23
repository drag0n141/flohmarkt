import re

import segno
from werkzeug.exceptions import BadRequest

from .config import CURRENCY
from .database import get_setting


def normalize_iban(value):
    iban = re.sub(r"\s+", "", value).upper()
    if not re.fullmatch(r"[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}", iban):
        raise BadRequest("Bitte eine gültige IBAN angeben.")
    if iban.startswith("DE") and len(iban) != 22:
        raise BadRequest("Eine deutsche IBAN hat 22 Stellen.")
    digits = "".join(str(int(char, 36)) for char in iban[4:] + iban[:4])
    if int(digits) % 97 != 1:
        raise BadRequest("Die Prüfziffer der IBAN stimmt nicht. Bitte prüfe die Eingabe.")
    return iban


def normalize_bic(value):
    bic = re.sub(r"\s+", "", value).upper()
    if bic and not re.fullmatch(r"[A-Z]{6}[A-Z0-9]{2}(?:[A-Z0-9]{3})?", bic):
        raise BadRequest("Bitte einen gültigen BIC mit 8 oder 11 Stellen angeben.")
    return bic


def bank_account(db):
    iban = get_setting(db, "bank_iban", "")
    if not iban:
        return None
    return {
        "holder": get_setting(db, "bank_holder", ""),
        "iban": " ".join(iban[i : i + 4] for i in range(0, len(iban), 4)),
        "bic": get_setting(db, "bank_bic", ""),
    }


def girocode_payload(account, amount, reference):
    return "\n".join(
        (
            "BCD",
            "002",
            "1",
            "SCT",
            account["bic"],
            account["holder"],
            account["iban"].replace(" ", ""),
            f"EUR{amount:.2f}",
            "",
            "",
            reference,
        )
    )


def transfer_details(db, reg):
    """Bank details for an open transfer; the QR code follows the EPC069-12 standard."""
    if (
        reg["payment_method"] != "sepa"
        or reg["status"] != "pending"
        or reg["payment_received_at"]
        or reg["payment_review"]
    ):
        return None
    account = bank_account(db)
    if account is None:
        return None
    qr_code = None
    if CURRENCY == "EUR":
        payload = girocode_payload(account, reg["price"], reg["payment_reference"])
        qr_code = segno.make(payload, error="m", micro=False, encoding="utf-8").svg_data_uri(
            scale=4, border=4, light="#fff"
        )
    return {**account, "qr_code": qr_code}
