import smtplib
import ssl
from email.message import EmailMessage

from .config import SMTP_FROM, SMTP_HOST, SMTP_PASSWORD, SMTP_PORT, SMTP_USER, SMTP_USE_TLS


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
