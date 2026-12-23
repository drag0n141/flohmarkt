import os
import secrets
import sqlite3
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from flask import flash, jsonify, redirect, render_template, request, url_for
from werkzeug.exceptions import BadRequest
from werkzeug.utils import secure_filename

from ..config import CURRENCY, UPLOAD_FOLDER
from ..web import app, flash_error, login_required
from ..utils import (
    allowed_file,
    bounded_int,
    is_valid_image,
    json_object,
    money_cents,
    positive_id,
    text_field,
    utcnow,
)
from ..database import get_db, get_setting, set_setting, write_transaction
from ..bank import bank_account
from ..payment_methods import (
    PAYMENT_METHOD_LABELS,
    enabled_payment_methods,
    paypal_configured,
    save_payment_methods,
)
from ..events import (
    active_event,
    active_event_id,
    configuration_ready,
    event_tariffs,
    refresh_queued_reminders,
)


@app.route("/admin/pricing", methods=["GET", "POST"])
@login_required
def admin_pricing():
    db = get_db()
    if request.method == "POST":
        try:
            with write_transaction(db):
                event = active_event(db)
                if request.form.get("event_id") != str(event["id"]):
                    raise BadRequest(
                        "Die Veranstaltung wurde gewechselt. Bitte die Seite neu laden."
                    )
                action = request.form.get("action")
                if action == "deadline":
                    duration = bounded_int(request.form.get("duration"), 1, 8760)
                    unit = request.form.get("unit")
                    if unit not in ("hours", "days"):
                        raise BadRequest("Ungültige Zeiteinheit.")
                    hours = duration * (24 if unit == "days" else 1)
                    if hours > 8760:
                        raise BadRequest("Die Frist darf höchstens 365 Tage betragen.")
                    cutoff = request.form.get("cutoff", "").strip()
                    if cutoff:
                        try:
                            local = datetime.fromisoformat(cutoff)
                            if local.tzinfo is not None:
                                raise ValueError
                            cutoff = (
                                local.replace(tzinfo=ZoneInfo("Europe/Berlin"))
                                .astimezone(timezone.utc)
                                .replace(tzinfo=None)
                            )
                            if cutoff <= utcnow():
                                raise ValueError
                        except ValueError:
                            raise BadRequest(
                                "Bitte einen zukünftigen Termin in deutscher Ortszeit angeben."
                            )
                        cutoff = cutoff.isoformat()
                    db.execute(
                        "UPDATE events SET sepa_hold_hours=?,payment_cutoff=? WHERE id=?",
                        (hours, cutoff or None, event["id"]),
                    )
                elif action == "payment_methods":
                    save_payment_methods(db, request.form.getlist("methods"))
                elif action == "reminder":
                    duration = bounded_int(request.form.get("reminder_duration"), 0, 8760)
                    unit = request.form.get("reminder_unit")
                    if unit not in ("hours", "days"):
                        raise BadRequest("Ungültige Zeiteinheit.")
                    hours = duration * (24 if unit == "days" else 1)
                    if hours > 8760:
                        raise BadRequest("Die Erinnerung darf höchstens 365 Tage vorher erfolgen.")
                    db.execute(
                        "UPDATE events SET reminder_hours=? WHERE id=?", (hours, event["id"])
                    )
                    refresh_queued_reminders(db, event["id"])
                elif action == "tariff":
                    name = text_field(request.form, "name", 80, required=True)
                    cents = money_cents(request.form.get("price"))
                    visibility = request.form.get("visibility")
                    if visibility not in ("public", "code"):
                        raise BadRequest("Ungültige Verfügbarkeit.")
                    active = int(request.form.get("active") == "yes")
                    if request.form.get("scope") not in ("all", "selected"):
                        raise BadRequest("Ungültige Tarifgültigkeit.")
                    all_tables = int(request.form.get("scope") == "all")
                    numbers = {
                        bounded_int(n, 1, 2147483647) for n in request.form.getlist("table_ids")
                    }
                    valid_ids = {
                        row[0]
                        for row in db.execute(
                            "SELECT id FROM tables WHERE event_id=?", (event["id"],)
                        )
                    }
                    if not numbers <= valid_ids or (not all_tables and not numbers):
                        raise BadRequest(
                            "Bitte mindestens einen gültigen Tisch auswählen oder 'Alle Tische' verwenden."
                        )
                    tariff_id = request.form.get("tariff_id")
                    if tariff_id:
                        if not db.execute(
                            "SELECT 1 FROM tariffs WHERE id=? AND event_id=?",
                            (tariff_id, event["id"]),
                        ).fetchone():
                            raise BadRequest("Tarif nicht gefunden.")
                        db.execute(
                            "UPDATE tariffs SET name=?,amount_cents=?,visibility=?,active=?,all_tables=? WHERE id=?",
                            (name, cents, visibility, active, all_tables, tariff_id),
                        )
                    else:
                        tariff_id = db.execute(
                            "INSERT INTO tariffs(event_id,name,amount_cents,visibility,active,all_tables) VALUES (?,?,?,?,?,?)",
                            (event["id"], name, cents, visibility, active, all_tables),
                        ).lastrowid
                    db.execute("DELETE FROM tariff_tables WHERE tariff_id=?", (tariff_id,))
                    if not all_tables:
                        db.executemany(
                            "INSERT INTO tariff_tables(tariff_id,table_id) VALUES (?,?)",
                            [(tariff_id, n) for n in numbers],
                        )
                    if visibility == "public" and request.form.get("assign") == "yes":
                        targets = valid_ids if all_tables else numbers
                        db.executemany(
                            "UPDATE tables SET tariff_id=? WHERE id=?",
                            [(tariff_id, n) for n in targets],
                        )
                else:
                    raise BadRequest("Unbekannte Aktion.")
            flash(
                "Einstellungen gespeichert. Bestehende Buchungspreise und Fristen bleiben erhalten."
            )
            return redirect(url_for("admin_pricing"))
        except (BadRequest, sqlite3.IntegrityError) as exc:
            flash_error(
                exc.description
                if isinstance(exc, BadRequest)
                else "Dieser Tarifname existiert bereits."
            )
            # Show submitted data on errors, including new tariff forms.
            return render_pricing(db), 400
    return render_pricing(db)


def render_pricing(db):
    event = active_event(db)
    cutoff = (
        (
            datetime.fromisoformat(event["payment_cutoff"])
            .replace(tzinfo=timezone.utc)
            .astimezone(ZoneInfo("Europe/Berlin"))
            .strftime("%Y-%m-%dT%H:%M")
        )
        if event["payment_cutoff"]
        else ""
    )
    assignments = {}
    for row in db.execute("SELECT tariff_id,table_id FROM tariff_tables"):
        assignments.setdefault(row[0], []).append(row[1])
    return render_template(
        "admin_pricing.html",
        event=event,
        tariffs=event_tariffs(db),
        tables=db.execute(
            "SELECT * FROM tables WHERE event_id=? ORDER BY number", (event["id"],)
        ).fetchall(),
        assignments=assignments,
        ready=configuration_ready(db),
        cutoff=cutoff,
        method_labels=PAYMENT_METHOD_LABELS,
        enabled_methods=enabled_payment_methods(db),
        paypal_ready=paypal_configured(),
        has_bank_account=bank_account(db) is not None,
        currency=CURRENCY,
    )


@app.route("/admin/tables", methods=["POST"])
@login_required
def admin_tables():
    db = get_db()
    try:
        with write_transaction(db):
            event_id = active_event_id(db)
            if request.form.get("event_id") != str(event_id):
                raise BadRequest("Die Veranstaltung wurde gewechselt. Bitte die Seite neu laden.")
            action = request.form.get("action")
            if action == "add":
                start = bounded_int(request.form.get("start"), 1, 2147483647)
                end = bounded_int(
                    request.form.get("end") or str(start), start, min(start + 999, 2147483647)
                )
                tariff_id = request.form.get("tariff_id") or None
                if (
                    tariff_id
                    and not db.execute(
                        "SELECT 1 FROM tariffs WHERE id=? AND event_id=? AND visibility='public' AND all_tables=1",
                        (tariff_id, event_id),
                    ).fetchone()
                ):
                    raise BadRequest("Bitte einen öffentlichen Tarif für alle Tische auswählen.")
                for number in range(start, end + 1):
                    db.execute(
                        "INSERT INTO tables(number,event_id,tariff_id) VALUES (?,?,?)",
                        (number, event_id, tariff_id),
                    )
            elif action in ("edit", "delete"):
                table = db.execute(
                    "SELECT * FROM tables WHERE id=? AND event_id=?",
                    (request.form.get("table_id"), event_id),
                ).fetchone()
                if table is None:
                    raise BadRequest("Tisch nicht gefunden.")
                referenced = db.execute(
                    "SELECT 1 FROM registrations WHERE table_id=? LIMIT 1", (table["id"],)
                ).fetchone()
                if action == "delete":
                    if referenced or table["status"] != "free":
                        raise BadRequest(
                            "Tische mit Buchungshistorie können nur deaktiviert werden, sobald sie frei sind."
                        )
                    db.execute("DELETE FROM tariff_tables WHERE table_id=?", (table["id"],))
                    db.execute("DELETE FROM tables WHERE id=?", (table["id"],))
                else:
                    number = bounded_int(request.form.get("number"), 1, 2147483647)
                    active = int(request.form.get("active") == "yes")
                    if (number != table["number"] and referenced) or (
                        not active and table["status"] != "free"
                    ):
                        raise BadRequest(
                            "Tische mit Buchungshistorie dürfen nicht umnummeriert, belegte Tische nicht deaktiviert werden."
                        )
                    tariff_id = request.form.get("tariff_id") or None
                    if tariff_id:
                        tariff = db.execute(
                            "SELECT * FROM tariffs WHERE id=? AND event_id=? AND visibility='public'",
                            (tariff_id, event_id),
                        ).fetchone()
                        if not tariff or (
                            not tariff["all_tables"]
                            and not db.execute(
                                "SELECT 1 FROM tariff_tables WHERE tariff_id=? AND table_id=?",
                                (tariff_id, table["id"]),
                            ).fetchone()
                        ):
                            raise BadRequest("Dieser öffentliche Tarif gilt nicht für den Tisch.")
                    db.execute(
                        "UPDATE tables SET number=?,active=?,tariff_id=? WHERE id=?",
                        (number, active, tariff_id, table["id"]),
                    )
            else:
                raise BadRequest("Unbekannte Aktion.")
        flash("Tischverwaltung gespeichert.")
    except (BadRequest, sqlite3.IntegrityError) as exc:
        flash_error(
            exc.description
            if isinstance(exc, BadRequest)
            else "Mindestens eine Tischnummer existiert bereits. Es wurde nichts geändert."
        )
    return redirect(url_for("admin_floorplan", q=request.form.get("q", "")[:80],
                            filter=request.form.get("filter", "all"),
                            page=request.form.get("page", 1, type=int),
                            per_page=request.form.get("per_page", 12, type=int), _anchor="inventory"))


@app.route("/admin/vouchers", methods=["GET", "POST"])
@login_required
def admin_vouchers():
    db = get_db()

    if request.method == "POST":
        action = request.form.get("action")
        tariff_id = request.form.get("tariff_id")
        if action in ("create", "bulk_generate"):
            tariff = db.execute(
                "SELECT * FROM tariffs WHERE id=? AND event_id=? AND active=1 AND visibility='code'",
                (tariff_id, active_event_id(db)),
            ).fetchone()
            if tariff is None:
                flash_error("Bitte einen aktiven Gutscheintarif auswählen.")
                return redirect(url_for("admin_vouchers"))

        if action == "create":
            code = (request.form.get("code") or "").strip()
            try:
                max_uses = max(1, int(request.form.get("max_uses") or 1))
            except ValueError:
                max_uses = 1
            if not code:
                flash_error("Bitte einen Code angeben.")
            else:
                try:
                    db.execute(
                        "INSERT INTO vouchers (code, max_uses, used_count, active, created_at, tariff_id) "
                        "VALUES (?, ?, 0, 1, ?, ?)",
                        (code, max_uses, utcnow().isoformat(), tariff_id),
                    )
                    db.commit()
                    flash(f"Gutscheincode „{code}“ wurde angelegt.")
                except sqlite3.IntegrityError:
                    flash_error("Dieser Code existiert bereits.")

        elif action == "bulk_generate":
            try:
                count = max(1, min(200, int(request.form.get("count") or 0)))
            except ValueError:
                count = 0
            prefix = (request.form.get("prefix") or "MA").strip() or "MA"
            created = []
            for _ in range(count):
                for attempt in range(5):
                    code = f"{prefix}-{secrets.token_hex(4).upper()}"
                    try:
                        db.execute(
                            "INSERT INTO vouchers (code, max_uses, used_count, active, created_at, tariff_id) "
                            "VALUES (?, 1, 0, 1, ?, ?)",
                            (code, utcnow().isoformat(), tariff_id),
                        )
                        created.append(code)
                        break
                    except sqlite3.IntegrityError:
                        # Extremely unlikely code collision – try again with a new one.
                        continue
                else:
                    flash_error(
                        "Ein Code konnte nach mehreren Versuchen nicht eindeutig generiert werden – bitte erneut versuchen."
                    )
            db.commit()
            if created:
                flash(f"{len(created)} Einzel-Codes erstellt: " + ", ".join(created))

        elif action == "toggle":
            voucher_id = request.form.get("voucher_id")
            db.execute("UPDATE vouchers SET active = 1 - active WHERE id=?", (voucher_id,))
            db.commit()

        elif action == "delete":
            voucher_id = request.form.get("voucher_id")
            db.execute("DELETE FROM vouchers WHERE id=?", (voucher_id,))
            db.commit()

        return redirect(url_for("admin_vouchers"))

    vouchers = db.execute(
        "SELECT v.*, p.name AS tariff_name, p.amount_cents AS tariff_amount_cents, p.active AS tariff_active FROM vouchers v LEFT JOIN tariffs p ON p.id=v.tariff_id ORDER BY v.created_at DESC"
    ).fetchall()
    return render_template(
        "admin_vouchers.html",
        vouchers=vouchers,
        tariffs=[t for t in event_tariffs(db) if t["visibility"] == "code" and t["active"]],
        currency=CURRENCY,
    )


@app.route("/admin/floorplan", methods=["GET", "POST"])
@login_required
def admin_floorplan():
    db = get_db()

    if request.method == "POST":
        file = request.files.get("floorplan")
        if file and file.filename and allowed_file(file.filename):
            file_bytes = file.read()
            if not is_valid_image(file_bytes):
                flash_error("Die Datei ist kein gültiges Bild.")
                return redirect(url_for("admin_floorplan"))

            old_image = get_setting(db, "floorplan_image")
            if old_image:
                old_path = os.path.join(UPLOAD_FOLDER, old_image)
                if os.path.exists(old_path):
                    os.remove(old_path)
            ext = secure_filename(file.filename).rsplit(".", 1)[1].lower()
            filename = f"floorplan.{ext}"
            with open(os.path.join(UPLOAD_FOLDER, filename), "wb") as f:
                f.write(file_bytes)
            set_setting(db, "floorplan_image", filename)
            flash("Lageplan wurde hochgeladen.")
        else:
            flash_error("Bitte eine gültige Bilddatei auswählen (png, jpg, jpeg, webp).")
        return redirect(url_for("admin_floorplan"))

    image = get_setting(db, "floorplan_image")
    tables = db.execute(
        "SELECT * FROM tables WHERE event_id=(SELECT id FROM events WHERE archived_at IS NULL) ORDER BY number"
    ).fetchall()
    query = request.args.get("q", "").strip()[:80]
    inventory_filter = request.args.get("filter", "all")
    if inventory_filter not in ("all", "free", "held", "booked", "inactive", "unplaced"):
        inventory_filter = "all"
    filtered = [t for t in tables if (not query or query in str(t["number"])) and (
        inventory_filter == "all"
        or (inventory_filter in ("free", "held", "booked") and t["active"] and t["status"] == inventory_filter)
        or (inventory_filter == "inactive" and not t["active"])
        or (inventory_filter == "unplaced" and (t["pos_x"] is None or t["pos_y"] is None))
    )]
    page_sizes = (12, 25, 50, 100)
    per_page = request.args.get("per_page", 12, type=int)
    if per_page not in page_sizes:
        per_page = 12
    page_count = max(1, (len(filtered) + per_page - 1) // per_page)
    page = min(page_count, max(1, request.args.get("page", 1, type=int)))
    selected = next((t for t in tables if str(t["id"]) == request.args.get("edit")), None)
    return render_template(
        "admin_floorplan.html",
        inventory=filtered[(page - 1) * per_page:page * per_page],
        per_page=per_page, page_sizes=page_sizes,
        inventory_count=len(filtered), page=page, page_count=page_count,
        query=query, inventory_filter=inventory_filter, selected=selected,
        image_url=url_for("static", filename=f"uploads/{image}") if image else None,
        tables=tables,
        tariffs=event_tariffs(db),
        event=active_event(db),
    )


@app.route("/admin/api/set-position", methods=["POST"])
@login_required
def admin_set_position():
    data = json_object()
    number = positive_id(data, "number")
    x = data.get("x")
    y = data.get("y")
    if any(type(value) not in (int, float) or not 0 <= value <= 100 for value in (x, y)):
        raise BadRequest("Positionen müssen Zahlen zwischen 0 und 100 sein.")

    db = get_db()
    db.execute(
        "UPDATE tables SET pos_x=?, pos_y=? WHERE number=? AND event_id=(SELECT id FROM events WHERE archived_at IS NULL)",
        (x, y, number),
    )
    db.commit()
    return jsonify({"ok": True})


@app.route("/admin/api/clear-position", methods=["POST"])
@login_required
def admin_clear_position():
    data = json_object()
    number = positive_id(data, "number")

    db = get_db()
    db.execute(
        "UPDATE tables SET pos_x=NULL, pos_y=NULL WHERE number=? AND event_id=(SELECT id FROM events WHERE archived_at IS NULL)",
        (number,),
    )
    db.commit()
    return jsonify({"ok": True})
