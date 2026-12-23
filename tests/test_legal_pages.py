import re

from test_booking import mod, client_for  # noqa: F401
from test_cancellation_email import admin_client


def save(mod, page, text):
    admin, headers = admin_client(mod)
    return admin.post(
        "/admin/legal", headers=headers, data={"page": page, "text": text}, follow_redirects=True
    )


def test_pages_stay_hidden_until_configured(mod):
    client = mod.app.test_client()
    assert client.get("/datenschutz").status_code == 404
    assert client.get("/impressum").status_code == 404
    assert "/datenschutz" not in client.get("/").text


def test_saved_text_is_linked_and_escaped(mod):
    save(mod, "privacy", "Zeile 1\nZeile 2 <script>alert(1)</script>")
    client = mod.app.test_client()
    page = client.get("/datenschutz").text
    assert "Zeile 1\nZeile 2" in page and "<script>alert" not in page
    home = client.get("/").text
    assert home.count('href="/datenschutz"') == 2 and "/impressum" not in home


def test_clearing_removes_the_page(mod):
    save(mod, "imprint", "Verein")
    assert mod.app.test_client().get("/impressum").status_code == 200
    save(mod, "imprint", "")
    assert mod.app.test_client().get("/impressum").status_code == 404


def test_invalid_input_and_access(mod):
    assert "Unbekannte Seite" in save(mod, "other", "x").text
    assert "höchstens 50.000" in save(mod, "privacy", "x" * 50001).text
    assert mod.app.test_client().get("/admin/legal").status_code == 302


def test_template_matches_the_enabled_features(mod):
    from flohmarkt.routes import legal

    with mod.app.test_request_context():
        full = legal.privacy_template(True, True, True)
        small = legal.privacy_template(False, True, False)
    assert "PayPal" in full and "Warteliste" in full and "8. Deine Rechte" in full
    assert "PayPal" not in small and "Warteliste" not in small and "7. Deine Rechte" in small
    assert "Überweisung" in small and "&" not in full and "{" not in full


def test_unfinished_template_is_not_published(mod):
    from flohmarkt.routes import legal

    with mod.app.test_request_context():
        text = legal.privacy_template(True, True, True)
    response = save(mod, "privacy", text + "\nMein Zusatz")
    assert response.status_code == 400
    assert "[Name des Veranstalters]" in response.text and "Mein Zusatz" in response.text
    assert mod.app.test_client().get("/datenschutz").status_code == 404
    filled = re.sub(r"\[[^\]\n]+\]", "ausgefüllt", text) + " [1]"
    assert "wurde gespeichert" in save(mod, "privacy", filled).text
    assert "[1]" in mod.app.test_client().get("/datenschutz").text
