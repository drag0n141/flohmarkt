import json
import os
import re
import shutil

from flask import url_for
from werkzeug.exceptions import BadRequest

from .config import (
    CURRENCY,
    DEFAULT_EVENT_INFO,
    DEFAULT_EVENT_TITLE,
    DEFAULT_REMINDER_HOURS,
    UPLOAD_FOLDER,
)
from .utils import utcnow
from .database import get_setting, write_transaction
from .events import active_event, active_event_id, event_tariffs
from .bookings import cancel_registration_locked
from .waitlist import clear_waitlist

# What the admin can carry over into the new event. Everything not listed here
# is always reset, because it belongs to the event that just ended.
CARRY_OVER_OPTIONS = (
    "floorplan",
    "positions",
    "page",
    "faq",
    "emails",
    "vouchers",
    "tariffs",
    "deadlines",
    "tables",
)

ARCHIVED_IMAGE_PATTERN = re.compile(r"floorplan-event\d+\.[a-z0-9]{1,5}")


def archived_image_url(filename):
    """Only serve names this application generated when archiving."""
    if not filename or not ARCHIVED_IMAGE_PATTERN.fullmatch(filename):
        return None
    return url_for("static", filename=f"uploads/{filename}")


def build_event_snapshot(db, event_id, floorplan_image):
    """Freeze the content an event was run with, so the archive stays readable
    after the next event has replaced plan, texts and FAQ."""
    totals = db.execute(
        "SELECT COUNT(*) AS total, "
        "COALESCE(SUM(CASE WHEN status='paid' THEN 1 ELSE 0 END), 0) AS paid, "
        "COALESCE(SUM(CASE WHEN status='paid' THEN price ELSE 0 END), 0) AS revenue "
        "FROM registrations WHERE event_id=?",
        (event_id,),
    ).fetchone()
    plan_tables = db.execute(
        "SELECT number, pos_x, pos_y FROM tables "
        "WHERE event_id=(SELECT id FROM events WHERE archived_at IS NULL) AND pos_x IS NOT NULL AND pos_y IS NOT NULL ORDER BY number"
    ).fetchall()
    faq_items = db.execute("SELECT question, answer FROM faq ORDER BY id").fetchall()
    return {
        "event_title": get_setting(db, "event_title", DEFAULT_EVENT_TITLE),
        "event_info": get_setting(db, "event_info", DEFAULT_EVENT_INFO),
        "floorplan_image": floorplan_image,
        "num_tables": db.execute(
            "SELECT COUNT(*) FROM tables WHERE event_id=?", (event_id,)
        ).fetchone()[0],
        "tariffs": [dict(t) for t in event_tariffs(db)],
        "sepa_hold_hours": active_event(db)["sepa_hold_hours"],
        "reminder_hours": active_event(db)["reminder_hours"],
        "payment_cutoff": active_event(db)["payment_cutoff"],
        "inventory": [
            dict(t) for t in db.execute("SELECT * FROM tables WHERE event_id=?", (event_id,))
        ],
        "currency": CURRENCY,
        "tables": [dict(row) for row in plan_tables],
        "faq": [dict(row) for row in faq_items],
        "stats": {
            "registrations": totals["total"],
            "paid": totals["paid"],
            "revenue": round(totals["revenue"] or 0, 2),
        },
    }


def archive_event(db, archive_name, new_name, keep):
    """Close the active event and open an empty one. Only the entries in `keep`
    survive; all tables become free again in either case."""
    event = active_event(db)
    now = utcnow().isoformat()

    # Copy the plan image out of the way first: the archive keeps its own copy,
    # so a later upload for the new event cannot overwrite the old plan.
    current_image = get_setting(db, "floorplan_image")
    archived_image = None
    if current_image:
        source = os.path.join(UPLOAD_FOLDER, current_image)
        candidate = f"floorplan-event{event['id']}.{current_image.rsplit('.', 1)[-1].lower()}"
        if os.path.exists(source) and ARCHIVED_IMAGE_PATTERN.fullmatch(candidate):
            shutil.copyfile(source, os.path.join(UPLOAD_FOLDER, candidate))
            archived_image = candidate

    with write_transaction(db):
        if active_event_id(db) != event["id"]:
            raise BadRequest(
                "Die Veranstaltung wurde inzwischen archiviert. Bitte die Seite neu laden."
            )
        # Nothing may stay reserved or trigger a reminder for a finished event.
        pending = db.execute(
            "SELECT * FROM registrations WHERE status='pending' AND event_id=?",
            (event["id"],),
        ).fetchall()
        for reg in pending:
            cancel_registration_locked(db, reg)
        db.execute(
            "UPDATE email_outbox SET cancelled_at=? WHERE sent_at IS NULL AND cancelled_at IS NULL "
            "AND registration_id IN (SELECT id FROM registrations WHERE event_id=?)",
            (now, event["id"]),
        )

        clear_waitlist(db, event["id"])
        snapshot = build_event_snapshot(db, event["id"], archived_image)
        db.execute(
            "UPDATE events SET name=?, archived_at=?, snapshot=? WHERE id=? AND archived_at IS NULL",
            (archive_name, now, json.dumps(snapshot, ensure_ascii=False), event["id"]),
        )

        if "floorplan" not in keep:
            db.execute("DELETE FROM settings WHERE key='floorplan_image'")
        if "page" not in keep:
            db.execute("DELETE FROM settings WHERE key IN ('event_title', 'event_info')")
        if "emails" not in keep:
            db.execute("DELETE FROM settings WHERE key LIKE 'email\\_%' ESCAPE '\\'")
        if "faq" not in keep:
            db.execute("DELETE FROM faq")
        if "vouchers" in keep:
            # Codes stay valid for the new event, their redemptions start over.
            db.execute("UPDATE vouchers SET used_count=0")
        else:
            db.execute("DELETE FROM vouchers")

        new_id = db.execute(
            "INSERT INTO events (name, created_at, sepa_hold_hours, reminder_hours) "
            "VALUES (?, ?, ?, ?)",
            (
                new_name,
                now,
                event["sepa_hold_hours"] if "deadlines" in keep else None,
                event["reminder_hours"] if "deadlines" in keep else DEFAULT_REMINDER_HOURS,
            ),
        ).lastrowid
        tariff_map, table_map = {}, {}
        if "tariffs" in keep:
            for tariff in db.execute(
                "SELECT * FROM tariffs WHERE event_id=?", (event["id"],)
            ).fetchall():
                tariff_map[tariff["id"]] = db.execute(
                    "INSERT INTO tariffs(event_id,name,amount_cents,visibility,active,all_tables) VALUES (?,?,?,?,?,?)",
                    (
                        new_id,
                        tariff["name"],
                        tariff["amount_cents"],
                        tariff["visibility"],
                        tariff["active"],
                        tariff["all_tables"],
                    ),
                ).lastrowid
        if "tables" in keep:
            for table in db.execute(
                "SELECT * FROM tables WHERE event_id=?", (event["id"],)
            ).fetchall():
                table_map[table["id"]] = db.execute(
                    "INSERT INTO tables(number,event_id,active,tariff_id,pos_x,pos_y) VALUES (?,?,?,?,?,?)",
                    (
                        table["number"],
                        new_id,
                        table["active"],
                        tariff_map.get(table["tariff_id"]),
                        table["pos_x"] if "positions" in keep else None,
                        table["pos_y"] if "positions" in keep else None,
                    ),
                ).lastrowid
        for old_id, new_tariff in tariff_map.items():
            for row in db.execute(
                "SELECT table_id FROM tariff_tables WHERE tariff_id=?", (old_id,)
            ).fetchall():
                if row[0] in table_map:
                    db.execute(
                        "INSERT INTO tariff_tables VALUES (?,?)", (new_tariff, table_map[row[0]])
                    )
        if "vouchers" in keep:
            for voucher in db.execute("SELECT id,tariff_id FROM vouchers").fetchall():
                new_tariff = tariff_map.get(voucher["tariff_id"])
                db.execute(
                    "UPDATE vouchers SET tariff_id=?,active=CASE WHEN ? IS NULL THEN 0 ELSE active END WHERE id=?",
                    (new_tariff, new_tariff, voucher["id"]),
                )

    if "floorplan" not in keep and current_image:
        old_path = os.path.join(UPLOAD_FOLDER, current_image)
        if os.path.exists(old_path):
            os.remove(old_path)
    return event
