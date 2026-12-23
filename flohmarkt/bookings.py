from datetime import timedelta

from werkzeug.exceptions import BadRequest

from .config import CURRENCY, MAX_DAILY_RESERVATIONS_PER_EMAIL, MAX_OPEN_RESERVATIONS
from .utils import utcnow
from .database import write_transaction
from .events import active_event, active_event_id, booking_expiry, deadline_for, tariff_for
from .emails import queue_cancellation_notice, queue_email
from .waitlist import remove_waitlist_entry


def reservation_limit_error(db, owner, email):
    """Check the limits inside the caller's write transaction."""
    address = email.casefold()
    event_id = active_event_id(db)
    pending = db.execute(
        "SELECT owner_id, email FROM registrations WHERE status='pending' AND event_id=?",
        (event_id,),
    ).fetchall()
    if (
        max(
            sum(reg["owner_id"] == owner for reg in pending),
            sum(reg["email"].casefold() == address for reg in pending),
        )
        >= MAX_OPEN_RESERVATIONS
    ):
        return (
            f"Es sind höchstens {MAX_OPEN_RESERVATIONS} offene Reservierungen gleichzeitig möglich. "
            "Bitte bezahle zuerst eine davon oder kontaktiere den Veranstalter."
        )
    recent = db.execute(
        "SELECT email FROM registrations WHERE event_id=? AND created_at>?",
        (event_id, (utcnow() - timedelta(days=1)).isoformat()),
    ).fetchall()
    if sum(reg["email"].casefold() == address for reg in recent) >= MAX_DAILY_RESERVATIONS_PER_EMAIL:
        return "Für diese E-Mail-Adresse gab es heute zu viele Reservierungen. Bitte versuche es morgen erneut."
    return None


def reserve_voucher(db, code):
    """Validate and reserve one use inside the caller's write transaction.
    Returns (voucher_row, error_message) – error_message is None on success."""
    code = (code or "").strip()
    if not code:
        return None, None

    voucher = db.execute("SELECT * FROM vouchers WHERE code = ? COLLATE NOCASE", (code,)).fetchone()
    if voucher is None or not voucher["active"]:
        return None, "Dieser Gutscheincode ist ungültig."
    if voucher["used_count"] >= voucher["max_uses"]:
        return None, "Dieser Gutscheincode wurde bereits vollständig eingelöst."

    cur = db.execute(
        "UPDATE vouchers SET used_count=used_count+1 WHERE id=? AND active=1 AND used_count<max_uses",
        (voucher["id"],),
    )
    if cur.rowcount != 1:
        return None, "Dieser Gutscheincode wurde bereits vollständig eingelöst."
    return voucher, None


def release_voucher(db, code):
    """Releases a reserved/redeemed use of a voucher code again
    (on an expired reservation or a cancellation)."""
    if not code:
        return
    db.execute(
        "UPDATE vouchers SET used_count = MAX(0, used_count - 1) WHERE code = ? COLLATE NOCASE",
        (code.strip(),),
    )


def cancel_registration_locked(db, reg):
    """Release only this registration's table and voucher under the write lock."""
    if reg["status"] == "cancelled":
        return False
    release_voucher(db, reg["voucher_code"])
    db.execute(
        "UPDATE registrations SET status='cancelled', "
        "payment_review=CASE WHEN status='paid' OR payment_received_at IS NOT NULL "
        "THEN 1 ELSE payment_review END WHERE id=?",
        (reg["id"],),
    )
    db.execute(
        "UPDATE tables SET status='free', held_at=NULL, registration_id=NULL "
        "WHERE id=? AND registration_id=?",
        (reg["table_id"], reg["id"]),
    )
    db.execute(
        "UPDATE email_outbox SET cancelled_at=? WHERE registration_id=? AND sent_at IS NULL",
        (utcnow().isoformat(), reg["id"]),
    )
    return True


def cancel_with_notice_locked(db, reg, reason):
    """Cancel on behalf of the organizer and inform the participant."""
    if not cancel_registration_locked(db, reg):
        return False
    db.execute("UPDATE registrations SET cancel_reason=? WHERE id=?", (reason or None, reg["id"]))
    updated = db.execute("SELECT * FROM registrations WHERE id=?", (reg["id"],)).fetchone()
    queue_cancellation_notice(db, "cancelled", updated)
    return True


def updated_table_number(db, reg):
    return db.execute("SELECT number FROM tables WHERE id=?", (reg["table_id"],)).fetchone()[0]


def free_table_by_number(db, number):
    """Resolve a submitted table number to a free, active table of the current event."""
    if len(number) > 10 or not number.isdecimal() or not 1 <= int(number) <= 2147483647:
        raise BadRequest("Bitte einen gültigen Zieltisch auswählen.")
    target = db.execute(
        "SELECT * FROM tables WHERE number=? AND active=1 AND event_id=?",
        (int(number), active_event_id(db)),
    ).fetchone()
    if target is None or target["status"] != "free":
        raise BadRequest("Der Zieltisch ist nicht mehr frei. Bitte wähle einen anderen Tisch.")
    return target


def restore_registration_locked(db, reg, form):
    """Give a cancelled booking from the history a free table again (write lock held).

    Money already recorded makes the booking 'paid' and the table 'booked';
    otherwise the booking becomes 'pending' with a fresh payment deadline.
    Price, voucher and bank transfer reference of the original booking are kept.
    """
    if reg["status"] != "cancelled":
        raise BadRequest("Nur stornierte Buchungen können einem Tisch zugewiesen werden.")
    target = free_table_by_number(db, form.get("table", ""))
    target_tariff = tariff_for(db, target)
    if target_tariff["amount_cents"] != round(reg["price"] * 100) and form.get("keep_price") != "yes":
        raise BadRequest(
            f"Der Zieltisch kostet regulär {target_tariff['amount_cents'] / 100:.2f} {CURRENCY}. Bitte die Zuweisung zum bisherigen Buchungspreis ausdrücklich bestätigen."
        )
    if reg["voucher_code"]:
        _, error = reserve_voucher(db, reg["voucher_code"])
        if error:
            raise BadRequest(f"Der Gutschein {reg['voucher_code']} kann nicht erneut eingelöst werden: {error}")
    now = utcnow().isoformat()
    # Money that arrived after the hold expired (bank transfer) can be recorded
    # in the same step instead of restoring first and confirming afterwards.
    paid = bool(reg["payment_received_at"]) or form.get("payment_received") == "yes"
    db.execute(
        "UPDATE registrations SET cancel_reason=NULL, cancel_requested_at=NULL, "
        "cancel_request_note=NULL, cancel_declined_at=NULL WHERE id=?",
        (reg["id"],),
    )
    db.execute(
        "UPDATE email_outbox SET cancelled_at=? WHERE registration_id=? AND sent_at IS NULL "
        "AND cancelled_at IS NULL AND (kind LIKE 'cancelled%' OR kind LIKE 'expired%')",
        (now, reg["id"]),
    )
    if paid:
        db.execute(
            "UPDATE registrations SET status='paid', table_id=?, payment_review=0, expires_at=NULL, "
            "payment_received_at=COALESCE(payment_received_at, ?) WHERE id=?",
            (target["id"], now, reg["id"]),
        )
        cur = db.execute(
            "UPDATE tables SET status='booked', held_at=?, registration_id=? WHERE id=? AND status='free'",
            (now, reg["id"], target["id"]),
        )
    else:
        expires_at = booking_expiry(db, reg["payment_method"], now)
        db.execute(
            "UPDATE registrations SET status='pending', table_id=?, expires_at=? WHERE id=?",
            (target["id"], expires_at, reg["id"]),
        )
        cur = db.execute(
            "UPDATE tables SET status='held', held_at=?, registration_id=? WHERE id=? AND status='free'",
            (now, reg["id"], target["id"]),
        )
    if cur.rowcount != 1:
        raise RuntimeError("Table ownership changed inside a write transaction")
    return paid


def release_stale_holds(db):
    with write_transaction(db):
        now = utcnow()
        pending = db.execute("SELECT * FROM registrations WHERE status='pending'").fetchall()
        for reg in pending:
            if deadline_for(reg) <= now and cancel_registration_locked(db, reg):
                if reg["payment_method"] == "sepa" and not reg["payment_received_at"]:
                    queue_cancellation_notice(db, "expired", reg)


def finalize_paid_registration(db, registration_id, captures=None, *, manual_sepa=False):
    """Record received money separately from allocation, using fresh locked state."""
    with write_transaction(db):
        reg = db.execute("SELECT * FROM registrations WHERE id=?", (registration_id,)).fetchone()
        if reg is None:
            return "not_found"
        if manual_sepa:
            # Validate inside the same write lock as payment confirmation so a
            # stale admin page cannot confirm a cancelled or archived booking.
            table = db.execute("SELECT * FROM tables WHERE id=?", (reg["table_id"],)).fetchone()
            if (
                reg["payment_method"] != "sepa"
                or reg["event_id"] != active_event_id(db)
                or reg["status"] != "pending"
                or reg["payment_received_at"]
                or deadline_for(reg) <= utcnow()
                or table is None
                or table["status"] != "held"
                or table["registration_id"] != registration_id
            ):
                return "manual_confirmation_not_allowed"
        now = utcnow().isoformat()
        if captures is not None:
            for capture in captures:
                existing = db.execute(
                    "SELECT registration_id FROM payment_receipts WHERE capture_id=?",
                    (capture["id"],),
                ).fetchone()
                if existing and existing["registration_id"] != registration_id:
                    raise ValueError("Capture is already assigned to another registration")
                db.execute(
                    "INSERT OR IGNORE INTO payment_receipts VALUES (?, ?, ?, ?, ?)",
                    (
                        capture["id"],
                        registration_id,
                        capture["amount"]["value"],
                        capture["amount"]["currency_code"],
                        now,
                    ),
                )
        db.execute(
            "UPDATE registrations SET payment_received_at=COALESCE(payment_received_at, ?) WHERE id=?",
            (now, registration_id),
        )
        table = db.execute("SELECT * FROM tables WHERE id=?", (reg["table_id"],)).fetchone()
        if (
            reg["status"] == "paid"
            and table["status"] == "booked"
            and table["registration_id"] == registration_id
        ):
            return "already_booked"
        if reg["status"] == "cancelled" and reg["payment_received_at"]:
            return "payment_received_unallocated"
        if (
            reg["status"] != "pending"
            or deadline_for(reg) <= utcnow()
            or table["status"] != "held"
            or table["registration_id"] != registration_id
        ):
            if reg["status"] == "pending":
                cancel_registration_locked(db, reg)
            db.execute("UPDATE registrations SET payment_review=1 WHERE id=?", (registration_id,))
            return "payment_received_unallocated"
        cur = db.execute(
            "UPDATE tables SET status='booked' WHERE id=? AND status='held' AND registration_id=?",
            (reg["table_id"], registration_id),
        )
        if cur.rowcount != 1:
            raise RuntimeError("Table ownership changed inside a write transaction")
        db.execute(
            "UPDATE registrations SET status='paid' WHERE id=? AND status='pending'",
            (registration_id,),
        )
        db.execute(
            "UPDATE email_outbox SET cancelled_at=? WHERE registration_id=? AND kind IN ('reminder','sepa') AND sent_at IS NULL",
            (now, registration_id),
        )
        queue_email(db, "confirmation", reg)
        entry = db.execute(
            "SELECT id FROM waitlist WHERE event_id=? AND email=?", (reg["event_id"], reg["email"])
        ).fetchone()
        if entry:
            remove_waitlist_entry(db, entry["id"])
        return "booked"


def participant_rows(db):
    """Current participants only; cancelled payment reviews are not attendees."""
    event = active_event(db)
    registrations = db.execute(
        """SELECT r.name, r.status, r.price, r.payment_received_at, r.payment_review,
                  t.number AS table_number
           FROM registrations r JOIN tables t ON t.id=r.table_id
           WHERE r.event_id=? AND t.event_id=r.event_id
             AND r.status IN ('pending', 'paid')
           ORDER BY t.number, r.id""",
        (event["id"],),
    ).fetchall()
    rows = []
    for reg in registrations:
        paid = reg["status"] == "paid" or bool(reg["payment_received_at"])
        review = bool(reg["payment_review"])
        rows.append({
            "table_number": reg["table_number"],
            "name": reg["name"],
            "payment": "Zahlung prüfen" if review else "bezahlt" if paid else "offen",
            # A payment under review has no reliably known outstanding amount.
            "outstanding": None if review else 0 if paid else reg["price"],
        })
    return event, rows
