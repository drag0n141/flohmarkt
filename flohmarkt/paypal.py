import threading
import time

import requests

from .config import (
    CURRENCY,
    PAYPAL_API_BASE,
    PAYPAL_CLIENT_ID,
    PAYPAL_CLIENT_SECRET,
    PAYPAL_WEBHOOK_ID,
)


_token_lock = threading.Lock()
_token = {"value": None, "expires_at": 0}
WEBHOOK_HEADERS = {
    "transmission_id": "Paypal-Transmission-Id",
    "transmission_time": "Paypal-Transmission-Time",
    "cert_url": "Paypal-Cert-Url",
    "auth_algo": "Paypal-Auth-Algo",
    "transmission_sig": "Paypal-Transmission-Sig",
}


def paypal_get_access_token(rejected=None):
    with _token_lock:
        if (
            _token["value"]
            and _token["value"] != rejected
            and time.monotonic() < _token["expires_at"]
        ):
            return _token["value"]
        resp = requests.post(
            f"{PAYPAL_API_BASE}/v1/oauth2/token",
            auth=(PAYPAL_CLIENT_ID, PAYPAL_CLIENT_SECRET),
            data={"grant_type": "client_credentials"},
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
        _token["value"] = data["access_token"]
        _token["expires_at"] = time.monotonic() + max(0, data.get("expires_in", 0) - 120)
        return _token["value"]


def _call(send, path, headers=None, **kwargs):
    token = paypal_get_access_token()
    for attempt in range(2):
        resp = send(
            f"{PAYPAL_API_BASE}{path}",
            headers={"Authorization": f"Bearer {token}", **(headers or {})},
            timeout=15,
            **kwargs,
        )
        if resp.status_code != 401 or attempt:
            break
        token = paypal_get_access_token(rejected=token)
    resp.raise_for_status()
    return resp.json()


def paypal_create_order(amount, reference_id, request_id):
    return _call(
        requests.post,
        "/v2/checkout/orders",
        headers={"PayPal-Request-Id": request_id, "Prefer": "return=representation"},
        json={
            "intent": "CAPTURE",
            "purchase_units": [
                {
                    "reference_id": reference_id,
                    "amount": {"currency_code": CURRENCY, "value": f"{amount:.2f}"},
                    "description": f"Standgebühr Flohmarkt (Reservierung {reference_id})",
                }
            ],
        },
    )


def paypal_capture_order(order_id, request_id):
    return _call(
        requests.post,
        f"/v2/checkout/orders/{order_id}/capture",
        headers={
            "Content-Type": "application/json",
            "PayPal-Request-Id": request_id,
            "Prefer": "return=representation",
        },
    )


def paypal_get_order(order_id):
    return _call(requests.get, f"/v2/checkout/orders/{order_id}")


def paypal_verify_webhook_signature(headers, event_body):
    """Verifies that a webhook POST genuinely came from PayPal, using PayPal's
    own verification endpoint (simpler and less error-prone than reimplementing
    the certificate/signature check locally)."""
    if not PAYPAL_WEBHOOK_ID:
        print("[webhook] PAYPAL_WEBHOOK_ID not set – rejecting webhook.")
        return False
    signature = {field: headers.get(name) for field, name in WEBHOOK_HEADERS.items()}
    if not all(signature.values()):
        return False
    result = _call(
        requests.post,
        "/v1/notifications/verify-webhook-signature",
        json={**signature, "webhook_id": PAYPAL_WEBHOOK_ID, "webhook_event": event_body},
    )
    return result.get("verification_status") == "SUCCESS"
