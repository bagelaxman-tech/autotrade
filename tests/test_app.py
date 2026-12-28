from fastapi.testclient import TestClient

from autotrade.app import create_app
from autotrade.config import Settings


def client(tmp_path):
    app = create_app(Settings(sideways_rule="off", log_dir=str(tmp_path)), sim=True)
    return app, TestClient(app, base_url="http://127.0.0.1")


def test_page_and_state(tmp_path):
    app, c = client(tmp_path)
    assert "BUY CALL" in c.get("/").text
    s = c.get("/api/state").json()
    assert s["logged_in"] and s["mode"] == "PRACTICE" and s["lot_size"] == 65


def test_tap_needs_page_token(tmp_path):
    app, c = client(tmp_path)
    assert c.post("/api/tap/buy/ce").status_code == 403
    r = c.post("/api/tap/buy/ce", headers={"X-Autotrade-Token": app.state.st.token}).json()
    assert r["ok"], r


def test_rejects_other_hosts(tmp_path):
    app = create_app(Settings(sideways_rule="off", log_dir=str(tmp_path)), sim=True)
    c = TestClient(app, base_url="http://evil.example")
    assert c.get("/api/state").status_code == 403
