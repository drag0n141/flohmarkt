import csv
import io
import re
from datetime import timedelta

from flask import Response, flash, redirect, render_template, request, url_for
from werkzeug.exceptions import BadRequest

from ..config import ARCHIVED_REGISTRATION_MESSAGE, CURRENCY
from ..web import app, flash_error, login_required
from ..utils import csv_safe_cell, text_field, utcnow
from ..database import get_db, get_setting, write_transaction
from ..events import active_event, active_event_id, deadline_for, display_deadline, tariff_for
from ..bookings import (
    cancel_registration_locked,
    cancel_with_notice_locked,
    finalize_paid_registration,
    free_table_by_number,
    participant_rows,
    release_stale_holds,
    restore_registration_locked,
    updated_table_number,
)
from ..emails import refresh_pending_emails


@app.route("/admin")
@login_required
def admin_dashboard():
    db = get_db()
    release_stale_holds(db)

    view = request.args.get("view")
    view = view if view in ("history", "plan") else "active"
    search = request.args.get("q", "").strip()[:200]
    booking_filter = request.args.get("filter", "")
    booking_filter = booking_filter if booking_filter in ("pending", "review", "cancellation") else ""
    status_filter = (
        "r.status = 'cancelled'"
        if view == "history"
        else "(r.status != 'cancelled' OR r.payment_review=1)"
    )

    event = active_event(db)
    rows = db.execute(
        f"""
        SELECT r.id, r.name, r.email, r.phone, r.status, r.created_at, r.price, r.voucher_code,
               r.payment_method, r.payment_reference, r.payment_received_at, r.payment_review, r.cancel_requested_at, r.expires_at, t.number AS table_number
        FROM registrations r
        JOIN tables t ON t.id = r.table_id
        WHERE {status_filter} AND r.event_id = ?
        ORDER BY t.number
        """,
        (event["id"],),
    ).fetchall()
    if search:
        term = search.casefold()
        rows = [
            r
            for r in rows
            if any(
                term in str(r[key] or "").casefold()
                for key in ("name", "email", "payment_reference")
            )
            or term == str(r["table_number"])
        ]
    if booking_filter == "pending":
        rows = [r for r in rows if r["status"] == "pending" and not r["payment_received_at"]]
    elif booking_filter == "review":
        rows = [r for r in rows if r["payment_review"]]
    elif booking_filter == "cancellation":
        rows = [r for r in rows if r["cancel_requested_at"] and r["status"] != "cancelled"]
    stats = db.execute(
        "SELECT status, COUNT(*) AS n FROM tables WHERE active=1 AND event_id=(SELECT id FROM events WHERE archived_at IS NULL) GROUP BY status"
    ).fetchall()
    stats = {r["status"]: r["n"] for r in stats}

    image = get_setting(db, "floorplan_image")
    plan_tables = db.execute("""
        SELECT number, status, pos_x, pos_y
        FROM tables
        WHERE event_id=(SELECT id FROM events WHERE archived_at IS NULL) AND pos_x IS NOT NULL AND pos_y IS NOT NULL
        ORDER BY number
        """).fetchall()

    return render_template(
        "admin_dashboard.html",
        registrations=rows,
        search=search,
        booking_filter=booking_filter,
        display_deadline=display_deadline,
        stats=stats,
        num_tables=db.execute(
            "SELECT COUNT(*) FROM tables WHERE event_id=? AND active=1", (active_event_id(db),)
        ).fetchone()[0],
        currency=CURRENCY,
        floorplan_image_url=url_for("static", filename=f"uploads/{image}") if image else None,
        plan_tables=plan_tables,
        view=view,
        event=event,
        cancellation_requests=db.execute(
            "SELECT COUNT(*) FROM registrations WHERE event_id=? AND status!='cancelled' "
            "AND cancel_requested_at IS NOT NULL",
            (event["id"],),
        ).fetchone()[0],
        pending_emails=db.execute(
            "SELECT COUNT(*) FROM email_outbox WHERE sent_at IS NULL AND cancelled_at IS NULL"
        ).fetchone()[0],
        failed_emails=db.execute(
            "SELECT COUNT(*) FROM email_outbox WHERE sent_at IS NULL AND cancelled_at IS NULL AND last_error IS NOT NULL"
        ).fetchone()[0],
    )


@app.route("/admin/participants")
@login_required
def admin_participants():
    export_format = request.args.get("format", "print")
    if export_format not in ("print", "csv"):
        raise BadRequest("Unbekanntes Exportformat.")
    db = get_db()
    release_stale_holds(db)
    event, rows = participant_rows(db)
    generated_at = utcnow().isoformat()
    if export_format == "csv":
        output = io.StringIO(newline="")
        writer = csv.writer(output, delimiter=";")
        writer.writerow(["Tisch", "Name", "Zahlungsstatus", "Offener Betrag", "Währung", "Anwesend", "Notizen"])
        for row in rows:
            writer.writerow([
                row["table_number"], csv_safe_cell(row["name"]), row["payment"],
                "" if row["outstanding"] is None else f'{row["outstanding"]:.2f}'.replace(".", ","),
                csv_safe_cell(CURRENCY), "", "",
            ])
        response = Response(output.getvalue().encode("utf-8-sig"), content_type="text/csv; charset=utf-8")
        response.headers["Content-Disposition"] = (
            f'attachment; filename="teilnehmer-veranstaltung-{event["id"]}-{generated_at[:10]}.csv"'
        )
    else:
        response = app.make_response(render_template(
            "admin_participants.html", event=event, participants=rows,
            generated_at=generated_at, currency=CURRENCY,
        ))
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/admin/registrations/<int:registration_id>/edit", methods=["GET", "POST"])
@login_required
def admin_edit_registration(registration_id):
    db = get_db()
    release_stale_holds(db)
    error = None
    status = 200
    if request.method == "POST":
        try:
            with write_transaction(db):
                reg = db.execute(
                    "SELECT * FROM registrations WHERE id=?", (registration_id,)
                ).fetchone()
                if reg is None:
                    raise BadRequest("Registrierung nicht gefunden.")
                if reg["event_id"] != active_event_id(db):
                    raise BadRequest(ARCHIVED_REGISTRATION_MESSAGE)
                version = request.form.get("version", "")
                if (
                    len(version) > 10
                    or not version.isdecimal()
                    or int(version) != reg["edit_version"]
                ):
                    raise BadRequest(
                        "Die Buchung wurde inzwischen bearbeitet. Bitte prüfe die aktuellen Daten und wiederhole die Änderung."
                    )
                busy = db.execute(
                    "SELECT 1 FROM email_outbox WHERE registration_id=? AND sent_at IS NULL "
                    "AND cancelled_at IS NULL AND lease_token IS NOT NULL LIMIT 1",
                    (registration_id,),
                ).fetchone()
                if busy:
                    raise BadRequest(
                        "Eine E-Mail wird gerade verarbeitet. Bitte versuche die Änderung gleich erneut."
                    )
                action = request.form.get("action")
                if action == "contact":
                    name = text_field(request.form, "name", 200, required=True)
                    email = text_field(request.form, "email", 254, required=True)
                    phone = text_field(request.form, "phone", 50)
                    if not re.fullmatch(r"[^\s@,;<>]+@[^\s@,;<>]+\.[^\s@,;<>]+", email):
                        raise BadRequest("Bitte gib eine gültige E-Mail-Adresse an.")
                    db.execute(
                        "UPDATE registrations SET name=?, email=?, phone=? WHERE id=?",
                        (name, email, phone, registration_id),
                    )
                elif action in ("extend", "move"):
                    table = db.execute(
                        "SELECT * FROM tables WHERE id=?", (reg["table_id"],)
                    ).fetchone()
                    if reg["status"] == "pending" and deadline_for(reg) <= utcnow():
                        raise BadRequest("Die Reservierungsfrist ist bereits abgelaufen.")
                    expected = "held" if reg["status"] == "pending" else "booked"
                    if (
                        reg["status"] not in ("pending", "paid")
                        or table is None
                        or table["registration_id"] != registration_id
                        or table["status"] != expected
                    ):
                        raise BadRequest(
                            "Diese Buchung hat keinen aktiven Tisch mehr. Sie kann nicht verlängert oder umgebucht werden."
                        )
                    if action == "extend":
                        hours = request.form.get("hours", "")
                        if reg["status"] != "pending":
                            raise BadRequest("Nur offene Reservierungen können verlängert werden.")
                        if len(hours) > 3 or not hours.isdecimal() or not 1 <= int(hours) <= 720:
                            raise BadRequest(
                                "Bitte eine Verlängerung zwischen 1 und 720 Stunden angeben."
                            )
                        db.execute(
                            "UPDATE registrations SET expires_at=? WHERE id=?",
                            (
                                (deadline_for(reg) + timedelta(hours=int(hours))).isoformat(),
                                registration_id,
                            ),
                        )
                    else:
                        target = free_table_by_number(db, request.form.get("table", ""))
                        target_tariff = tariff_for(db, target)
                        if (
                            target_tariff["amount_cents"] != round(reg["price"] * 100)
                            and request.form.get("keep_price") != "yes"
                        ):
                            raise BadRequest(
                                f"Der Zieltisch kostet regulär {target_tariff['amount_cents'] / 100:.2f} {CURRENCY}. Bitte den Wechsel zum bisherigen Buchungspreis ausdrücklich bestätigen."
                            )
                        db.execute(
                            "UPDATE tables SET status=?, held_at=?, registration_id=? WHERE id=? AND status='free'",
                            (expected, table["held_at"], registration_id, target["id"]),
                        )
                        db.execute(
                            "UPDATE tables SET status='free', held_at=NULL, registration_id=NULL WHERE id=? AND registration_id=?",
                            (table["id"], registration_id),
                        )
                        # Preserve the reference already communicated for bank transfers.
                        db.execute(
                            "UPDATE registrations SET table_id=? WHERE id=?",
                            (target["id"], registration_id),
                        )
                elif action == "restore":
                    restore_registration_locked(db, reg, request.form)
                else:
                    raise BadRequest("Unbekannte Aktion.")
                db.execute(
                    "UPDATE registrations SET edit_version=edit_version+1 WHERE id=?",
                    (registration_id,),
                )
                updated = db.execute(
                    "SELECT * FROM registrations WHERE id=?", (registration_id,)
                ).fetchone()
                refresh_pending_emails(db, updated)
            if action == "restore":
                flash(
                    f"Buchung wiederhergestellt: Tisch {updated_table_number(db, updated)} ist jetzt "
                    + ("vergeben." if updated["status"] == "paid" else f"bis {display_deadline(updated)} reserviert.")
                    + " Es wird keine E-Mail automatisch versendet – bitte informiere den Teilnehmer."
                )
            else:
                flash(
                    "Änderung gespeichert. Noch nicht versendete E-Mails wurden aktualisiert. Bitte informiere den Teilnehmer bei Bedarf über die Änderung."
                )
            return redirect(url_for("admin_edit_registration", registration_id=registration_id))
        except BadRequest as exc:
            error, status = exc.description, 400
    reg = db.execute(
        "SELECT r.*, t.number AS table_number FROM registrations r "
        "JOIN tables t ON t.id=r.table_id WHERE r.id=?",
        (registration_id,),
    ).fetchone()
    if reg is None:
        return "Registrierung nicht gefunden.", 404
    if reg["event_id"] != active_event_id(db):
        flash_error(ARCHIVED_REGISTRATION_MESSAGE)
        return redirect(url_for("admin_event_detail", event_id=reg["event_id"]))
    return (
        render_template(
            "admin_registration_edit.html",
            reg=reg,
            error=error,
            deadline=display_deadline(reg),
            currency=CURRENCY,
            free_tables=db.execute(
                "SELECT t.number, p.amount_cents FROM tables t JOIN tariffs p ON p.id=t.tariff_id WHERE t.status='free' AND t.active=1 AND p.active=1 AND p.visibility='public' AND t.event_id=(SELECT id FROM events WHERE archived_at IS NULL) ORDER BY t.number"
            ).fetchall(),
        ),
        status,
    )


@app.route("/admin/cancel/<int:registration_id>", methods=["POST"])
@login_required
def admin_cancel(registration_id):
    db = get_db()
    notify = request.form.get("notify") == "yes"
    try:
        reason = text_field(request.form, "reason", 300)
    except BadRequest:
        flash_error("Der Stornogrund darf höchstens 300 Zeichen und keine Zeilenumbrüche enthalten.")
        return redirect(url_for("admin_dashboard"))
    with write_transaction(db):
        reg = db.execute("SELECT * FROM registrations WHERE id=?", (registration_id,)).fetchone()
        if reg is not None and reg["event_id"] != active_event_id(db):
            flash_error(ARCHIVED_REGISTRATION_MESSAGE)
        elif reg and (
            cancel_with_notice_locked(db, reg, reason)
            if notify
            else cancel_registration_locked(db, reg)
        ):
            flash(
                "Tisch wurde freigegeben. Bereits eingegangene Zahlungen bitte separat klären."
                + (" Der Teilnehmer wird per E-Mail informiert." if notify else "")
            )
        else:
            flash_error("Diese Registrierung ist bereits storniert oder existiert nicht.")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/decline-cancellation/<int:registration_id>", methods=["POST"])
@login_required
def admin_decline_cancellation(registration_id):
    db = get_db()
    with write_transaction(db):
        updated = db.execute(
            "UPDATE registrations SET cancel_requested_at=NULL, cancel_declined_at=? "
            "WHERE id=? AND event_id=? AND status!='cancelled' AND cancel_requested_at IS NOT NULL",
            (utcnow().isoformat(), registration_id, active_event_id(db)),
        ).rowcount
    if updated:
        flash("Stornoanfrage abgelehnt. Der Teilnehmer sieht das über seinen Buchungslink.")
    else:
        flash_error("Für diese Buchung liegt keine offene Stornoanfrage vor.")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/confirm-sepa/<int:registration_id>", methods=["POST"])
@login_required
def admin_confirm_sepa(registration_id):
    db = get_db()
    reg = db.execute("SELECT * FROM registrations WHERE id=?", (registration_id,)).fetchone()
    if reg is None or reg["payment_method"] != "sepa":
        flash_error("Überweisungsregistrierung nicht gefunden.")
    elif reg["event_id"] != active_event_id(db):
        flash_error(ARCHIVED_REGISTRATION_MESSAGE)
    else:
        outcome = finalize_paid_registration(db, registration_id, manual_sepa=True)
        if outcome in ("booked", "already_booked"):
            flash("Zahlung bestätigt – der Tisch ist vergeben.")
        else:
            flash_error(
                "Zahlungseingang kann nur für eine offene, gültige Überweisungsreservierung erfasst werden."
            )
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/resolve-payment/<int:registration_id>", methods=["POST"])
@login_required
def admin_resolve_payment(registration_id):
    with write_transaction(get_db()):
        get_db().execute("UPDATE registrations SET payment_review=0 WHERE id=?", (registration_id,))
    flash("Zahlung als geprüft markiert. Es wurde keine automatische Erstattung ausgelöst.")
    return redirect(url_for("admin_dashboard"))
