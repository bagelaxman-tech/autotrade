import pytest
from fastapi.testclient import TestClient

from autotrade.app import create_app
from autotrade.config import Settings

TOKEN = "t" * 32
PHONE = "autotrade.example.ts.net"


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOTRADE_PHONE_TOKEN", TOKEN)
    return create_app(Settings(sideways_rule="off", log_dir=str(tmp_path), phone_hosts=[PHONE]), sim=True)


def phone(app):
    return TestClient(app, base_url=f"https://{PHONE}")


AUTH = {"Authorization": f"Bearer {TOKEN}"}


def test_needs_bearer_token(app):
    c = phone(app)
    assert c.get("/api/v1/state").status_code == 401
    assert c.get("/api/v1/state", headers={"Authorization": "Bearer wrong"}).status_code == 401
    s = c.get("/api/v1/state", headers=AUTH).json()
    assert s["logged_in"] and s["mode"] == "PRACTICE"


def test_tap_and_kill(app):
    c = phone(app)
    r = c.post("/api/v1/tap/buy/ce", headers=AUTH).json()
    assert r["ok"], r
    assert c.post("/api/v1/tap/short/ce", headers=AUTH).status_code == 400
    assert c.post("/api/v1/kill", headers=AUTH).json()["ok"]


def test_phone_host_never_gets_desktop_page_or_page_token_routes(app):
    c = phone(app)
    home = c.get("/")
    assert "BUY CALL" not in home.text and "Kite login finished" in home.text
    assert c.post("/api/tap/buy/ce", headers={"X-Autotrade-Token": app.state.st.token}).status_code == 403
    assert c.get("/api/state").status_code == 403


def test_proxied_request_on_local_host_is_treated_as_phone(app):
    c = TestClient(app, base_url="http://127.0.0.1")
    r = c.get("/", headers={"X-Forwarded-For": "100.64.0.2"})
    assert "BUY CALL" not in r.text


def test_login_needs_one_time_link(app):
    c = phone(app)
    assert c.get("/login", follow_redirects=False).status_code == 403
    links = app.state.phone_links
    code = links.new()
    assert links.use(code) and not links.use(code)


def test_off_without_token(tmp_path, monkeypatch):
    monkeypatch.delenv("AUTOTRADE_PHONE_TOKEN", raising=False)
    a = create_app(Settings(sideways_rule="off", log_dir=str(tmp_path), phone_hosts=[PHONE]), sim=True)
    assert phone(a).get("/api/v1/state", headers=AUTH).status_code == 403
    local = TestClient(a, base_url="http://127.0.0.1")
    assert local.get("/api/v1/state", headers=AUTH).status_code == 404
    assert "BUY CALL" in local.get("/").text


def test_short_token_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOTRADE_PHONE_TOKEN", "short")
    with pytest.raises(SystemExit):
        create_app(Settings(sideways_rule="off", log_dir=str(tmp_path)), sim=True)


def test_phone_browser_gets_full_screens_only_for_listed_tailscale_user(tmp_path):
    app = create_app(Settings(sideways_rule="off", log_dir=str(tmp_path), phone_hosts=[PHONE], phone_ui_users=["me@example.com"]), sim=True)
    c = phone(app)
    assert c.get("/chain").status_code == 403                                           # no identity
    assert c.get("/chain", headers={"Tailscale-User-Login": "someone@else.com"}).status_code == 403
    r = c.get("/chain", headers={"Tailscale-User-Login": "Me@Example.com"})
    assert r.status_code == 200 and "CALLS" in r.text
