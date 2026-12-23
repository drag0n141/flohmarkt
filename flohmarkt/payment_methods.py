from werkzeug.exceptions import BadRequest

from .config import PAYPAL_CLIENT_ID, PAYPAL_CLIENT_SECRET
from .database import get_setting

PAYMENT_METHOD_LABELS = {"paypal": "PayPal", "sepa": "Überweisung"}


def paypal_configured():
    return bool(PAYPAL_CLIENT_ID and PAYPAL_CLIENT_SECRET)


def enabled_payment_methods(db):
    stored = get_setting(db, "payment_methods", "").split(",")
    return [method for method in stored if method in PAYMENT_METHOD_LABELS]


def save_payment_methods(db, selected):
    """Store the selection inside the caller's write transaction, keeping the current order."""
    selected = set(selected)
    if not selected or not selected <= PAYMENT_METHOD_LABELS.keys():
        raise BadRequest("Bitte mindestens eine Zahlungsart auswählen.")
    if "paypal" in selected and not paypal_configured():
        raise BadRequest("PayPal kann erst angeboten werden, wenn die Zugangsdaten hinterlegt sind.")
    order = dict.fromkeys([*enabled_payment_methods(db), *PAYMENT_METHOD_LABELS])
    db.execute(
        "UPDATE settings SET value=? WHERE key='payment_methods'",
        (",".join(method for method in order if method in selected),),
    )
