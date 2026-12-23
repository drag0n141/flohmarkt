import pytest
from test_booking import mod, client_for, register, connect  # noqa: F401
from test_archive import archive
from test_cancellation_email import admin_client


@pytest.fixture
def ready(mod, monkeypatch):
    monkeypatch.setattr(mod, "PAYPAL_CLIENT_ID", "client-id")
    monkeypatch.setattr(mod, "PAYPAL_CLIENT_SECRET", "example")
    return mod


def save(mod, *methods):
    admin, headers = admin_client(mod)
    return admin.post(
        "/admin/pricing",
        headers=headers,
        data={"action": "payment_methods", "event_id": "1", "methods": list(methods)},
    )


def enabled(mod):
    with connect(mod) as db:
        return mod.enabled_payment_methods(db)


def test_change_applies_immediately(ready):
    client, headers = client_for(ready)
    assert save(ready, "sepa").status_code == 302
    page = client.get("/").text
    assert 'value="sepa"' in page and 'value="paypal"' not in page
    assert "paypal.com/sdk" not in page
    response = register(client, headers, payment_method="paypal")
    assert response.status_code == 400 and "nicht verfügbar" in response.json["error"]
    assert register(client, headers).json["payment_method"] == "sepa"
    assert save(ready, "paypal").status_code == 302
    assert enabled(ready) == ["paypal"]


def test_invalid_selections_are_rejected(ready):
    assert save(ready).status_code == 400
    assert save(ready, "sepa", "cash").status_code == 400
    assert enabled(ready) == ["paypal", "sepa"]


def test_paypal_requires_credentials(ready, monkeypatch):
    save(ready, "sepa")
    monkeypatch.setattr(ready, "PAYPAL_CLIENT_SECRET", "")
    response = save(ready, "paypal", "sepa")
    assert response.status_code == 400 and "Zugangsdaten" in response.text
    assert enabled(ready) == ["sepa"]


def test_open_paypal_reservation_can_still_be_paid(ready):
    client, headers = client_for(ready)
    register(client, headers, payment_method="paypal")
    save(ready, "sepa")
    assert "paypal.com/sdk" in client.get("/").text
    assert "paypal.com/sdk" not in client_for(ready)[0].get("/").text


def test_environment_is_only_imported_once(ready, monkeypatch):
    save(ready, "sepa")
    monkeypatch.setattr(ready, "ENABLED_PAYMENT_METHODS", ["paypal"])
    ready.init_db()
    assert enabled(ready) == ["sepa"]
    with connect(ready) as db:
        db.execute("DELETE FROM settings WHERE key='payment_methods'")
    ready.init_db()
    assert enabled(ready) == ["paypal"]


def test_selection_survives_archiving(ready):
    save(ready, "sepa")
    archive(*admin_client(ready))
    assert enabled(ready) == ["sepa"]
