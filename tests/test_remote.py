import pytest
from fastapi.testclient import TestClient

from autotrade.app import create_app
from autotrade.config import Settings, validate
from autotrade.remote import PinGate, client_allowed


def test_which_devices_may_connect():
    assert client_allowed("100.101.102.103", "tailscale") and client_allowed("100.101.102.103", "lan")
    assert not client_allowed("192.168.1.20", "tailscale") and client_allowed("192.168.1.20", "lan")
    for ip in ("8.8.8.8", "49.205.115.223", "100.200.1.1"):       # public, incl. outside 100.64/10
        assert not client_allowed(ip, "lan")
    assert not client_allowed("192.168.1.20", "off")


def test_wrong_pins_lock_out():
    t = [0.0]
    g = PinGate("482913", clock=lambda: t[0])
    for _ in range(5):
        assert g.try_pin("1.2.3.4", "000000") is None
    assert g.try_pin("1.2.3.4", "482913") is None     # locked even with the right PIN
    t[0] += 301
    assert g.ok(g.try_pin("1.2.3.4", "482913"))


def test_open_host_needs_remote_access():
    with pytest.raises(ValueError):
        validate(Settings(host="0.0.0.0"))
    validate(Settings(host="0.0.0.0", remote_access="lan"))


def phone(app, ip="192.168.1.20"):
    return TestClient(app, base_url="http://192.168.1.5:8765", client=(ip, 50000), follow_redirects=False)


def test_phone_on_wifi_needs_the_pin(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTOTRADE_PIN", "482913")
    app = create_app(Settings(sideways_rule="off", log_dir=str(tmp_path), host="0.0.0.0", remote_access="lan"), sim=True)
    c = phone(app)
    r = c.get("/chain")
    assert r.status_code == 303 and r.headers["location"].startswith("/pin")
    assert c.get("/api/state").status_code == 401
    assert c.post("/pin", data={"pin": "111111", "next": "/chain"}).status_code == 403
    r = c.post("/pin", data={"pin": "482913", "next": "/chain"})
    assert r.status_code == 303 and r.headers["location"] == "/chain"
    assert c.get("/chain").status_code == 200 and c.get("/api/state").json()["mode"] == "PRACTICE"
    assert c.get("/login").status_code == 403                 # Kite login stays on the laptop
    # a device off the home network, or remote access off, gets nothing
    assert phone(app, "8.8.8.8").get("/pin").status_code == 403


def test_no_pin_means_no_remote_access(tmp_path, monkeypatch):
    monkeypatch.delenv("AUTOTRADE_PIN", raising=False)
    app = create_app(Settings(sideways_rule="off", log_dir=str(tmp_path), host="0.0.0.0", remote_access="lan"), sim=True)
    assert phone(app).get("/chain").status_code == 403
    app2 = create_app(Settings(sideways_rule="off", log_dir=str(tmp_path)), sim=True)
    assert phone(app2).get("/chain").status_code == 403       # default: laptop only
