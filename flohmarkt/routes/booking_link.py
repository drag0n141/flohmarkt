from flask import abort, make_response, redirect, render_template, request, url_for
from werkzeug.exceptions import BadRequest

from ..config import CURRENCY, DEFAULT_EVENT_TITLE
from ..web import app, limiter
from ..utils import text_field, utcnow
from ..database import get_db, get_setting, write_transaction
from ..events import active_event_id, display_deadline
from ..bookings import release_stale_holds
from ..bank import transfer_details
from ..links import booking_from_token


def can_request_cancellation(db, reg):
    return (
        reg["status"] in ("pending", "paid")
        and reg["event_id"] == active_event_id(db)
        and not reg["cancel_requested_at"]
        and not reg["cancel_declined_at"]
    )


def render_booking(db, token, reg, error=None, status=200):
    response = make_response(
        render_template(
            "booking.html",
            token=token,
            reg=reg,
            error=error,
            deadline=display_deadline(reg),
            transfer=transfer_details(db, reg),
            currency=CURRENCY,
            can_cancel=can_request_cancellation(db, reg),
            event_title=get_setting(db, "event_title", DEFAULT_EVENT_TITLE),
        ),
        status,
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


@app.route("/buchung/<token>")
@limiter.limit("60 per minute")
def booking_page(token):
    db = get_db()
    release_stale_holds(db)
    reg = booking_from_token(db, token)
    if reg is None:
        abort(404)
    return render_booking(db, token, reg)


@app.route("/buchung/<token>/storno", methods=["POST"])
@limiter.limit("10 per minute")
def booking_request_cancellation(token):
    db = get_db()
    release_stale_holds(db)
    reg = booking_from_token(db, token)
    if reg is None:
        abort(404)
    try:
        note = text_field(request.form, "note", 300)
    except BadRequest:
        error = "Die Nachricht darf höchstens 300 Zeichen und keine Zeilenumbrüche enthalten."
        return render_booking(db, token, reg, error, 400)
    with write_transaction(db):
        reg = booking_from_token(db, token)
        if reg is None:
            abort(404)
        if can_request_cancellation(db, reg):
            db.execute(
                "UPDATE registrations SET cancel_requested_at=?, cancel_request_note=? WHERE id=?",
                (utcnow().isoformat(), note or None, reg["id"]),
            )
    return redirect(url_for("booking_page", token=token), 303)
