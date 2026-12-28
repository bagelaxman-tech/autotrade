"""LIVE broker against a fake Kite: nothing here talks to the network."""
import dataclasses
from datetime import datetime

from fastapi.testclient import TestClient

from autotrade.app import create_app
from autotrade.broker import KiteBroker
from autotrade.config import Settings
from autotrade.engine import Engine
from autotrade.market_calendar import IST

from tests.test_engine import TUE, make, quote


class PermissionException(Exception):
    pass


class FakeKite:
    def __init__(self):
        self.placed, self.book, self.cancelled, self.modified = [], {}, [], []
        self.fail = None
        self.n = 0

    def place_order(self, **p):
        if self.fail:
            raise self.fail
        self.n += 1
        oid = f"2512{self.n:04d}"
        self.placed.append(p)
        self.book[oid] = {"order_id": oid, "status": "OPEN", "filled_quantity": 0, "average_price": 0,
                          "status_message": None}
        return oid

    def orders(self):
        return list(self.book.values())

    def fill(self, oid, qty, avg, status="COMPLETE"):
        self.book[oid].update(filled_quantity=qty, average_price=avg, status=status)

    def modify_order(self, variety, order_id, price):
        self.modified.append((order_id, price))

    def cancel_order(self, variety, order_id):
        self.cancelled.append(order_id)


class Mono:
    t = 0.0

    def __call__(self):
        self.t += 1.0
        return self.t


def live_engine(tmp_path, kite):
    eng, q, chain = make(tmp_path)
    s = dataclasses.replace(eng.s, dry_run=False)
    live = Engine(s, chain, q, KiteBroker(kite, s.product, clock=Mono()), clock=eng.clock)
    return live, q, chain


def test_ip_rejection_is_plain_and_places_nothing(tmp_path):
    kite = FakeKite()
    kite.fail = PermissionException("No IPs configured for this app. Add allowed IPs on the Kite developer console.")
    eng, q, chain = live_engine(tmp_path, kite)
    quote(q, chain.atm(TUE, 24010, "CE"), 100.0)
    r = eng.tap("BUY", "CE")
    assert not r["ok"] and "IP isn't registered" in r["error"] and not eng.positions


def test_live_buy_fills_from_kite_order_book(tmp_path):
    kite = FakeKite()
    eng, q, chain = live_engine(tmp_path, kite)
    ce = chain.atm(TUE, 24010, "CE")
    quote(q, ce, 100.0)
    r = eng.tap("BUY", "CE")
    assert r["ok"] and r["status"] == "OPEN" and not eng.positions
    p = kite.placed[0]
    assert (p["variety"], p["order_type"], p["exchange"], p["transaction_type"], p["quantity"]) == \
        ("regular", "LIMIT", "NFO", "BUY", 65)
    kite.fill(r["order_id"], 65, 100.55)
    eng.monitor()
    pos = eng.positions[ce.token]
    assert pos.avg_price == 100.55 and pos.stop and pos.target and eng.orders_executed == 1
    assert "[LIVE]" in " ".join(e["msg"] for e in eng.events)
    assert eng.day_path.name.startswith("day-state-live-")


def test_fill_that_races_a_cancel_is_still_counted(tmp_path):
    kite = FakeKite()
    eng, q, chain = live_engine(tmp_path, kite)
    ce = chain.atm(TUE, 24010, "CE")
    quote(q, ce, 100.0)
    oid = eng.tap("BUY", "CE")["order_id"]
    assert eng.cancel_order(oid)["ok"] and oid in kite.cancelled
    assert oid not in eng.broker.open_orders          # not counted as pending any more...
    kite.fill(oid, 65, 100.5)                         # ...but it filled before the cancel landed
    eng.monitor()
    assert ce.token in eng.positions


def test_rejected_after_acceptance_is_reported(tmp_path):
    kite = FakeKite()
    eng, q, chain = live_engine(tmp_path, kite)
    quote(q, chain.atm(TUE, 24010, "CE"), 100.0)
    oid = eng.tap("BUY", "CE")["order_id"]
    kite.book[oid].update(status="REJECTED", status_message="Insufficient funds. Required margin is 6537.50")
    eng.monitor()
    assert not eng.positions and not eng.broker.open_orders
    assert any(e["level"] == "refused" and "funds" in e["msg"] for e in eng.events)


def test_adopts_positions_already_in_kite(tmp_path):
    eng, q, chain = live_engine(tmp_path, FakeKite())
    ce, pe = chain.atm(TUE, 24010, "CE"), chain.atm(TUE, 24010, "PE")
    notes = eng.adopt_positions([
        {"exchange": "NFO", "instrument_token": ce.token, "tradingsymbol": ce.tradingsymbol, "quantity": 130,
         "buy_price": 120.0},
        {"exchange": "NFO", "instrument_token": pe.token, "tradingsymbol": pe.tradingsymbol, "quantity": -65},
    ])
    assert eng.positions[ce.token].qty == 130 and eng.positions[ce.token].stop == 108.0
    assert pe.token not in eng.positions and any("short" in n for n in notes)


def test_live_switch_needs_real_kite_login(tmp_path):
    app = create_app(Settings(sideways_rule="off", log_dir=str(tmp_path)), sim=True)
    c = TestClient(app, base_url="http://127.0.0.1")
    tok = app.state.st.token
    r = c.post("/api/mode/live?confirm=LIVE", headers={"X-Autotrade-Token": tok}).json()
    assert not r["ok"] and "real Kite login" in r["error"]
    assert c.get("/api/state").json()["mode"] == "PRACTICE"


def test_live_switch_flow_with_fake_kite(tmp_path):
    from autotrade.market import make_sim_chain
    app = create_app(Settings(sideways_rule="off", log_dir=str(tmp_path)), sim=False)
    st = app.state.st
    kite = FakeKite()
    kite.access_token = "x"
    kite.positions = lambda: {"net": []}
    st.kite = kite
    st.start_engine(make_sim_chain(datetime.now(IST).date()))
    c = TestClient(app, base_url="http://127.0.0.1")
    h = {"X-Autotrade-Token": st.token}
    assert not c.post("/api/mode/live?confirm=live", headers=h).json()["ok"]       # must type LIVE exactly
    r = c.post("/api/mode/live?confirm=LIVE", headers=h).json()
    assert r["ok"] and c.get("/api/state").json()["mode"] == "LIVE"
    assert not st.engine.s.dry_run and st.practice_engine.s.dry_run
    assert c.post("/api/mode/practice", headers=h).json()["ok"]
    assert c.get("/api/state").json()["mode"] == "PRACTICE"
