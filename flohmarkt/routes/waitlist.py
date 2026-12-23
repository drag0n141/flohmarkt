import re

from flask import abort, flash, jsonify, make_response, redirect, render_template, url_for
from werkzeug.exceptions import BadRequest

from ..config import DEFAULT_EVENT_TITLE
from ..web import app, flash_error, limiter, login_required
from ..utils import json_object, text_field, utcnow
from ..database import get_db, get_setting, write_transaction
from ..events import active_event_id, configuration_ready, free_table_count
from ..bookings import release_stale_holds
from ..links import waitlist_entry_from_token
from ..waitlist import remove_waitlist_entry, waitlist_enabled


@app.route("/api/waitlist", methods=["POST"])
@limiter.limit("5 per minute")
def api_waitlist():
    email = text_field(json_object(), "email", 254, required=True)
    if not re.fullmatch(r"[^\s@,;<>]+@[^\s@,;<>]+\.[^\s@,;<>]+", email):
        raise BadRequest("Bitte gib eine gültige E-Mail-Adresse an.")
    db = get_db()
    release_stale_holds(db)
    with write_transaction(db):
        if not waitlist_enabled() or not configuration_ready(db):
            return jsonify(error="Die Warteliste ist derzeit nicht verfügbar."), 409
        if free_table_count(db):
            return jsonify(error="Es ist gerade ein Tisch frei. Bitte aktualisiere die Seite."), 409
        db.execute(
            "INSERT INTO waitlist (event_id, email, created_at) VALUES (?, ?, ?) "
            "ON CONFLICT(event_id, email) DO NOTHING",
            (active_event_id(db), email, utcnow().isoformat()),
        )
    return jsonify(ok=True)


def render_unsubscribe(token, done):
    response = make_response(
        render_template(
            "waitlist_unsubscribe.html",
            token=token,
            done=done,
            event_title=get_setting(get_db(), "event_title", DEFAULT_EVENT_TITLE),
        )
    )
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


@app.route("/warteliste/<token>")
@limiter.limit("60 per minute")
def waitlist_unsubscribe(token):
    if waitlist_entry_from_token(get_db(), token) is None:
        abort(404)
    return render_unsubscribe(token, False)


@app.route("/warteliste/<token>/abmelden", methods=["POST"])
@limiter.limit("10 per minute")
def waitlist_unsubscribe_confirm(token):
    db = get_db()
    with write_transaction(db):
        entry = waitlist_entry_from_token(db, token)
        if entry is not None:
            remove_waitlist_entry(db, entry["id"])
    if entry is None:
        abort(404)
    return render_unsubscribe(token, True)


@app.route("/admin/waitlist")
@login_required
def admin_waitlist():
    db = get_db()
    entries = db.execute(
        "SELECT * FROM waitlist WHERE event_id=? ORDER BY id", (active_event_id(db),)
    ).fetchall()
    return render_template("admin_waitlist.html", entries=entries, enabled=waitlist_enabled())


@app.route("/admin/waitlist/<int:entry_id>/delete", methods=["POST"])
@login_required
def admin_waitlist_delete(entry_id):
    db = get_db()
    with write_transaction(db):
        removed = remove_waitlist_entry(db, entry_id)
    if removed:
        flash("Eintrag wurde von der Warteliste entfernt.")
    else:
        flash_error("Der Eintrag existiert nicht mehr.")
    return redirect(url_for("admin_waitlist"))
