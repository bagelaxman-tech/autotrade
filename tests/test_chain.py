import time

from fastapi.testclient import TestClient

from autotrade.app import create_app
from autotrade.config import Settings
from autotrade.greeks import bs_price, greeks, implied_vol


def test_implied_vol_round_trip_and_greeks():
    p = bs_price(24000, 24100, 3 / 252, 0.14, "CE")
    assert abs(implied_vol(p, 24000, 24100, 3 / 252, "CE") - 0.14) < 1e-4
    g = greeks(24000, 24000, 3 / 252, 0.14, "PE")
    assert -0.6 < g["delta"] < -0.4 and g["theta"] < 0 and g["gamma"] > 0 and g["vega"] > 0


def client(tmp_path):
    app = create_app(Settings(log_dir=str(tmp_path)), sim=True)
    time.sleep(1.2)   # let the simulated market tick (OI change, volume)
    return app, TestClient(app, base_url="http://127.0.0.1")


def test_chain_layout_and_data(tmp_path):
    app, c = client(tmp_path)
    assert "CALLS" in c.get("/chain").text
    d = c.get("/api/chain?strikes=10").json()
    assert d["logged_in"] and len(d["rows"]) == 21 and len(d["expiries"]) >= 2
    atm = [r for r in d["rows"] if r["atm"]]
    assert len(atm) == 1
    ce = atm[0]["CE"]
    for k in ("ltp", "chg_pct", "oi", "oi_chg", "volume", "iv", "delta", "theta", "gamma", "vega", "bid", "ask"):
        assert ce[k] is not None, k
    assert 0.3 < ce["delta"] < 0.7 and 5 < ce["iv"] < 40
    assert d["pcr"] > 0
    # a later expiry has prices too
    d2 = c.get(f"/api/chain?expiry={d['expiries'][1]}").json()
    assert d2["expiry"] == d["expiries"][1] and d2["rows"][10]["PE"]["ltp"]


def test_tap_any_strike_with_same_checks(tmp_path):
    app, c = client(tmp_path)
    app.state.st.engine.broker.slippage = None   # fills at the quote, so the order can't be left resting
    h = {"X-Autotrade-Token": app.state.st.token}
    d = c.get("/api/chain?strikes=10").json()
    otm_pe = d["rows"][2]["PE"]["token"]
    assert c.post(f"/api/chain/tap/buy/{otm_pe}/PE").status_code == 403          # needs the page token
    r = c.post(f"/api/chain/tap/buy/{otm_pe}/CE", headers=h).json()              # wrong column type
    assert not r["ok"] and "is PE" in r["error"]
    r = c.post(f"/api/chain/tap/buy/{otm_pe}/PE", headers=h).json()
    assert r["ok"], r
    # find the row by token: the chain re-centres if Nifty crosses a strike meanwhile
    rows = c.get("/api/chain?strikes=10").json()["rows"]
    held = [r["PE"]["held_lots"] for r in rows if r["PE"] and r["PE"]["token"] == otm_pe]
    assert held == [1]
    other = d["rows"][3]["PE"]["token"]
    r = c.post(f"/api/chain/tap/sell/{other}/PE", headers=h).json()
    assert not r["ok"] and "don't hold" in r["error"]
    time.sleep(0.8)   # past the double-tap guard
    r = c.post(f"/api/chain/tap/sell/{otm_pe}/PE", headers=h).json()
    assert r["ok"], r
