import hmac

from flask import redirect, render_template, request, session, url_for

from ..admin_sessions import create_admin_session, end_admin_session
from ..config import ADMIN_PASSWORD
from ..database import get_db
from ..web import app, flash_error, limiter


@app.route("/admin/login", methods=["GET", "POST"])
@limiter.limit("10 per minute")
def admin_login():
    if request.method == "POST":
        password = request.form.get("password", "")
        if ADMIN_PASSWORD and hmac.compare_digest(password.encode(), ADMIN_PASSWORD.encode()):
            session.clear()
            session.permanent = True
            session["admin_session"] = create_admin_session(get_db())
            return redirect(url_for("admin_dashboard"))
        app.logger.warning("Failed admin login from %s", request.remote_addr)
        flash_error("Falsches Passwort.")
    return render_template("admin_login.html")


@app.route("/admin/logout", methods=["POST"])
def admin_logout():
    end_admin_session(get_db(), session.pop("admin_session", None))
    return redirect(url_for("admin_login"))
