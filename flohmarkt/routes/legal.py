import re

from flask import abort, flash, redirect, render_template, request, url_for

from ..config import DEFAULT_EVENT_TITLE
from ..web import app, flash_error, login_required
from ..database import get_db, get_setting, set_setting
from ..payment_methods import enabled_payment_methods
from ..waitlist import waitlist_enabled

LEGAL_PAGES = {"privacy": "Datenschutz", "imprint": "Impressum"}
MAX_LEGAL_TEXT = 50000


def privacy_template(paypal, sepa, waitlist):
    return render_template(
        "privacy_template.txt", paypal=paypal, sepa=sepa, waitlist=waitlist
    ).strip()


def open_placeholders(text):
    """Template gaps that are still in the text; other square brackets are allowed."""
    known = dict.fromkeys(re.findall(r"\[[^\]\n]+\]", privacy_template(True, True, True)))
    return [placeholder for placeholder in known if placeholder in text]


@app.context_processor
def legal_links():
    if request.endpoint and request.endpoint.startswith("admin_"):
        return {}
    db = get_db()
    return {
        "legal_pages": [
            (f"legal_{page}", title)
            for page, title in LEGAL_PAGES.items()
            if get_setting(db, f"legal_{page}")
        ]
    }


def render_legal(page):
    db = get_db()
    text = get_setting(db, f"legal_{page}")
    if not text:
        abort(404)
    return render_template(
        "legal.html",
        title=LEGAL_PAGES[page],
        text=text,
        event_title=get_setting(db, "event_title", DEFAULT_EVENT_TITLE),
    )


@app.route("/datenschutz")
def legal_privacy():
    return render_legal("privacy")


@app.route("/impressum")
def legal_imprint():
    return render_legal("imprint")


@app.route("/admin/legal", methods=["GET", "POST"])
@login_required
def admin_legal():
    db = get_db()
    draft = {}
    if request.method == "POST":
        page = request.form.get("page")
        text = request.form.get("text", "").strip()
        if page not in LEGAL_PAGES:
            flash_error("Unbekannte Seite.")
            return redirect(url_for("admin_legal"))
        gaps = open_placeholders(text)
        if len(text) > MAX_LEGAL_TEXT:
            flash_error("Der Text darf höchstens 50.000 Zeichen lang sein.")
        elif gaps:
            flash_error(
                "Noch nicht gespeichert. Bitte ausfüllen oder entfernen: " + ", ".join(gaps)
            )
        else:
            set_setting(db, f"legal_{page}", text)
            flash(f"{LEGAL_PAGES[page]} wurde gespeichert.")
            return redirect(url_for("admin_legal"))
        draft = {page: text}
    pages = [
        (page, title, draft.get(page, get_setting(db, f"legal_{page}", "")))
        for page, title in LEGAL_PAGES.items()
    ]
    methods = enabled_payment_methods(db)
    template = privacy_template("paypal" in methods, "sepa" in methods, waitlist_enabled())
    return render_template(
        "admin_legal.html", pages=pages, privacy_template=template
    ), 400 if draft else 200
