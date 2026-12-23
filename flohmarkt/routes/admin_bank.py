from flask import flash, redirect, render_template, request, url_for
from werkzeug.exceptions import BadRequest

from ..web import app, login_required
from ..utils import text_field
from ..database import get_db, get_setting, set_setting
from ..bank import normalize_bic, normalize_iban


@app.route("/admin/bank", methods=["GET", "POST"])
@login_required
def admin_bank():
    db = get_db()
    fields = ("holder", "iban", "bic")
    values = {field: get_setting(db, f"bank_{field}", "") for field in fields}
    error = None
    if request.method == "POST":
        values = {field: request.form.get(field, "").strip() for field in fields}
        try:
            if any(values.values()):
                values["iban"] = normalize_iban(values["iban"])
                values["bic"] = normalize_bic(values["bic"])
                try:
                    values["holder"] = text_field(values, "holder", 70, required=True)
                except BadRequest:
                    raise BadRequest("Bitte einen Kontoinhaber mit höchstens 70 Zeichen angeben.")
            for field in fields:
                set_setting(db, f"bank_{field}", values[field])
            flash("Bankverbindung wurde gespeichert.")
            return redirect(url_for("admin_bank"))
        except BadRequest as exc:
            error = exc.description
    return render_template("admin_bank.html", values=values, error=error), 400 if error else 200
