import json
import os

from flask import flash, redirect, render_template, request, url_for

from ..config import CURRENCY, DEFAULT_EVENT_NAME, DEFAULT_EVENT_TITLE, UPLOAD_FOLDER
from ..web import app, flash_error, login_required
from ..database import get_db, get_setting, write_transaction
from ..events import active_event, active_event_id
from ..archive import ARCHIVED_IMAGE_PATTERN, CARRY_OVER_OPTIONS, archive_event, archived_image_url


@app.route("/admin/event", methods=["GET", "POST"])
@login_required
def admin_event():
    db = get_db()

    if request.method == "POST":
        action = request.form.get("action")

        if action == "rename":
            name = (request.form.get("name") or "").strip()
            if not name or len(name) > 120:
                flash_error("Bitte einen Namen mit höchstens 120 Zeichen angeben.")
            else:
                db.execute("UPDATE events SET name=? WHERE id=?", (name, active_event_id(db)))
                db.commit()
                flash("Name wurde gespeichert.")

        elif action == "archive":
            archive_name = (request.form.get("archive_name") or "").strip()
            new_name = (request.form.get("new_name") or "").strip() or DEFAULT_EVENT_NAME
            keep = {value for value in request.form.getlist("keep") if value in CARRY_OVER_OPTIONS}
            if request.form.get("confirm") != "yes":
                flash_error("Bitte bestätige das Archivieren mit dem Häkchen.")
            elif not archive_name or len(archive_name) > 120 or len(new_name) > 120:
                flash_error("Bitte Namen mit höchstens 120 Zeichen angeben.")
            else:
                archive_event(db, archive_name, new_name, keep)
                flash(
                    f"„{archive_name}“ wurde archiviert. „{new_name}“ ist gestartet – "
                    "alle Tische sind wieder frei."
                )

        elif action == "delete":
            event_id = request.form.get("event_id")
            event = db.execute(
                "SELECT * FROM events WHERE id=? AND archived_at IS NOT NULL", (event_id,)
            ).fetchone()
            if event is None:
                flash_error("Nur bereits archivierte Flohmärkte können gelöscht werden.")
            else:
                snapshot = json.loads(event["snapshot"]) if event["snapshot"] else {}
                with write_transaction(db):
                    db.execute(
                        "DELETE FROM email_outbox WHERE registration_id IN "
                        "(SELECT id FROM registrations WHERE event_id=?)",
                        (event["id"],),
                    )
                    db.execute(
                        "DELETE FROM payment_receipts WHERE registration_id IN "
                        "(SELECT id FROM registrations WHERE event_id=?)",
                        (event["id"],),
                    )
                    db.execute("DELETE FROM registrations WHERE event_id=?", (event["id"],))
                    db.execute("DELETE FROM events WHERE id=?", (event["id"],))
                image = snapshot.get("floorplan_image")
                if image and ARCHIVED_IMAGE_PATTERN.fullmatch(image):
                    path = os.path.join(UPLOAD_FOLDER, image)
                    if os.path.exists(path):
                        os.remove(path)
                flash(f"Das Archiv „{event['name']}“ wurde gelöscht.")

        return redirect(url_for("admin_event"))

    event = active_event(db)
    summary = dict(
        registrations=db.execute(
            "SELECT COUNT(*) FROM registrations WHERE event_id=? AND status!='cancelled'",
            (event["id"],),
        ).fetchone()[0],
        booked=db.execute(
            "SELECT COUNT(*) FROM tables WHERE event_id=(SELECT id FROM events WHERE archived_at IS NULL) AND status='booked'"
        ).fetchone()[0],
        held=db.execute(
            "SELECT COUNT(*) FROM tables WHERE event_id=(SELECT id FROM events WHERE archived_at IS NULL) AND status='held'"
        ).fetchone()[0],
        positions=db.execute(
            "SELECT COUNT(*) FROM tables WHERE event_id=(SELECT id FROM events WHERE archived_at IS NULL) AND pos_x IS NOT NULL AND pos_y IS NOT NULL"
        ).fetchone()[0],
        faq=db.execute("SELECT COUNT(*) FROM faq").fetchone()[0],
        vouchers=db.execute("SELECT COUNT(*) FROM vouchers").fetchone()[0],
        floorplan=bool(get_setting(db, "floorplan_image")),
    )
    archived = db.execute("""
        SELECT e.id, e.name, e.created_at, e.archived_at,
               (SELECT COUNT(*) FROM registrations r WHERE r.event_id = e.id) AS registrations
        FROM events e
        WHERE e.archived_at IS NOT NULL
        ORDER BY e.archived_at DESC
        """).fetchall()
    return render_template(
        "admin_event.html",
        event=event,
        summary=summary,
        archived=archived,
        event_title=get_setting(db, "event_title", DEFAULT_EVENT_TITLE),
    )


@app.route("/admin/event/<int:event_id>")
@login_required
def admin_event_detail(event_id):
    db = get_db()
    event = db.execute("SELECT * FROM events WHERE id=?", (event_id,)).fetchone()
    if event is None:
        return "Flohmarkt nicht gefunden.", 404
    if event["archived_at"] is None:
        return redirect(url_for("admin_event"))

    snapshot = json.loads(event["snapshot"]) if event["snapshot"] else {}
    registrations = db.execute(
        "SELECT r.*, t.number AS table_number FROM registrations r "
        "JOIN tables t ON t.id = r.table_id WHERE r.event_id=? ORDER BY t.number",
        (event_id,),
    ).fetchall()
    return render_template(
        "admin_event_detail.html",
        event=event,
        snapshot=snapshot,
        registrations=registrations,
        currency=snapshot.get("currency", CURRENCY),
        floorplan_image_url=archived_image_url(snapshot.get("floorplan_image")),
    )
