import re
import uuid
from datetime import timezone

import requests
from flask import jsonify, render_template, request, session, url_for
from werkzeug.exceptions import BadRequest

from ..config import (
    CURRENCY,
    DEFAULT_EVENT_INFO,
    DEFAULT_EVENT_TITLE,
    PAYPAL_CLIENT_ID,
)
from ..web import app, browser_owner, limiter, owns_registration
from ..utils import json_object, money_cents, positive_id, public_name, text_field, utcnow
from ..database import get_db, get_setting, write_transaction
from ..events import (
    active_event,
    active_event_id,
    booking_expiry,
    configuration_ready,
    deadline_for,
    display_deadline,
    tariff_for,
)
from ..bookings import release_stale_holds, reservation_limit_error, reserve_voucher
from ..payment_methods import enabled_payment_methods
from ..paypal import paypal_get_order
from ..bank import transfer_details
from ..emails import queue_email
from ..waitlist import waitlist_enabled
from .payments import paypal_unavailable, record_completed_order


@app.route("/")
def index():
    browser_owner()
    db = get_db()
    event_title = get_setting(db, "event_title", DEFAULT_EVENT_TITLE)
    event_info = get_setting(db, "event_info", DEFAULT_EVENT_INFO)
    faq_items = db.execute("SELECT id, question, answer FROM faq ORDER BY id").fetchall()
    methods = enabled_payment_methods(db)
    own = owned_current_booking(db)
    unfinished_paypal = bool(
        own and own["payment_method"] == "paypal" and own["status"] == "pending"
    )
    return render_template(
        "index.html",
        currency=CURRENCY,
        paypal_client_id=PAYPAL_CLIENT_ID,
        load_paypal="paypal" in methods or unfinished_paypal,
        payment_methods_enabled=methods,
        sepa_hold_hours=active_event(db)["sepa_hold_hours"],
        event_title=event_title,
        event_info=event_info,
        faq_items=faq_items,
        booking_ready=configuration_ready(db),
        waitlist_enabled=waitlist_enabled(),
        event_id=active_event_id(db),
    )


@app.route("/api/tables")
def api_tables():
    db = get_db()
    release_stale_holds(db)
    rows = db.execute(
        "SELECT * FROM tables WHERE event_id=? ORDER BY number", (active_event_id(db),)
    ).fetchall()
    ready = configuration_ready(db)
    result = []
    for row in rows:
        try:
            tariff = tariff_for(db, row)
        except BadRequest:
            tariff = None
        result.append(
            {
                "number": row["number"],
                "status": row["status"] if ready and row["active"] and tariff else "disabled",
                "price": tariff["amount_cents"] / 100 if tariff else None,
                "tariff_name": tariff["name"] if tariff else None,
            }
        )
    return jsonify(result)


@app.route("/api/floorplan-config")
def api_floorplan_config():
    db = get_db()
    image = get_setting(db, "floorplan_image")
    rows = db.execute(
        "SELECT number, pos_x, pos_y FROM tables WHERE event_id=(SELECT id FROM events WHERE archived_at IS NULL) AND pos_x IS NOT NULL AND pos_y IS NOT NULL ORDER BY number"
    ).fetchall()
    return jsonify(
        {
            "image_url": url_for("static", filename=f"uploads/{image}") if image else None,
            "tables": [{"number": r["number"], "x": r["pos_x"], "y": r["pos_y"]} for r in rows],
        }
    )


@app.route("/api/check-voucher")
@limiter.limit("30 per minute")
def api_check_voucher():
    """Validates a voucher code WITHOUT reserving it – used for the live
    display in the form, before the actual registration happens."""
    code = (request.args.get("code") or "").strip()
    if not code:
        return jsonify({"valid": False})

    db = get_db()
    release_stale_holds(db)
    voucher = db.execute("SELECT * FROM vouchers WHERE code = ? COLLATE NOCASE", (code,)).fetchone()

    if voucher is None or not voucher["active"] or voucher["used_count"] >= voucher["max_uses"]:
        return jsonify({"valid": False})

    table = db.execute(
        "SELECT * FROM tables WHERE number=? AND event_id=? AND active=1",
        (request.args.get("table"), active_event_id(db)),
    ).fetchone()
    if table is None:
        return jsonify(valid=False)
    try:
        tariff = tariff_for(db, table, voucher)
    except BadRequest as exc:
        return jsonify(valid=False, error=exc.description)
    return jsonify(valid=True, price=tariff["amount_cents"] / 100, tariff_name=tariff["name"])


@app.route("/api/register", methods=["POST"])
@limiter.limit("20 per minute")
@limiter.limit("15 per hour;40 per day", deduct_when=lambda response: response.status_code == 200)
def api_register():
    data = json_object()
    name = public_name(data)
    email = text_field(data, "email", 254, required=True)
    if not re.fullmatch(r"[^\s@,;<>]+@[^\s@,;<>]+\.[^\s@,;<>]+", email):
        raise BadRequest("Bitte gib eine gültige E-Mail-Adresse an.")
    phone = text_field(data, "phone", 50)
    table_number = positive_id(data, "table")
    voucher_input = text_field(data, "voucher", 128)
    db = get_db()
    methods = enabled_payment_methods(db)
    payment_method = text_field(data, "payment_method", 20) or methods[0]
    if payment_method not in methods:
        raise BadRequest("Diese Zahlungsart ist nicht verfügbar. Bitte lade die Seite neu.")
    owner = browser_owner()
    release_stale_holds(db)
    with write_transaction(db):
        if "event_id" in data and data["event_id"] != active_event_id(db):
            return (
                jsonify(error="Die Veranstaltung wurde gewechselt. Bitte die Seite neu laden."),
                409,
            )
        if not configuration_ready(db):
            return (
                jsonify(
                    error="Die Buchung ist noch nicht eingerichtet oder die Buchungsfrist ist abgelaufen."
                ),
                409,
            )
        table = db.execute(
            "SELECT * FROM tables WHERE number=? AND event_id=? AND active=1",
            (table_number, active_event_id(db)),
        ).fetchone()
        if table is None:
            return jsonify(error="Tisch existiert nicht."), 404
        if table["status"] != "free":
            existing = db.execute(
                "SELECT * FROM registrations WHERE id=?", (table["registration_id"],)
            ).fetchone()
            if (
                owns_registration(existing)
                and existing["event_id"] == active_event_id(db)
                and existing["status"] in ("pending", "paid")
            ):
                return jsonify(public_booking(existing, table_number))
            return jsonify(error="Dieser Tisch ist leider nicht mehr verfügbar."), 409
        limit_error = reservation_limit_error(db, owner, email)
        if limit_error:
            return jsonify(error=limit_error), 429
        base_tariff = tariff_for(db, table)
        tariff, voucher_code = base_tariff, None
        if voucher_input:
            voucher, error = reserve_voucher(db, voucher_input)
            if error:
                raise BadRequest(error)
            tariff, voucher_code = tariff_for(db, table, voucher), voucher["code"]
        if (
            "expected_price" in data
            and money_cents(data["expected_price"]) != tariff["amount_cents"]
        ):
            raise BadRequest(
                "Der Preis wurde inzwischen geändert. Bitte den Tisch erneut auswählen und den aktuellen Preis prüfen."
            )
        price = tariff["amount_cents"] / 100
        now = utcnow().isoformat()
        expires_at = booking_expiry(db, payment_method, now)
        cur = db.execute(
            "INSERT INTO registrations (name, email, phone, table_id, status, created_at, price, "
            "voucher_code, payment_method, owner_id, create_request_id, capture_request_id, event_id) "
            "VALUES (?, ?, ?, ?, 'pending', ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                name,
                email,
                phone,
                table["id"],
                now,
                price,
                voucher_code,
                payment_method,
                owner,
                str(uuid.uuid4()),
                str(uuid.uuid4()),
                active_event_id(db),
            ),
        )
        registration_id = cur.lastrowid
        cur = db.execute(
            "UPDATE tables SET status='held', held_at=?, registration_id=? "
            "WHERE id=? AND status='free'",
            (now, registration_id, table["id"]),
        )
        if cur.rowcount != 1:
            raise RuntimeError("Table ownership changed inside a write transaction")
        # Keep the table-only transfer reference chosen for this event.
        reference = f"FLOHMARKT-{table_number}"
        db.execute(
            "UPDATE registrations SET payment_reference=?, expires_at=?, tariff_id=?, tariff_name=?, base_price_cents=?, price_cents=? WHERE id=?",
            (
                reference,
                expires_at,
                tariff["id"],
                tariff["name"],
                base_tariff["amount_cents"],
                tariff["amount_cents"],
                registration_id,
            ),
        )
        reg = db.execute("SELECT * FROM registrations WHERE id=?", (registration_id,)).fetchone()
        if payment_method == "sepa":
            queue_email(db, "sepa", reg)
    return jsonify(public_booking(reg, table_number))


def public_booking(reg, table_number):
    """Only disclose this summary after validating the browser owner."""
    status = "review" if reg["payment_review"] else reg["status"]
    return {
        "registration_id": reg["id"],
        "table": table_number,
        "price": reg["price"],
        "currency": CURRENCY,
        "voucher_applied": bool(reg["voucher_code"]),
        "payment_method": reg["payment_method"],
        "status": status,
        "reference": reg["payment_reference"],
        "deadline": display_deadline(reg),
        "expires_at": deadline_for(reg).replace(tzinfo=timezone.utc).isoformat(),
        "server_time": utcnow().replace(tzinfo=timezone.utc).isoformat(),
        "has_order": bool(reg["paypal_order_id"]),
        "transfer": transfer_details(get_db(), reg),
    }


def owned_current_booking(db, registration_id=None):
    owner = session.get("booking_owner")
    if not owner:
        return None
    if registration_id is None:
        return db.execute(
            "SELECT r.*, t.number AS table_number FROM registrations r "
            "JOIN tables t ON t.id=r.table_id WHERE r.owner_id=? AND r.event_id=? "
            "ORDER BY r.id DESC LIMIT 1",
            (owner, active_event_id(db)),
        ).fetchone()
    return db.execute(
        "SELECT r.*, t.number AS table_number FROM registrations r "
        "JOIN tables t ON t.id=r.table_id WHERE r.id=? AND r.owner_id=? AND r.event_id=?",
        (registration_id, owner, active_event_id(db)),
    ).fetchone()


@app.route("/api/booking")
@limiter.limit("60 per minute")
def api_booking():
    db = get_db()
    release_stale_holds(db)
    reg = owned_current_booking(db)
    response = jsonify(booking=public_booking(reg, reg["table_number"]) if reg else None)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/api/booking/check", methods=["POST"])
@limiter.limit("20 per minute")
def api_check_booking():
    registration_id = positive_id(json_object(), "registration_id")
    db = get_db()
    reg = owned_current_booking(db, registration_id)
    if reg is None:
        return jsonify(error="Buchung nicht gefunden."), 404
    # Reconcile an existing order only. Checking status never initiates a charge.
    if reg["payment_method"] == "paypal" and reg["paypal_order_id"] and reg["status"] != "paid":
        try:
            order = paypal_get_order(reg["paypal_order_id"])
            record_completed_order(db, reg, order)
        except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError):
            return paypal_unavailable()
    release_stale_holds(db)
    reg = owned_current_booking(db, registration_id)
    if reg is None:
        return jsonify(error="Dieser Flohmarkt wurde inzwischen archiviert."), 409
    response = jsonify(booking=public_booking(reg, reg["table_number"]))
    response.headers["Cache-Control"] = "no-store"
    return response
