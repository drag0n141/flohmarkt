import re
from datetime import timedelta
from unittest.mock import Mock

import pytest
from test_booking import mod, client_for, register, connect  # noqa: F401
from test_archive import archive
from test_cancellation_email import admin_client, expire, outbox


@pytest.fixture
def full(mod, monkeypatch):
    monkeypatch.setattr(mod, "PUBLIC_URL", "https://flohmarkt.example.org")
    monkeypatch.setattr(mod, "SMTP_HOST", "smtp.example.invalid")
    with connect(mod) as db:
        db.execute("UPDATE tables SET active=0 WHERE number>1")
    book(mod)
    return mod


def book(mod, **extra):
    client, headers = client_for(mod)
    response = register(client, headers, payment_method="sepa", **extra)
    assert response.status_code == 200
    return response.json["registration_id"]


def join(mod, email="warte@example.org", confirm=True):
    client, headers = client_for(mod)
    response = client.post("/api/waitlist", headers=headers, json={"email": email})
    if confirm and response.status_code == 200:
        with connect(mod) as db:
            db.execute("UPDATE waitlist SET confirmed_at=created_at WHERE email=?", (email,))
    return response


def notify(mod):
    with connect(mod) as db:
        mod.notify_waitlist(db)
    return outbox(mod, "waitlist-%")


def test_joining_is_only_possible_when_sold_out(full):
    assert join(full).status_code == 200
    assert join(full, "WARTE@example.org").status_code == 200
    with connect(full) as db:
        assert db.execute("SELECT COUNT(*) FROM waitlist").fetchone()[0] == 1
    assert join(full, "ungueltig").status_code == 400
    expire(full, 1)
    assert join(full, "neu@example.org").status_code == 409


def test_waitlist_needs_mail_and_public_url(full, monkeypatch):
    assert "waitlist-form" in client_for(full)[0].get("/").text
    monkeypatch.setattr(full, "PUBLIC_URL", "")
    assert join(full).status_code == 409
    assert "waitlist-form" not in client_for(full)[0].get("/").text


def test_everyone_is_notified_once_per_sold_out_phase(full, monkeypatch):
    join(full, "a@example.org")
    join(full, "b@example.org")
    assert not notify(full)
    expire(full, 1)
    mails = notify(full)
    assert [mail["recipient"] for mail in mails] == ["a@example.org", "b@example.org"]
    assert "freie Tische: 1" in mails[0]["body"]
    assert len(notify(full)) == 2
    second = book(full)
    notify(full)
    expire(full, second)
    assert len(notify(full)) == 2
    later = full.utcnow() + timedelta(hours=7)
    monkeypatch.setattr(full, "utcnow", lambda: later)
    assert len(notify(full)) == 4


def test_outdated_message_is_dropped_and_entry_stays_armed(full, monkeypatch):
    join(full)
    expire(full, 1)
    assert len(notify(full)) == 1
    second = book(full)
    send = Mock()
    monkeypatch.setattr(full, "deliver_email", send)
    with connect(full) as db:
        full.process_email_outbox(db)
    assert all(not call.args[0]["kind"].startswith("waitlist") for call in send.call_args_list)
    assert not outbox(full, "waitlist-%")
    expire(full, second)
    assert len(notify(full)) == 1


def test_message_is_delivered(full, monkeypatch):
    join(full)
    expire(full, 1)
    notify(full)
    send = Mock()
    monkeypatch.setattr(full, "deliver_email", send)
    with connect(full) as db:
        full.process_email_outbox(db)
    assert outbox(full, "waitlist-%")[0]["sent_at"]
    assert "warte@example.org" in [call.args[0]["recipient"] for call in send.call_args_list]


def test_opt_out_needs_confirmation_and_deletes_the_address(full):
    join(full)
    expire(full, 1)
    path = re.search(r"example\.org(/warteliste/\S+)", notify(full)[0]["body"]).group(1)
    client, headers = client_for(full)
    assert client.get(path).status_code == 200
    with connect(full) as db:
        assert db.execute("SELECT COUNT(*) FROM waitlist").fetchone()[0] == 1
    assert "abgemeldet" in client.post(path + "/abmelden", headers=headers).text
    with connect(full) as db:
        assert db.execute("SELECT COUNT(*) FROM waitlist").fetchone()[0] == 0
    assert not outbox(full, "waitlist-%")
    assert client.get(path).status_code == 404


def test_custom_text_always_gets_an_opt_out_link(full):
    with connect(full) as db:
        full.set_setting(db, "email_waitlist_body", "Frei!")
    join(full)
    expire(full, 1)
    assert "/warteliste/" in notify(full)[0]["body"]


def test_paid_booking_removes_the_entry(full):
    join(full, "PERSON@example.org")
    with connect(full) as db:
        assert full.finalize_paid_registration(db, 1) == "booked"
        assert db.execute("SELECT COUNT(*) FROM waitlist").fetchone()[0] == 0


def test_admin_can_remove_entries_and_archiving_clears_them(full):
    join(full, "a@example.org")
    join(full, "b@example.org")
    admin, headers = admin_client(full)
    assert "a@example.org" in admin.get("/admin/waitlist").text
    admin.post("/admin/waitlist/1/delete", headers=headers)
    assert "a@example.org" not in admin.get("/admin/waitlist").text
    archive(admin, headers)
    with connect(full) as db:
        assert db.execute("SELECT COUNT(*) FROM waitlist").fetchone()[0] == 0
