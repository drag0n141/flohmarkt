import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from werkzeug.exceptions import BadRequest

from .config import DEFAULT_REMINDER_HOURS, HOLD_MINUTES
from .utils import utcnow


def active_event(db):
    """The event new bookings belong to. Archived events are read-only history."""
    return db.execute(
        "SELECT * FROM events WHERE archived_at IS NULL ORDER BY id DESC LIMIT 1"
    ).fetchone()


def active_event_id(db):
    row = active_event(db)
    return row["id"] if row else None


def event_tariffs(db):
    return db.execute(
        "SELECT * FROM tariffs WHERE event_id=? ORDER BY id", (active_event_id(db),)
    ).fetchall()


def tariff_for(db, table, voucher=None):
    tariff_id = voucher["tariff_id"] if voucher is not None else table["tariff_id"]
    tariff = db.execute(
        "SELECT * FROM tariffs WHERE id=? AND event_id=? AND active=1",
        (tariff_id, active_event_id(db)),
    ).fetchone()
    if tariff is None or (voucher is None and tariff["visibility"] != "public"):
        raise BadRequest("Für diesen Tisch ist kein buchbarer Tarif eingerichtet.")
    if (
        not tariff["all_tables"]
        and not db.execute(
            "SELECT 1 FROM tariff_tables WHERE tariff_id=? AND table_id=?",
            (tariff["id"], table["id"]),
        ).fetchone()
    ):
        raise BadRequest("Dieser Tarif gilt nicht für den ausgewählten Tisch.")
    return tariff


def reminder_lead(db):
    """Lead time of the payment reminder before the deadline; None = disabled."""
    event = active_event(db)
    hours = event["reminder_hours"] if event and "reminder_hours" in event.keys() else None
    if hours is None:
        hours = DEFAULT_REMINDER_HOURS
    return timedelta(hours=hours) if hours > 0 else None


def reminder_due(db, reg, *, now=None, lead=None):
    """Check current event, booking and deadline before queuing or sending."""
    now = now or utcnow()
    lead = reminder_lead(db) if lead is None else lead
    if (lead is None or reg is None or reg["status"] != "pending"
            or reg["payment_method"] != "sepa" or reg["reminder_sent"]
            or reg["event_id"] != active_event_id(db)):
        return False
    deadline = deadline_for(reg)
    return (timedelta(0) < deadline - now <= lead
            and deadline - datetime.fromisoformat(reg["created_at"]) > lead)


def refresh_queued_reminders(db, event_id):
    """Drop obsolete waiting reminders, preserving messages already in flight."""
    rows = db.execute(
        "SELECT o.id AS outbox_id, r.* FROM email_outbox o "
        "JOIN registrations r ON r.id=o.registration_id "
        "WHERE r.event_id=? AND o.kind='reminder' AND o.sent_at IS NULL "
        "AND o.cancelled_at IS NULL AND o.locked_until<=?",
        (event_id, time.time()),
    ).fetchall()
    for reg in rows:
        if not reminder_due(db, reg):
            db.execute("DELETE FROM email_outbox WHERE id=?", (reg["outbox_id"],))


def configuration_ready(db):
    event = active_event(db)
    if not event or not event["sepa_hold_hours"]:
        return False
    if event["payment_cutoff"] and datetime.fromisoformat(event["payment_cutoff"]) <= utcnow():
        return False
    tables = db.execute(
        "SELECT * FROM tables WHERE event_id=? AND active=1", (event["id"],)
    ).fetchall()
    if not tables:
        return False
    try:
        for table in tables:
            tariff_for(db, table)
    except BadRequest:
        return False
    return True


def free_table_count(db):
    return db.execute(
        "SELECT COUNT(*) FROM tables WHERE event_id=? AND active=1 AND status='free'",
        (active_event_id(db),),
    ).fetchone()[0]


def booking_expiry(db, method, created_at):
    event = active_event(db)
    expiry = datetime.fromisoformat(created_at) + (
        timedelta(hours=event["sepa_hold_hours"])
        if method == "sepa"
        else timedelta(minutes=HOLD_MINUTES)
    )
    if event["payment_cutoff"]:
        expiry = min(expiry, datetime.fromisoformat(event["payment_cutoff"]))
    if expiry <= utcnow():
        raise BadRequest("Die Buchungsfrist ist abgelaufen.")
    return expiry.isoformat()


def deadline_for(reg):
    if "expires_at" in reg.keys() and reg["expires_at"]:
        return datetime.fromisoformat(reg["expires_at"])
    duration = (
        timedelta(hours=48) if reg["payment_method"] == "sepa" else timedelta(minutes=HOLD_MINUTES)
    )
    return datetime.fromisoformat(reg["created_at"]) + duration


def display_deadline(reg):
    return (
        deadline_for(reg)
        .replace(tzinfo=timezone.utc)
        .astimezone(ZoneInfo("Europe/Berlin"))
        .strftime("%d.%m.%Y um %H:%M Uhr")
    )
