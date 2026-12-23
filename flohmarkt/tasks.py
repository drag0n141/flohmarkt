import time

from .web import app
from .utils import utcnow
from .database import get_db, write_transaction
from .events import reminder_due, reminder_lead
from .bookings import release_stale_holds
from .emails import process_email_outbox, purge_old_emails, queue_email
from .waitlist import notify_waitlist, purge_unconfirmed_entries


def send_sepa_reminders(db):
    now = utcnow()
    with write_transaction(db):
        lead = reminder_lead(db)
        if lead is None:
            return
        candidates = db.execute(
            "SELECT * FROM registrations WHERE status='pending' AND payment_method='sepa' "
            "AND reminder_sent=0"
        ).fetchall()
        for reg in candidates:
            if reminder_due(db, reg, now=now, lead=lead):
                queue_email(db, "reminder", reg)


def _background_loop():
    while True:
        try:
            with app.app_context():
                db = get_db()
                release_stale_holds(db)
                send_sepa_reminders(db)
                notify_waitlist(db)
                process_email_outbox(db)
                purge_unconfirmed_entries(db)
                purge_old_emails(db)
        except Exception:
            app.logger.exception("Background maintenance failed")
        time.sleep(30)
