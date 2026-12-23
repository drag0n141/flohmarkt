from test_booking import mod, client_for, register, connect, get_reg  # noqa: F401
from test_booking_link import linked, path_from_mail  # noqa: F401
from test_cancellation_email import admin_client, outbox

ACCOUNT = {"holder": "Förderverein Beispiel", "iban": "de89 3704 0044 0532 0130 00", "bic": "COBADEFFXXX"}


def save_account(mod, **changes):
    admin, headers = admin_client(mod)
    return admin.post("/admin/bank", headers=headers, data={**ACCOUNT, **changes})


def test_transfer_booking_contains_bank_details_and_code(mod):
    assert save_account(mod).status_code == 302
    client, headers = client_for(mod)
    transfer = register(client, headers, payment_method="sepa").json["transfer"]
    assert transfer["iban"] == "DE89 3704 0044 0532 0130 00"
    assert transfer["qr_code"].startswith("data:image/svg+xml")
    assert "IBAN: DE89 3704 0044 0532 0130 00" in outbox(mod, "sepa")[0]["body"]


def test_payload_follows_the_epc_layout(mod):
    account = {"holder": "Förderverein", "iban": "DE89 3704 0044 0532 0130 00", "bic": ""}
    assert mod.girocode_payload(account, 7.5, "FLOHMARKT-12").split("\n") == [
        "BCD", "002", "1", "SCT", "", "Förderverein", "DE89370400440532013000",
        "EUR7.50", "", "", "FLOHMARKT-12",
    ]


def test_invalid_accounts_are_rejected(mod):
    for change in (
        {"iban": "DE88 3704 0044 0532 0130 00"},
        {"iban": "DE89"},
        {"iban": ""},
        {"bic": "123"},
        {"holder": ""},
        {"holder": "x" * 71},
    ):
        assert save_account(mod, **change).status_code == 400
    with connect(mod) as db:
        assert mod.bank_account(db) is None


def test_details_are_limited_to_open_transfers(mod):
    save_account(mod)
    client, headers = client_for(mod)
    assert register(client, headers).json["transfer"] is None
    reg_id = register(client, headers, table=2, payment_method="sepa").json["registration_id"]
    with connect(mod) as db:
        mod.finalize_paid_registration(db, reg_id)
    assert client.get("/api/booking").json["booking"]["transfer"] is None


def test_unconfigured_account_and_foreign_currency_have_no_code(mod, monkeypatch):
    client, headers = client_for(mod)
    assert register(client, headers, payment_method="sepa").json["transfer"] is None
    save_account(mod)
    monkeypatch.setattr(mod, "CURRENCY", "CHF")
    transfer = client.get("/api/booking").json["booking"]["transfer"]
    assert transfer["qr_code"] is None and transfer["holder"] == ACCOUNT["holder"]


def test_booking_link_shows_the_code(linked):
    save_account(linked)
    client, headers = client_for(linked)
    register(client, headers, payment_method="sepa")
    page = linked.app.test_client().get(path_from_mail(linked)).text
    assert "GiroCode" in page and "DE89 3704" in page


def test_account_can_be_removed_and_requires_login(mod):
    save_account(mod)
    assert save_account(mod, holder="", iban="", bic="").status_code == 302
    with connect(mod) as db:
        assert mod.bank_account(db) is None
    assert mod.app.test_client().get("/admin/bank").status_code == 302
