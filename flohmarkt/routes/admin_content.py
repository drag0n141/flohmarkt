from flask import flash, redirect, render_template, request, url_for

from ..config import DEFAULT_EVENT_INFO, DEFAULT_EVENT_TITLE, PUBLIC_URL
from ..web import app, flash_error, login_required
from ..utils import utcnow
from ..database import get_db, get_setting, set_setting
from ..events import active_event
from ..emails import EMAIL_TEMPLATE_DEFAULTS, get_email_template


@app.route("/admin/emails", methods=["GET", "POST"])
@login_required
def admin_emails():
    db = get_db()

    if request.method == "POST":
        kind = request.form.get("kind")
        if kind in EMAIL_TEMPLATE_DEFAULTS:
            subject = (request.form.get("subject") or "").strip()
            body = (request.form.get("body") or "").strip()
            if subject and body and "\r" not in subject and "\n" not in subject:
                set_setting(db, f"email_{kind}_subject", subject)
                set_setting(db, f"email_{kind}_body", body)
                flash("E-Mail-Text wurde gespeichert.")
            else:
                flash_error(
                    "Betreff und Text dürfen nicht leer sein; der Betreff darf keine Zeilenumbrüche enthalten."
                )
        return redirect(url_for("admin_emails"))

    confirmation_subject, confirmation_body = get_email_template(db, "confirmation")
    sepa_subject, sepa_body = get_email_template(db, "sepa")
    reminder_subject, reminder_body = get_email_template(db, "reminder")
    return render_template(
        "admin_emails.html",
        confirmation_subject=confirmation_subject,
        confirmation_body=confirmation_body,
        sepa_subject=sepa_subject,
        sepa_body=sepa_body,
        reminder_subject=reminder_subject,
        reminder_body=reminder_body,
        public_url=PUBLIC_URL,
        templates={kind: get_email_template(db, kind) for kind in EMAIL_TEMPLATE_DEFAULTS},
        sepa_hold_hours=active_event(db)["sepa_hold_hours"],
        reminder_hours=active_event(db)["reminder_hours"],
    )


@app.route("/admin/page", methods=["GET", "POST"])
@login_required
def admin_page():
    db = get_db()

    if request.method == "POST":
        title = (request.form.get("title") or "").strip()
        info = (request.form.get("info") or "").strip()
        if not title:
            flash_error("Der Titel darf nicht leer sein.")
        else:
            set_setting(db, "event_title", title)
            set_setting(db, "event_info", info)
            flash("Seiteninhalt wurde gespeichert.")
        return redirect(url_for("admin_page"))

    event_title = get_setting(db, "event_title", DEFAULT_EVENT_TITLE)
    event_info = get_setting(db, "event_info", DEFAULT_EVENT_INFO)
    return render_template(
        "admin_page.html",
        event_title=event_title,
        event_info=event_info,
    )


@app.route("/admin/faq", methods=["GET", "POST"])
@login_required
def admin_faq():
    db = get_db()

    if request.method == "POST":
        action = request.form.get("action")

        if action == "add":
            question = (request.form.get("question") or "").strip()
            answer = (request.form.get("answer") or "").strip()
            if not question or not answer:
                flash_error("Frage und Antwort dürfen nicht leer sein.")
            else:
                db.execute(
                    "INSERT INTO faq (question, answer, created_at) VALUES (?, ?, ?)",
                    (question, answer, utcnow().isoformat()),
                )
                db.commit()
                flash("Frage wurde hinzugefügt.")

        elif action == "update":
            faq_id = request.form.get("faq_id")
            question = (request.form.get("question") or "").strip()
            answer = (request.form.get("answer") or "").strip()
            if not question or not answer:
                flash_error("Frage und Antwort dürfen nicht leer sein.")
            else:
                db.execute(
                    "UPDATE faq SET question=?, answer=? WHERE id=?",
                    (question, answer, faq_id),
                )
                db.commit()
                flash("Frage wurde aktualisiert.")

        elif action == "delete":
            faq_id = request.form.get("faq_id")
            db.execute("DELETE FROM faq WHERE id=?", (faq_id,))
            db.commit()
            flash("Frage wurde gelöscht.")

        return redirect(url_for("admin_faq"))

    faq_items = db.execute("SELECT id, question, answer FROM faq ORDER BY id").fetchall()
    return render_template("admin_faq.html", faq_items=faq_items)
