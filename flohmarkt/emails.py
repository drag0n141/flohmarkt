import re
import time
import uuid
from datetime import timedelta

from .config import CURRENCY, MAIL_RETENTION_DAYS, SMTP_HOST
from .web import app
from .utils import utcnow
from .mailer import deliver_email
from .database import get_setting, write_transaction
from .events import display_deadline, free_table_count, reminder_due, reminder_lead
from .links import booking_url
from .bank import bank_account

DEFAULT_CONFIRMATION_SUBJECT = "Bestätigung: Tisch {{tisch}} beim Flohmarkt"
DEFAULT_CONFIRMATION_BODY = """Hallo {{name}},

vielen Dank für deine Zahlung – dein Tisch ist jetzt verbindlich gebucht.

Tisch: {{tisch}}
Standgebühr: {{preis}}

Bis zum Flohmarkt!"""

DEFAULT_SEPA_SUBJECT = "Deine Reservierung: Tisch {{tisch}} beim Flohmarkt (Überweisung)"
DEFAULT_SEPA_BODY = """Hallo {{name}},

dein Tisch ist für dich reserviert, bis die Zahlung bei uns eingegangen ist.

Tisch: {{tisch}}
Zu zahlender Betrag: {{preis}}
Verwendungszweck: {{referenz}}

Bitte überweise den Betrag bis spätestens {{frist}} an:

Kontoinhaber: {{kontoinhaber}}
IBAN: {{iban}}
BIC: {{bic}}

Geht die Zahlung nicht rechtzeitig bei uns ein, wird die Reservierung automatisch storniert.

Bis zum Flohmarkt!"""

DEFAULT_REMINDER_SUBJECT = "Erinnerung: Zahlung für Tisch {{tisch}} noch offen"
DEFAULT_REMINDER_BODY = """Hallo {{name}},

deine Reservierung für Tisch {{tisch}} läuft bald ab – bitte überweise den Betrag zeitnah,
damit der Tisch nicht automatisch wieder freigegeben wird.

Zu zahlender Betrag: {{preis}}
Verwendungszweck: {{referenz}}
Zahlungsfrist: {{frist}}

Falls du bereits überwiesen hast, kannst du diese Nachricht ignorieren.

Bis zum Flohmarkt!"""

DEFAULT_CANCELLED_SUBJECT = "Stornierung: Tisch {{tisch}} beim Flohmarkt"
DEFAULT_CANCELLED_BODY = """Hallo {{name}},

deine Buchung für Tisch {{tisch}} wurde storniert.

{{grund}}

Falls du bereits bezahlt hast, klären wir die Erstattung separat mit dir.

Bei Fragen antworte einfach auf diese E-Mail."""

DEFAULT_EXPIRED_SUBJECT = "Reservierung abgelaufen: Tisch {{tisch}} beim Flohmarkt"
DEFAULT_EXPIRED_BODY = """Hallo {{name}},

für deine Reservierung von Tisch {{tisch}} ist bis {{frist}} keine Zahlung bei uns eingegangen. Der Tisch wurde deshalb wieder freigegeben.

Bitte überweise den Betrag jetzt nicht mehr. Falls du bereits überwiesen hast, antworte auf diese E-Mail, dann klären wir das.

Wenn noch Tische frei sind, kannst du gerne neu buchen."""

DEFAULT_WAITLIST_SUBJECT = "Es ist wieder ein Tisch beim Flohmarkt frei"
DEFAULT_WAITLIST_BODY = """Hallo,

du stehst auf der Warteliste für den Flohmarkt. Gerade ist wieder etwas frei geworden (freie Tische: {{anzahl}}).

Hier kannst du buchen: {{link}}

Diese Nachricht geht an alle auf der Warteliste. Wer zuerst bucht, bekommt den Tisch.

Von der Warteliste abmelden: {{abmelden}}"""

DEFAULT_WAITLIST_CONFIRM_SUBJECT = "Bitte bestätige deinen Eintrag auf der Warteliste"
DEFAULT_WAITLIST_CONFIRM_BODY = """Hallo,

diese E-Mail-Adresse wurde für die Warteliste des Flohmarkts angegeben.

Bitte bestätige den Eintrag hier: {{link}}

Falls du das nicht warst, kannst du diese Nachricht ignorieren. Ohne Bestätigung wird die Adresse nach 7 Tagen gelöscht."""

EMAIL_TEMPLATE_DEFAULTS = {
    "confirmation": (DEFAULT_CONFIRMATION_SUBJECT, DEFAULT_CONFIRMATION_BODY),
    "sepa": (DEFAULT_SEPA_SUBJECT, DEFAULT_SEPA_BODY),
    "reminder": (DEFAULT_REMINDER_SUBJECT, DEFAULT_REMINDER_BODY),
    "cancelled": (DEFAULT_CANCELLED_SUBJECT, DEFAULT_CANCELLED_BODY),
    "expired": (DEFAULT_EXPIRED_SUBJECT, DEFAULT_EXPIRED_BODY),
    "waitlist": (DEFAULT_WAITLIST_SUBJECT, DEFAULT_WAITLIST_BODY),
    "waitlist_confirm": (DEFAULT_WAITLIST_CONFIRM_SUBJECT, DEFAULT_WAITLIST_CONFIRM_BODY),
}


LINK_KINDS = ("confirmation", "sepa", "reminder")


def render_email_template(template, **placeholders):
    return re.sub(
        r"\{\{(\w+)\}\}",
        lambda match: str(placeholders.get(match.group(1), match.group(0))),
        template,
    )


def get_email_template(db, kind):
    """Returns (subject, body) – whatever the admin has customized via
    /admin/emails, falling back to the built-in defaults above if not."""
    default_subject, default_body = EMAIL_TEMPLATE_DEFAULTS[kind]
    subject = get_setting(db, f"email_{kind}_subject", default_subject)
    body = get_setting(db, f"email_{kind}_body", default_body)
    return subject, body


def render_registration_email(db, kind, reg):
    """Render current templates with the registration's current details."""
    table = db.execute("SELECT number FROM tables WHERE id=?", (reg["table_id"],)).fetchone()
    subject, body = get_email_template(db, kind.split("-")[0])
    link = booking_url(reg)
    if link and kind in LINK_KINDS and "{{link}}" not in body:
        body += "\n\nDeine Buchung ansehen: {{link}}"
    reason = reg["cancel_reason"]
    account = bank_account(db) or {}
    if not reason:
        body = re.sub(r"(?m)^\{\{grund\}\}[ \t]*\r?\n(?:\r?\n)?", "", body)
    values = dict(
        name=reg["name"],
        tisch=table["number"],
        preis=f"{reg['price']:.2f} {CURRENCY}",
        gutschein=reg["voucher_code"] or "",
        referenz=reg["payment_reference"] or "",
        frist=display_deadline(reg),
        link=link,
        kontoinhaber=account.get("holder") or "–",
        iban=account.get("iban") or "–",
        bic=account.get("bic") or "–",
        grund=f"Grund: {reason}" if reason else "",
    )
    return render_email_template(subject, **values), render_email_template(body, **values)


def queue_email(db, kind, reg):
    """Insert the rendered message in the same transaction as its business event."""
    subject, body = render_registration_email(db, kind, reg)
    db.execute(
        "INSERT INTO email_outbox (registration_id, kind, recipient, subject, body) "
        "VALUES (?, ?, ?, ?, ?) ON CONFLICT(registration_id,kind) DO NOTHING",
        (
            reg["id"],
            kind,
            reg["email"],
            subject,
            body,
        ),
    )


def queue_cancellation_notice(db, kind, reg):
    """A restored booking can be cancelled again, so repeated notices get their own kind."""
    previous = db.execute(
        "SELECT COUNT(*) FROM email_outbox WHERE registration_id=? AND (kind=? OR kind LIKE ?)",
        (reg["id"], kind, f"{kind}-%"),
    ).fetchone()[0]
    queue_email(db, f"{kind}-{previous + 1}" if previous else kind, reg)


def process_email_outbox(db, limit=20):
    """Lease work across processes; never hold a database lock during SMTP I/O."""
    if not SMTP_HOST:
        return
    for _ in range(limit):
        now = time.time()
        token = uuid.uuid4().hex
        with write_transaction(db):
            row = db.execute(
                "SELECT * FROM email_outbox WHERE sent_at IS NULL AND cancelled_at IS NULL "
                "AND next_attempt_at<=? AND locked_until<=? ORDER BY id LIMIT 1",
                (now, now),
            ).fetchone()
            if row is None:
                return
            if row["kind"] == "reminder":
                reg = db.execute(
                    "SELECT * FROM registrations WHERE id=?", (row["registration_id"],)
                ).fetchone()
                if not reminder_due(db, reg):
                    db.execute("DELETE FROM email_outbox WHERE id=?", (row["id"],))
                    continue
            if row["kind"].startswith("waitlist-") and not free_table_count(db):
                db.execute("DELETE FROM email_outbox WHERE id=?", (row["id"],))
                db.execute(
                    "UPDATE waitlist SET armed=1, notified_at=NULL WHERE id=?",
                    (int(row["kind"].split("-")[1]),),
                )
                continue
            db.execute(
                "UPDATE email_outbox SET lease_token=?, locked_until=?, attempts=attempts+1 WHERE id=?",
                (token, now + 300, row["id"]),
            )
        try:
            deliver_email(row)
        except Exception as error:
            with write_transaction(db):
                db.execute(
                    "UPDATE email_outbox SET last_error=?, next_attempt_at=?, locked_until=0, lease_token=NULL "
                    "WHERE id=? AND lease_token=?",
                    (
                        type(error).__name__,
                        time.time() + min(3600, 30 * 2 ** min(row["attempts"], 7)),
                        row["id"],
                        token,
                    ),
                )
            app.logger.warning(
                "Email delivery failed for outbox id=%s (%s)", row["id"], type(error).__name__
            )
        else:
            with write_transaction(db):
                db.execute(
                    "UPDATE email_outbox SET sent_at=?, locked_until=0, lease_token=NULL, last_error=NULL "
                    "WHERE id=? AND lease_token=?",
                    (utcnow().isoformat(), row["id"], token),
                )
                if row["kind"] == "reminder":
                    db.execute(
                        "UPDATE registrations SET reminder_sent=1 WHERE id=?",
                        (row["registration_id"],),
                    )


def purge_old_emails(db):
    """Remove personal data from old messages; booking rows stay to prevent duplicates."""
    limit = (utcnow() - timedelta(days=MAIL_RETENTION_DAYS)).isoformat()
    with write_transaction(db):
        db.execute(
            "DELETE FROM email_outbox WHERE registration_id=0 "
            "AND COALESCE(sent_at, cancelled_at)<=?",
            (limit,),
        )
        db.execute(
            "UPDATE email_outbox SET recipient='', subject='', body='' "
            "WHERE recipient!='' AND COALESCE(sent_at, cancelled_at)<=?",
            (limit,),
        )


def refresh_pending_emails(db, reg):
    """Re-render unsent jobs only after an explicit admin booking edit."""
    rows = db.execute(
        "SELECT * FROM email_outbox WHERE registration_id=? "
        "AND sent_at IS NULL AND cancelled_at IS NULL",
        (reg["id"],),
    ).fetchall()
    lead = reminder_lead(db)
    for row in rows:
        # A postponed reminder must become eligible again at the new deadline.
        if row["kind"] == "reminder" and not reminder_due(db, reg, lead=lead):
            db.execute("DELETE FROM email_outbox WHERE id=?", (row["id"],))
            continue
        subject, body = render_registration_email(db, row["kind"], reg)
        db.execute(
            "UPDATE email_outbox SET recipient=?, subject=?, body=?, next_attempt_at=0, "
            "last_error=NULL WHERE id=?",
            (reg["email"], subject, body, row["id"]),
        )
