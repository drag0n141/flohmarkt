from datetime import timedelta

from test_booking import admin_token, mod, client_for, register, connect, get_reg  # noqa: F401


def admin_client(mod):
    client, headers = client_for(mod)
    with client.session_transaction() as session:
        session["admin_session"] = admin_token(mod)
    return client, headers


def outbox(mod, pattern):
    with connect(mod) as db:
        return db.execute(
            "SELECT * FROM email_outbox WHERE kind LIKE ? ORDER BY id", (pattern,)
        ).fetchall()


def expire(mod, reg_id):
    with connect(mod) as db:
        db.execute(
            "UPDATE registrations SET expires_at=? WHERE id=?",
            ((mod.utcnow() - timedelta(minutes=1)).isoformat(), reg_id),
        )
    with connect(mod) as db:
        mod.release_stale_holds(db)


def test_admin_cancellation_sends_reason(mod):
    client, headers = admin_client(mod)
    reg_id = register(client, headers, payment_method="sepa").json["registration_id"]
    client.post(
        f"/admin/cancel/{reg_id}",
        headers=headers,
        data={"notify": "yes", "reason": "Tisch doppelt vergeben"},
    )
    (mail,) = outbox(mod, "cancelled%")
    assert "Grund: Tisch doppelt vergeben" in mail["body"]
    assert mail["cancelled_at"] is None
    assert outbox(mod, "sepa")[0]["cancelled_at"]
    assert "Tisch doppelt vergeben" in client.get(f"/admin/registrations/{reg_id}/edit").text


def test_admin_cancellation_without_reason_drops_the_line(mod):
    client, headers = admin_client(mod)
    with connect(mod) as db:
        mod.set_setting(db, "email_cancelled_body", "Hallo\r\n\r\n{{grund}}\r\n\r\nEnde")
    reg_id = register(client, headers).json["registration_id"]
    client.post(f"/admin/cancel/{reg_id}", headers=headers, data={"notify": "yes"})
    assert outbox(mod, "cancelled")[0]["body"] == "Hallo\r\n\r\nEnde"


def test_admin_cancellation_can_stay_silent(mod):
    client, headers = admin_client(mod)
    reg_id = register(client, headers).json["registration_id"]
    client.post(f"/admin/cancel/{reg_id}", headers=headers)
    assert get_reg(mod, reg_id)["status"] == "cancelled"
    assert not outbox(mod, "cancelled%")


def test_invalid_reason_does_not_cancel(mod):
    client, headers = admin_client(mod)
    reg_id = register(client, headers).json["registration_id"]
    client.post(
        f"/admin/cancel/{reg_id}", headers=headers, data={"notify": "yes", "reason": "x" * 301}
    )
    assert get_reg(mod, reg_id)["status"] == "pending"


def test_only_expired_transfers_are_announced(mod):
    client, headers = client_for(mod)
    transfer = register(client, headers, payment_method="sepa").json["registration_id"]
    paypal = register(client, headers, table=2).json["registration_id"]
    expire(mod, transfer)
    expire(mod, paypal)
    (mail,) = outbox(mod, "expired%")
    assert mail["registration_id"] == transfer
    with connect(mod) as db:
        mod.release_stale_holds(db)
    assert len(outbox(mod, "expired%")) == 1


def test_restored_booking_is_announced_again(mod):
    client, headers = admin_client(mod)
    reg_id = register(client, headers, payment_method="sepa").json["registration_id"]
    expire(mod, reg_id)
    client.post(
        f"/admin/registrations/{reg_id}/edit",
        headers=headers,
        data={"action": "restore", "version": "0", "table": "1"},
    )
    assert get_reg(mod, reg_id)["status"] == "pending"
    assert outbox(mod, "expired")[0]["cancelled_at"]
    expire(mod, reg_id)
    mails = outbox(mod, "expired%")
    assert [mail["kind"] for mail in mails] == ["expired", "expired-2"]
    assert mails[1]["cancelled_at"] is None


def test_contact_change_updates_waiting_notice_and_keeps_reason(mod):
    client, headers = admin_client(mod)
    reg_id = register(client, headers).json["registration_id"]
    client.post(
        f"/admin/cancel/{reg_id}", headers=headers, data={"notify": "yes", "reason": "Absage"}
    )
    client.post(
        f"/admin/registrations/{reg_id}/edit",
        headers=headers,
        data={"action": "contact", "version": "0", "name": "Neu", "email": "neu@example.org"},
    )
    mail = outbox(mod, "cancelled")[0]
    assert mail["recipient"] == "neu@example.org"
    assert "Hallo Neu" in mail["body"] and "Grund: Absage" in mail["body"]


def test_templates_are_editable(mod):
    client, headers = admin_client(mod)
    for kind in ("cancelled", "expired"):
        client.post(
            "/admin/emails",
            headers=headers,
            data={"kind": kind, "subject": f"Betreff {kind}", "body": "Text"},
        )
        assert f"Betreff {kind}" in client.get("/admin/emails").text
