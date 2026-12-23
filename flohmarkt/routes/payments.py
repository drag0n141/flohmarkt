import re
import uuid
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation

import requests
from flask import jsonify, request
from werkzeug.exceptions import BadRequest

from ..config import CURRENCY
from ..web import app, csrf, limiter, owns_registration
from ..utils import json_object, positive_id, text_field, utcnow
from ..database import get_db, write_transaction
from ..events import deadline_for
from ..bookings import finalize_paid_registration, release_stale_holds
from ..paypal import (
    paypal_capture_order,
    paypal_create_order,
    paypal_get_order,
    paypal_verify_webhook_signature,
)


def paypal_unavailable():
    return (
        jsonify(
            error="Der Zahlungsstatus konnte noch nicht sicher ermittelt werden. "
            "Bitte versuche es erneut. Deine bestehende Zahlung wird dabei geprüft."
        ),
        503,
    )


def booking_response(outcome):
    if outcome in ("booked", "already_booked"):
        return jsonify(status="paid", booking_status=outcome)
    if outcome == "payment_review":
        return (
            jsonify(
                status=outcome,
                error="Die Zahlungsdaten müssen vom Veranstalter geprüft werden. "
                "Eine erfolgreiche Tischbuchung konnte noch nicht bestätigt werden.",
            ),
            409,
        )
    return (
        jsonify(
            status=outcome,
            error="Deine Zahlung ist eingegangen, aber der Tisch konnte nicht "
            "zugeordnet werden. Bitte kontaktiere den Veranstalter zur Klärung oder Erstattung.",
        ),
        409,
    )


def completed_captures(order, reg):
    """Validate the complete server-side order before allocating a table."""
    if order.get("id") != reg["paypal_order_id"]:
        raise ValueError("Unexpected PayPal order ID")
    if order.get("status") != "COMPLETED":
        return None
    units = order.get("purchase_units", [])
    if len(units) != 1 or units[0].get("reference_id") != str(reg["id"]):
        raise ValueError("Unexpected purchase units or registration reference")
    captures = units[0].get("payments", {}).get("captures", [])
    if not captures or any(c.get("status") != "COMPLETED" for c in captures):
        raise ValueError("Order does not contain completed captures")
    total = Decimal("0")
    seen = set()
    for capture in captures:
        capture_id = capture.get("id")
        if (
            not isinstance(capture_id, str)
            or not re.fullmatch(r"[A-Za-z0-9]{1,64}", capture_id)
            or capture_id in seen
        ):
            raise ValueError("Invalid or duplicate capture ID")
        seen.add(capture_id)
        amount = capture.get("amount", {})
        value = Decimal(amount.get("value", "NaN"))
        if amount.get("currency_code") != CURRENCY or not value.is_finite() or value <= 0:
            raise ValueError("Unexpected capture amount or currency")
        total += value
    if total != Decimal(f"{reg['price']:.2f}"):
        raise ValueError("Captured amount does not match the registration")
    return captures


def record_completed_order(db, reg, order):
    try:
        captures = completed_captures(order, reg)
    except (ValueError, InvalidOperation, TypeError, KeyError, AttributeError):
        with write_transaction(db):
            db.execute("UPDATE registrations SET payment_review=1 WHERE id=?", (reg["id"],))
        app.logger.error("PayPal order validation failed for registration id=%s", reg["id"])
        return "payment_review"
    if captures is None:
        return None
    return finalize_paid_registration(db, reg["id"], captures)


@app.route("/api/create-order", methods=["POST"])
@limiter.limit("20 per minute")
def api_create_order():
    registration_id = positive_id(json_object(), "registration_id")
    db = get_db()
    release_stale_holds(db)
    with write_transaction(db):
        reg = db.execute("SELECT * FROM registrations WHERE id=?", (registration_id,)).fetchone()
        if not owns_registration(reg):
            return jsonify(error="Registrierung nicht gefunden."), 404
        if reg["status"] != "pending" or reg["payment_method"] != "paypal" or reg["payment_review"]:
            return jsonify(error="Diese Registrierung kann nicht mehr bezahlt werden."), 409
        if reg["paypal_order_id"]:
            return jsonify(order_id=reg["paypal_order_id"])
        # Extended holds can outlive PayPal's idempotency retention. Do not
        # blindly retry an unresolved creation after the safe retry window.
        if reg["create_attempted_at"] and utcnow() - datetime.fromisoformat(
            reg["create_attempted_at"]
        ) >= timedelta(hours=5):
            db.execute("UPDATE registrations SET payment_review=1 WHERE id=?", (registration_id,))
            return booking_response("payment_review")
        db.execute(
            "UPDATE registrations SET create_attempted_at=COALESCE(create_attempted_at, ?) WHERE id=?",
            (utcnow().isoformat(), registration_id),
        )
        # Persist one key before network I/O so retries and workers use the same operation.
        if not reg["create_request_id"]:
            db.execute(
                "UPDATE registrations SET create_request_id=?, capture_request_id=? WHERE id=?",
                (str(uuid.uuid4()), str(uuid.uuid4()), registration_id),
            )
            reg = db.execute(
                "SELECT * FROM registrations WHERE id=?", (registration_id,)
            ).fetchone()
    try:
        order = paypal_create_order(reg["price"], str(registration_id), reg["create_request_id"])
        order_id = order.get("id")
        if not isinstance(order_id, str) or not re.fullmatch(r"[A-Za-z0-9]{1,64}", order_id):
            raise ValueError("Invalid PayPal order ID")
    except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError):
        app.logger.warning(
            "PayPal order creation unresolved for registration id=%s", registration_id
        )
        return paypal_unavailable()
    with write_transaction(db):
        current = db.execute(
            "SELECT * FROM registrations WHERE id=?", (registration_id,)
        ).fetchone()
        if current["paypal_order_id"] and current["paypal_order_id"] != order_id:
            db.execute("UPDATE registrations SET payment_review=1 WHERE id=?", (registration_id,))
            return jsonify(error="Die Zahlung muss vom Veranstalter geprüft werden."), 409
        db.execute(
            "UPDATE registrations SET paypal_order_id=? WHERE id=? AND paypal_order_id IS NULL",
            (order_id, registration_id),
        )
        # Retain the mapping even if a cancellation happened during the API request.
        if current["status"] != "pending" or deadline_for(current) <= utcnow():
            return (
                jsonify(error="Diese Reservierung ist inzwischen abgelaufen oder storniert."),
                409,
            )
    return jsonify(order_id=order_id)


@app.route("/api/capture-order", methods=["POST"])
@limiter.limit("20 per minute")
def api_capture_order():
    order_id = text_field(json_object(), "order_id", 64, required=True)
    if not re.fullmatch(r"[A-Za-z0-9]+", order_id):
        raise BadRequest("Ungültige Bestellnummer.")
    db = get_db()
    reg = db.execute("SELECT * FROM registrations WHERE paypal_order_id=?", (order_id,)).fetchone()
    if not owns_registration(reg):
        return jsonify(error="Bestellung nicht gefunden."), 404
    # Reconcile first: a previous capture may have succeeded despite a timeout.
    try:
        order = paypal_get_order(order_id)
        outcome = record_completed_order(db, reg, order)
        if outcome:
            return booking_response(outcome)
        release_stale_holds(db)
        with write_transaction(db):
            reg = db.execute("SELECT * FROM registrations WHERE id=?", (reg["id"],)).fetchone()
            if reg["payment_review"]:
                return booking_response("payment_review")
            if reg["status"] != "pending":
                return jsonify(error="Diese Reservierung kann nicht mehr bezahlt werden."), 409
            if not reg["capture_request_id"]:
                db.execute(
                    "UPDATE registrations SET capture_request_id=? WHERE id=?",
                    (str(uuid.uuid4()), reg["id"]),
                )
                reg = db.execute("SELECT * FROM registrations WHERE id=?", (reg["id"],)).fetchone()
        try:
            order = paypal_capture_order(order_id, reg["capture_request_id"])
            if order.get("status") == "COMPLETED" and not order.get("purchase_units"):
                order = paypal_get_order(order_id)
        except requests.RequestException:
            # A failed response is not proof that no money moved.
            order = paypal_get_order(order_id)
            if order.get("status") != "COMPLETED":
                return paypal_unavailable()
        outcome = record_completed_order(db, reg, order)
        if outcome:
            return booking_response(outcome)
        return jsonify(error="Zahlung noch nicht abgeschlossen. Bitte versuche es erneut."), 402
    except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError):
        app.logger.warning("PayPal capture unresolved for registration id=%s", reg["id"])
        return paypal_unavailable()


@app.route("/webhooks/paypal", methods=["POST"])
@csrf.exempt
@limiter.limit("60 per minute")
def paypal_webhook():
    event = json_object()
    try:
        if not paypal_verify_webhook_signature(request.headers, event):
            return jsonify(error="invalid signature"), 400
        if event.get("event_type") == "PAYMENT.CAPTURE.COMPLETED":
            resource = event.get("resource", {})
            order_id = resource.get("supplementary_data", {}).get("related_ids", {}).get("order_id")
            if not isinstance(order_id, str) or not re.fullmatch(r"[A-Za-z0-9]{1,64}", order_id):
                raise BadRequest("Invalid order ID")
            db = get_db()
            reg = db.execute(
                "SELECT * FROM registrations WHERE paypal_order_id=?", (order_id,)
            ).fetchone()
            if reg is None:
                # A creation request may still be persisting the order mapping.
                return jsonify(error="Order mapping not available yet"), 503
            outcome = record_completed_order(db, reg, paypal_get_order(order_id))
            if outcome is None:
                return jsonify(error="Capture not available yet"), 503
        return jsonify(ok=True)
    except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError):
        app.logger.warning("PayPal webhook processing unresolved")
        return jsonify(error="Payment verification temporarily unavailable"), 503
