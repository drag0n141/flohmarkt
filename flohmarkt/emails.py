import smtplib
import ssl
import time
import uuid
from email.message import EmailMessage

from .config import (
    CURRENCY,
    SMTP_FROM,
    SMTP_HOST,
    SMTP_PASSWORD,
    SMTP_PORT,
    SMTP_USER,
    SMTP_USE_TLS,
)
from .web import app
from .utils import utcnow
from .database import get_setting, write_transaction
from .events import display_deadline, reminder_due, reminder_lead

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

IBAN: <bitte im Admin-Bereich unter E-Mail-Texte eintragen>
BIC: <bitte eintragen>
Kontoinhaber: <bitte eintragen>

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

EMAIL_TEMPLATE_DEFAULTS = {
    "confirmation": (DEFAULT_CONFIRMATION_SUBJECT, DEFAULT_CONFIRMATION_BODY),
    "sepa": (DEFAULT_SEPA_SUBJECT, DEFAULT_SEPA_BODY),
    "reminder": (DEFAULT_REMINDER_SUBJECT, DEFAULT_REMINDER_BODY),
}


def render_email_template(template, **placeholders):
    result = template
    for key, value in placeholders.items():
        result = result.replace("{{" + key + "}}", str(value))
    return result


def get_email_template(db, kind):
    """kind: 'confirmation' or 'sepa'. Returns (subject, body) – whatever the
    admin has customized via /admin/emails, falling back to the built-in
    defaults above if not."""
    default_subject, default_body = EMAIL_TEMPLATE_DEFAULTS[kind]
    subject = get_setting(db, f"email_{kind}_subject", default_subject)
    body = get_setting(db, f"email_{kind}_body", default_body)
    return subject, body


def render_registration_email(db, kind, reg):
    """Render current templates with the registration's current details."""
    table = db.execute("SELECT number FROM tables WHERE id=?", (reg["table_id"],)).fetchone()
    subject, body = get_email_template(db, kind)
    values = dict(
        name=reg["name"],
        tisch=table["number"],
        preis=f"{reg['price']:.2f} {CURRENCY}",
        gutschein=reg["voucher_code"] or "",
        referenz=reg["payment_reference"] or "",
        frist=display_deadline(reg),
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


def deliver_email(row):
    msg = EmailMessage()
    msg["Subject"] = row["subject"]
    msg["From"] = SMTP_FROM
    msg["To"] = row["recipient"]
    # Reuse a stable Message-ID on retries, including after a worker crash.
    domain = SMTP_FROM.rsplit("@", 1)[-1] or "localhost"
    msg["Message-ID"] = f"<flohmarkt-{row['registration_id']}-{row['kind']}@{domain}>"
    msg.set_content(row["body"])
    with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=10) as smtp:
        if SMTP_USE_TLS:
            smtp.starttls(context=ssl.create_default_context())
        if SMTP_USER:
            smtp.login(SMTP_USER, SMTP_PASSWORD)
        smtp.send_message(msg)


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
