"""Auto breakout: one trade a day out of Nifty's first-hour range. PRACTICE only."""
import csv
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from autotrade.app import create_app
from autotrade.broker import DryRunBroker
from autotrade.candles import Candles
from autotrade.config import Settings, validate
from autotrade.engine import Engine
from autotrade.market_calendar import IST

from tests.test_engine import TUE, make, quote
from tests.test_live import FakeKite, live_engine

T0 = datetime(2026, 12, 21, 9, 15, tzinfo=IST)
RULES = dict(max_loss_per_trade=2000, max_trades_per_day=8, max_losses_in_row=3, loss_break_min=15)


class Rig:
    """Monday 21 Dec, driven by hand. The first hour runs between 23,950 and 24,050."""

    def __init__(self, tmp_path, first_hour=True, **kw):
        self.eng, self.q, self.chain = make(tmp_path, at=T0, spot=24000.0, **{**RULES, **kw})
        self.eng.candles = Candles()
        self.wire(self.eng)
        if first_hour:
            self.eng.candles.backfill([((T0 + timedelta(minutes=i)).timestamp(), 24000, 24050, 23950, 24000)
                                       for i in range(60)])

    def wire(self, eng):
        self.eng = eng
        eng.wall = eng.mono = lambda: eng.clock().timestamp()

    def restart(self):
        old = self.eng
        new = Engine(old.s, self.chain, self.q, DryRunBroker(self.q), clock=old.clock)
        new.candles = old.candles
        self.wire(new)

    def at(self, hhmm, spot=24000.0, premium=100.0, ticks=2):
        """Move the clock; every option is quoted at `premium`."""
        h, m = map(int, hhmm.split(":"))
        self.eng.clock.dt = self.eng.clock.dt.replace(hour=h, minute=m, second=0)
        for _ in range(ticks):
            self.eng.clock.dt += timedelta(seconds=1)
            ts = self.eng.wall()
            self.q.update(self.eng.s.index_token, spot, None, None, ts)
            for c in self.chain.contracts:
                if abs(c.strike - spot) < 300:
                    self.q.update(c.token, premium, premium - 0.5, premium + 0.5, ts)
            self.eng.candles.add(ts, spot)
            self.eng.monitor()

    def open(self):
        return list(self.eng.positions.values())


@pytest.fixture
def rig(tmp_path):
    r = Rig(tmp_path)
    assert r.eng.auto.start()["ok"]
    return r


@pytest.mark.parametrize("spot,opt", [(24060, "CE"), (23940, "PE")])
def test_buys_one_lot_when_nifty_leaves_the_first_hour_range(rig, spot, opt):
    rig.at("10:14", 24040)                    # still inside the first hour: only watching
    assert not rig.open()
    rig.at("10:16", 24000)
    assert not rig.open() and "Waiting for Nifty to leave" in rig.eng.auto.status
    rig.at("10:17", spot)
    p, = rig.open()
    assert (p.contract.option_type, p.qty, p.contract.expiry) == (opt, 65, TUE)
    assert p.stop == pytest.approx(p.avg_price - 28) and p.target is None and p.trail_pct is None


def test_stop_ends_the_day_and_is_recorded_with_charges(rig, tmp_path):
    rig.at("10:16")
    rig.at("10:17", 24060)
    rig.at("11:00", 24000, premium=70)
    assert not rig.open()
    rig.at("11:30", 24100)                    # a second breakout: no second trade
    assert not rig.open() and len(rig.eng.auto.rows) == 1
    row = rig.eng.auto.rows[0]
    assert row["exit_reason"] == "stop-loss" and row["net"] == pytest.approx(row["before_charges"] - row["charges"])
    assert row["charges"] > 47 and row["net"] < -1820
    with (tmp_path / "auto-breakout.csv").open(encoding="utf-8-sig") as f:
        saved, = csv.DictReader(f)
    assert float(saved["net"]) == row["net"] and saved["contract"] == row["contract"]
    assert rig.eng.auto.summary()["trades"] == 1


def test_sells_at_1515(rig):
    rig.at("10:16")
    rig.at("10:17", 24060)
    rig.at("15:14", 24200, premium=180)
    assert rig.open()
    rig.at("15:15", 24200, premium=180)
    assert not rig.open()
    assert rig.eng.auto.rows[0]["exit_reason"] == "time exit" and rig.eng.auto.rows[0]["net"] > 4900


def test_quiet_day_is_recorded_too(rig):
    rig.at("10:16")
    rig.at("15:00")
    assert "stayed inside" in rig.eng.auto.rows[0]["note"] and rig.eng.auto.summary()["trades"] == 0


def test_does_not_chase_a_breakout_it_missed(rig):
    rig.at("11:00", 24060)                    # first look of the day, already outside
    assert not rig.open() and "not watching" in rig.eng.auto.rows[0]["note"]


def test_needs_the_first_hour(tmp_path):
    r = Rig(tmp_path, first_hour=False)
    r.eng.auto.start()
    r.at("10:16", 24060)
    assert not r.open() and "Can't trade yet" in r.eng.auto.status


def test_restart_keeps_the_open_trade_and_the_record(rig):
    rig.at("10:16")
    rig.at("10:17", 24060)
    rig.restart()
    assert rig.eng.auto.on
    rig.at("12:00", 24060)
    p, = rig.open()
    assert p.stop == pytest.approx(p.avg_price - 28)
    rig.at("15:15", 24060)
    rig.restart()
    rig.at("15:16", 24060)
    assert len(rig.eng.auto.rows) == 1 and not rig.open()


def test_loss_rules_block_it(rig):
    rig.eng.rules.opened = 8
    rig.at("10:16")
    rig.at("10:17", 24060)
    assert not rig.open()
    rig.at("10:20", 24060)
    assert "trades today" in rig.eng.auto.rows[0]["note"]


def test_kill_switch_turns_it_off_and_close_all_ends_the_day(rig):
    rig.at("10:16")
    rig.eng.close_all()
    rig.at("10:17", 24060)
    assert not rig.open() and rig.eng.auto.on
    rig.eng.kill_switch()
    assert not rig.eng.auto.on


def test_size_must_fit_the_per_trade_limit(tmp_path):
    r = Rig(tmp_path, auto_lots=2).eng.auto.start()
    assert not r["ok"] and "₹3,640" in r["error"]
    with pytest.raises(ValueError):
        validate(Settings(auto_stop_points=0))


def test_an_error_turns_it_off_but_stops_still_work(rig):
    ce = rig.chain.atm(TUE, 24000, "CE")
    rig.at("10:16")
    assert rig.eng.tap("BUY", "CE")["ok"]
    rig.eng.auto.step = lambda: 1 / 0
    rig.at("10:18", premium=60)
    assert not rig.eng.auto.on and ce.token not in rig.eng.positions


def test_never_runs_live(tmp_path):
    kite = FakeKite()
    practice = Rig(tmp_path)
    practice.eng.auto.start()                 # saved as on, in the same log folder
    eng, q, chain = live_engine(tmp_path, kite)
    assert not eng.auto.on
    r = eng.auto.start()
    assert not r["ok"] and "PRACTICE only" in r["error"]
    eng.auto.on = True                        # even if something forced it on
    eng.clock.dt = T0.replace(hour=10, minute=17)
    quote(q, chain.atm(TUE, 24010, "CE"), 100.0)
    eng.monitor()
    assert kite.placed == [] and eng.auto.trade is None


def test_api_needs_the_page_token_and_sim_keeps_its_own_record(tmp_path):
    app = create_app(Settings(log_dir=str(tmp_path)), sim=True)
    c = TestClient(app, base_url="http://127.0.0.1")
    assert c.post("/api/auto/start").status_code == 403
    h = {"X-Autotrade-Token": app.state.st.token}
    assert c.post("/api/auto/start", headers=h).json()["ok"]
    a = c.get("/api/state").json()["auto"]
    assert a["on"] and a["file"] == "auto-breakout-sim.csv"
    assert c.post("/api/auto/stop", headers=h).json()["ok"]
    assert not c.get("/api/state").json()["auto"]["on"]
