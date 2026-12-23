import re

import pytest
from test_booking import mod, client_for, register, connect, get_reg  # noqa: F401
from test_cancellation_email import admin_client, expire, outbox


@pytest.fixture
def linked(mod, monkeypatch):
    monkeypatch.setattr(mod, "PUBLIC_URL", "https://flohmarkt.example.org")
    return mod


def path_from_mail(mod, pattern="sepa"):
    body = outbox(mod, pattern)[-1]["body"]
    return re.search(r"https://flohmarkt\.example\.org(/buchung/\S+)", body).group(1)


def book(mod):
    owner, headers = client_for(mod)
    reg_id = register(owner, headers, payment_method="sepa").json["registration_id"]
    return reg_id, path_from_mail(mod)


def request_cancellation(mod, path, **data):
    visitor, headers = client_for(mod)
    return visitor.post(path + "/storno", headers=headers, data=data, follow_redirects=True)


def test_link_works_without_the_original_session(linked):
    _, path = book(linked)
    response = linked.app.test_client().get(path)
    assert response.status_code == 200
    assert "Zahlung ausstehend" in response.text and "FLOHMARKT-1" in response.text
    assert response.headers["Cache-Control"] == "no-store"
    assert "noindex" in response.headers["X-Robots-Tag"]


def test_no_link_without_public_url(mod):
    client, headers = client_for(mod)
    register(client, headers, payment_method="sepa")
    assert "/buchung/" not in outbox(mod, "sepa")[0]["body"]


def test_placeholder_prevents_a_second_link(linked):
    with connect(linked) as db:
        linked.set_setting(db, "email_sepa_body", "Hier: {{link}} Ende")
    client, headers = client_for(linked)
    register(client, headers, payment_method="sepa")
    assert outbox(linked, "sepa")[0]["body"].count("/buchung/") == 1


def test_manipulated_and_outdated_links_are_rejected(linked):
    reg_id, path = book(linked)
    client = linked.app.test_client()
    assert client.get(path + "x").status_code == 404
    assert client.get("/buchung/invalid").status_code == 404
    with connect(linked) as db:
        db.execute("UPDATE registrations SET email='neu@example.org' WHERE id=?", (reg_id,))
    assert client.get(path).status_code == 404


def test_request_keeps_booking_until_admin_cancels(linked):
    reg_id, path = book(linked)
    page = request_cancellation(linked, path, note="Bin krank")
    assert "ist eingegangen" in page.text
    reg = get_reg(linked, reg_id)
    assert reg["status"] == "pending" and reg["cancel_request_note"] == "Bin krank"
    with connect(linked) as db:
        assert db.execute("SELECT status FROM tables WHERE number=1").fetchone()[0] == "held"
    admin, headers = admin_client(linked)
    assert "Offene Stornoanfragen: 1" in admin.get("/admin").text
    assert "Storno angefragt" in admin.get("/admin?filter=cancellation").text
    assert "Bin krank" in admin.get(f"/admin/registrations/{reg_id}/edit").text
    admin.post(f"/admin/cancel/{reg_id}", headers=headers, data={"notify": "yes"})
    assert "Offene Stornoanfragen" not in admin.get("/admin").text
    assert "Storniert oder abgelaufen" in linked.app.test_client().get(path).text


def test_declined_request_cannot_be_repeated(linked):
    reg_id, path = book(linked)
    request_cancellation(linked, path)
    admin, headers = admin_client(linked)
    admin.post(f"/admin/decline-cancellation/{reg_id}", headers=headers)
    page = request_cancellation(linked, path)
    assert "nicht angenommen" in page.text
    reg = get_reg(linked, reg_id)
    assert reg["cancel_requested_at"] is None and reg["status"] == "pending"


def test_request_requires_csrf_and_valid_state(linked):
    reg_id, path = book(linked)
    assert linked.app.test_client().post(path + "/storno").status_code == 400
    assert request_cancellation(linked, path, note="x" * 301).status_code == 400
    expire(linked, reg_id)
    request_cancellation(linked, path)
    assert get_reg(linked, reg_id)["cancel_requested_at"] is None


def test_decline_requires_admin(linked):
    reg_id, path = book(linked)
    request_cancellation(linked, path)
    client, headers = client_for(linked)
    client.post(f"/admin/decline-cancellation/{reg_id}", headers=headers)
    assert get_reg(linked, reg_id)["cancel_requested_at"]
