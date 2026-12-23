import io
import re
import runpy
import subprocess
import sys
from datetime import timedelta
from unittest.mock import Mock

import pytest
from PIL import Image
from test_booking import mod, admin_token, client_for, connect, get_reg, register  # noqa: F401
from test_archive import archive
from test_booking_link import linked, path_from_mail  # noqa: F401
from test_cancellation_email import admin_client, expire, outbox
from test_waitlist import full, join, notify  # noqa: F401


def test_open_reservations_are_limited_per_browser(mod):
    client, headers = client_for(mod)
    codes = [
        register(
            client, headers, table=n, email=f"p{n}@example.org", payment_method="sepa"
        ).status_code
        for n in range(1, 7)
    ]
    assert codes == [200] * 5 + [429]
    expire(mod, 1)
    assert (
        register(client, headers, table=6, email="p6@example.org", payment_method="sepa").status_code
        == 200
    )


def test_open_reservations_are_limited_per_email(mod):
    codes = [
        register(
            *client_for(mod), table=n, email="A@example.org" if n % 2 else "a@example.org"
        ).status_code
        for n in range(1, 7)
    ]
    assert codes == [200] * 5 + [429]
    assert register(*client_for(mod), table=6, email="b@example.org").status_code == 200


def test_paid_bookings_do_not_count_as_open(mod):
    client, headers = client_for(mod)
    for n in range(1, 6):
        reg_id = register(client, headers, table=n, payment_method="sepa").json["registration_id"]
        with connect(mod) as db:
            assert mod.finalize_paid_registration(db, reg_id) == "booked"
    assert register(client, headers, table=6).status_code == 200


def test_daily_limit_per_email_also_counts_cancelled(mod):
    for n in range(1, 11):
        assert register(*client_for(mod), payment_method="sepa").status_code == 200
        expire(mod, n)
        with connect(mod) as db:
            mod.release_stale_holds(db)
    assert register(*client_for(mod), payment_method="sepa").status_code == 429


@pytest.mark.parametrize(
    "name",
    [
        "Gewinn https://boese.example/x",
        "www.boese.de",
        "bit.ly/abc",
        "boese.example",
        "{{iban}}",
        "\ud800",
        "a\u202eb",
        "x" * 101,
    ],
)
def test_names_with_links_or_control_characters_are_rejected(mod, name):
    assert register(*client_for(mod), name=name).status_code == 400


@pytest.mark.parametrize(
    "name", ["Dr. Müller", "Dr.Müller", "Müller-Lüdenscheidt", "O'Neil, J.R.", "Kita c/o Meyer", "李雷"]
)
def test_ordinary_names_are_accepted(mod, name):
    assert register(*client_for(mod), name=name).status_code == 200


def test_placeholders_are_replaced_in_a_single_pass(mod):
    assert mod.render_email_template("{{a}} {{b}} {{c}}", a="{{b}}", b="x") == "{{b}} x {{c}}"


@pytest.mark.parametrize("password", ["please-change", "short"])
def test_weak_admin_password_stops_the_app(mod, password, monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD", password)
    result = subprocess.run(
        [sys.executable, "-c", "import flohmarkt.config"], capture_output=True, text=True
    )
    assert result.returncode and "ADMIN_PASSWORD" in result.stderr


def login(mod, password="test-admin-password"):
    client, headers = client_for(mod)
    response = client.post("/admin/login", headers=headers, data={"password": password})
    return client, headers, response


def test_logout_revokes_a_copied_cookie(mod):
    client, _, response = login(mod)
    assert response.location.endswith("/admin")
    page = client.get("/admin")
    assert page.headers["Cache-Control"] == "no-store"
    copy = mod.app.test_client()
    copy.set_cookie("session", client.get_cookie("session").value)
    assert copy.get("/admin").status_code == 200
    assert client.get("/admin/logout").status_code == 405
    token = re.search(r'name="csrf-token" content="([^"]+)"', page.text).group(1)
    assert client.post("/admin/logout", data={"csrf_token": token}).status_code == 302
    assert client.get("/admin").status_code == 302
    assert copy.get("/admin").status_code == 302


def test_password_change_and_expiry_end_sessions(mod, monkeypatch):
    client, _, _ = login(mod)
    with monkeypatch.context() as patch:
        patch.setattr(mod, "ADMIN_PASSWORD", "another-long-password")
        assert client.get("/admin").status_code == 302
    assert client.get("/admin").status_code == 200
    later = mod.utcnow() + timedelta(hours=9)
    monkeypatch.setattr(mod, "utcnow", lambda: later)
    assert client.get("/admin").status_code == 302


def test_failed_login_is_logged_without_the_password(mod, caplog):
    login(mod, "wrong-secret")
    assert "Failed admin login from 127.0.0.1" in caplog.text
    assert "wrong-secret" not in caplog.text


def test_waitlist_needs_a_confirmed_address(full):
    client, headers = client_for(full)
    assert join(full, confirm=False).status_code == 200
    assert join(full, confirm=False).status_code == 200
    mails = outbox(full, "optin-%")
    assert len(mails) == 1
    path = re.search(r"example\.org(/warteliste/bestaetigen/\S+)", mails[0]["body"]).group(1)
    assert "Eintrag bestätigen" in client.get(path).text
    expire(full, 1)
    assert not notify(full)
    assert client.get(path.replace("bestaetigen/", "")).status_code == 404
    assert "ist bestätigt" in client.post(path, headers=headers).text
    assert len(notify(full)) == 1


def test_unconfirmed_waitlist_entries_expire(full, monkeypatch):
    join(full, "a@example.org", confirm=False)
    join(full, "b@example.org")
    later = full.utcnow() + timedelta(days=8)
    monkeypatch.setattr(full, "utcnow", lambda: later)
    with connect(full) as db:
        full.purge_unconfirmed_entries(db)
        assert [row["email"] for row in db.execute("SELECT email FROM waitlist")] == ["b@example.org"]


def test_existing_waitlist_entries_stay_active_after_the_upgrade(mod):
    with connect(mod) as db:
        db.execute("ALTER TABLE waitlist DROP COLUMN confirmed_at")
        db.execute("ALTER TABLE waitlist DROP COLUMN confirm_sent_at")
        db.execute("INSERT INTO waitlist (event_id,email,created_at) VALUES (1,'a@b.de','2026-01-01')")
    mod.init_db()
    with connect(mod) as db:
        assert db.execute("SELECT confirmed_at FROM waitlist").fetchone()[0] == "2026-01-01"


def test_booking_link_ends_with_the_event(linked):
    client, headers = client_for(linked)
    register(client, headers, payment_method="sepa")
    path = path_from_mail(linked)
    assert client.get(path).status_code == 200
    archive(*admin_client(linked))
    assert client.get(path).status_code == 404


def test_old_emails_lose_their_content(mod, monkeypatch):
    register(*client_for(mod), payment_method="sepa")
    register(*client_for(mod), table=2, payment_method="sepa")
    with connect(mod) as db:
        db.execute("UPDATE email_outbox SET sent_at=? WHERE id=1", (mod.utcnow().isoformat(),))
    later = mod.utcnow() + timedelta(days=91)
    monkeypatch.setattr(mod, "utcnow", lambda: later)
    with connect(mod) as db:
        mod.purge_old_emails(db)
    old, unsent = outbox(mod, "sepa")
    assert old["recipient"] == old["body"] == "" and unsent["body"]


def test_only_the_booking_page_allows_paypal_scripts(mod):
    client = mod.app.test_client()
    assert "paypal" in client.get("/").headers["Content-Security-Policy"]
    policy = client.get("/admin/login").headers["Content-Security-Policy"]
    assert "paypal" not in policy and "script-src 'self';" in policy


def test_admin_pages_have_no_inline_handlers(mod):
    register(*client_for(mod), payment_method="sepa")
    client, _ = admin_client(mod)
    for path in ("/admin", "/admin/registrations/1/edit", "/admin/faq", "/admin/event"):
        page = client.get(path).text
        assert "data-confirm=" in page and not re.search(r"\son[a-z]+=", page)


def image_bytes(image_format, **options):
    output = io.BytesIO()
    Image.new("RGB", (20, 10), "red").save(output, image_format, **options)
    return output.getvalue()


@pytest.mark.parametrize("image_format", ["GIF", "TIFF", "EPS", "ICO"])
def test_other_image_formats_are_rejected(mod, image_format):
    with pytest.raises(mod.BadRequest):
        mod.clean_image(image_bytes(image_format))


@pytest.mark.parametrize("image_format,ext", [("JPEG", "jpg"), ("PNG", "png"), ("WEBP", "webp")])
def test_upload_is_stored_without_metadata(mod, tmp_path, monkeypatch, image_format, ext):
    monkeypatch.setattr(mod, "UPLOAD_FOLDER", str(tmp_path))
    exif = Image.Exif()
    exif[0x010E] = "secret-position"
    exif[0x0112] = 6
    data = image_bytes(image_format, exif=exif)
    assert b"secret-position" in data
    client, headers = admin_client(mod)
    client.post(
        "/admin/floorplan", headers=headers, data={"floorplan": (io.BytesIO(data), "plan.png")}
    )
    stored = (tmp_path / f"floorplan.{ext}").read_bytes()
    assert b"secret-position" not in stored
    with Image.open(io.BytesIO(stored)) as image:
        assert image.size == (10, 20) and not image.getexif()


def test_huge_images_are_rejected(mod, monkeypatch):
    monkeypatch.setattr(mod, "MAX_IMAGE_PIXELS", 100)
    with pytest.raises(mod.BadRequest, match="zu groß"):
        mod.clean_image(image_bytes("PNG"))


def response(status=200, **data):
    result = Mock(status_code=status)
    result.json.return_value = data
    return result


@pytest.fixture
def paypal(mod, monkeypatch):
    monkeypatch.setattr(mod, "PAYPAL_WEBHOOK_ID", "WEBHOOK")
    monkeypatch.setitem(mod._token, "value", None)
    post = Mock()
    monkeypatch.setattr("flohmarkt.paypal.requests.post", post)
    return post


def test_webhook_without_signature_never_contacts_paypal(mod, paypal):
    assert mod.app.test_client().post("/webhooks/paypal", json={}).status_code == 400
    paypal.assert_not_called()


def test_paypal_token_is_reused_and_renewed_once_after_401(mod, paypal, monkeypatch):
    paypal.side_effect = [
        response(access_token="one", expires_in=3600),
        response(access_token="two", expires_in=3600),
    ]
    get = Mock(side_effect=[response(id="A"), response(401), response(id="B")])
    monkeypatch.setattr("flohmarkt.paypal.requests.get", get)
    assert mod.paypal_get_order("A")["id"] == "A"
    assert paypal.call_count == 1
    assert mod.paypal_get_order("B")["id"] == "B"
    assert paypal.call_count == 2
    assert get.call_args.kwargs["headers"]["Authorization"] == "Bearer two"


def test_access_log_hides_link_tokens():
    redact = runpy.run_path("gunicorn.conf.py")["redact"]
    assert redact("GET /buchung/abc.def/storno HTTP/1.1") == "GET /buchung/[redacted]/storno HTTP/1.1"
    assert redact("/warteliste/abc.def") == "/warteliste/[redacted]"
    assert redact("/warteliste/bestaetigen/abc") == "/warteliste/bestaetigen/[redacted]"
    assert redact("/api/waitlist") == "/api/waitlist"
