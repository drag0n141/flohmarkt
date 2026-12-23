from datetime import datetime, timedelta

from .config import PUBLIC_URL, SMTP_HOST
from .utils import utcnow
from .database import write_transaction
from .events import active_event_id, configuration_ready, free_table_count
from .emails import get_email_template, render_email_template
from .links import waitlist_url

WAITLIST_COOLDOWN_HOURS = 6


def waitlist_enabled():
    """Notifications need SMTP, and the opt-out link needs a public URL."""
    return bool(PUBLIC_URL and SMTP_HOST)


def remove_waitlist_entry(db, entry_id):
    """Delete an entry with its messages inside the caller's write transaction."""
    db.execute(
        "DELETE FROM email_outbox WHERE registration_id=0 AND kind LIKE ?",
        (f"waitlist-{entry_id}-%",),
    )
    return db.execute("DELETE FROM waitlist WHERE id=?", (entry_id,)).rowcount


def clear_waitlist(db, event_id):
    for entry in db.execute("SELECT id FROM waitlist WHERE event_id=?", (event_id,)).fetchall():
        remove_waitlist_entry(db, entry["id"])


def queue_waitlist_email(db, entry, free_tables):
    subject, body = get_email_template(db, "waitlist")
    if "{{abmelden}}" not in body:
        body += "\n\nVon der Warteliste abmelden: {{abmelden}}"
    values = dict(anzahl=free_tables, link=PUBLIC_URL, abmelden=waitlist_url(entry))
    db.execute(
        "INSERT INTO email_outbox (registration_id, kind, recipient, subject, body) "
        "VALUES (0, ?, ?, ?, ?)",
        (
            f"waitlist-{entry['id']}-{entry['notifications'] + 1}",
            entry["email"],
            render_email_template(subject, **values),
            render_email_template(body, **values),
        ),
    )


def notify_waitlist(db):
    """Tell everyone once when tables become free again after being sold out."""
    if not waitlist_enabled():
        return
    with write_transaction(db):
        if not configuration_ready(db):
            return
        event_id = active_event_id(db)
        free_tables = free_table_count(db)
        if not free_tables:
            db.execute("UPDATE waitlist SET armed=1 WHERE event_id=? AND armed=0", (event_id,))
            return
        now = utcnow()
        for entry in db.execute(
            "SELECT * FROM waitlist WHERE event_id=? AND armed=1 ORDER BY id", (event_id,)
        ).fetchall():
            if entry["notified_at"] and now - datetime.fromisoformat(
                entry["notified_at"]
            ) < timedelta(hours=WAITLIST_COOLDOWN_HOURS):
                continue
            queue_waitlist_email(db, entry, free_tables)
            db.execute(
                "UPDATE waitlist SET armed=0, notified_at=?, notifications=notifications+1 WHERE id=?",
                (now.isoformat(), entry["id"]),
            )
