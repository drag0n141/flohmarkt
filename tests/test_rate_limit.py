from test_booking import mod, client_for  # noqa: F401


def test_rate_limit_message_is_german(mod, monkeypatch):
    monkeypatch.setattr(mod.limiter, "enabled", True)
    mod.limiter.reset()
    client, headers = client_for(mod)
    replies = [
        client.post("/api/waitlist", headers=headers, json={"email": "invalid"}) for _ in range(6)
    ]
    assert replies[-1].status_code == 429
    assert replies[-1].json["error"].startswith("Zu viele Anfragen")
    pages = [client.get("/admin/login") for _ in range(11)]
    assert pages[-1].status_code == 429
    assert "Zu viele Anfragen" in pages[-1].text
    mod.limiter.reset()
