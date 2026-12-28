"""Range rule: buy near one price, sell at another, repeat. PRACTICE only."""
from datetime import datetime, timedelta

import pytest

from autotrade.market_calendar import IST

from tests.test_engine import TUE, make, quote
from tests.test_live import FakeKite, live_engine
from tests.test_rules import SAW, Bars


@pytest.fixture
def rig(tmp_path):
    eng, q, chain = make(tmp_path, spot=24000.0, max_loss_per_trade=2000, max_trades_per_day=8, max_losses_in_row=3,
                         loss_break_min=15)
    now = {"t": 1000.0}
    eng.mono = lambda: now["t"]
    ce = chain.atm(TUE, 24000, "CE")

    def at(ltp):
        quote(q, ce, ltp)
        eng.monitor()
        now["t"] += 6
    return eng, q, ce, at


def go(eng, qty=195, **kw):
    return eng.range.start(24000, "CE", 88.0, 95.0, qty, kw.get("sideways", False))


def test_buys_near_88_sells_at_95_and_repeats(rig):
    eng, q, ce, at = rig
    at(92)
    assert go(eng)["ok"]
    for _ in range(2):
        at(91)
        assert not eng.positions
        at(87.4)                              # offer 87.90
        assert eng.positions[ce.token].qty == 195 and eng.positions[ce.token].avg_price <= 88.0
        at(90)
        assert eng.positions[ce.token].target == 95.0 and eng.positions[ce.token].stop == pytest.approx(79.1)
        at(95.5)
        at(95.5)
        assert not eng.positions
    assert eng.range.on and eng.range.rounds == 2 and eng.realized > 0
    assert [t["reason"] for t in eng.trades] == ["target", "target"]


def test_stop_loss_ends_the_rule(rig):
    eng, q, ce, at = rig
    go(eng)
    at(87.4)
    at(87.4)
    at(78)
    at(87.4)
    assert not eng.range.on and "stop-loss" in eng.range.status and not eng.positions


def test_does_not_buy_when_the_price_has_fallen_through(rig):
    eng, q, ce, at = rig
    go(eng)
    at(82)
    assert not eng.positions and eng.range.on


def test_4615_is_refused_with_the_reason_not_resized(rig):
    eng, *_ = rig
    r = go(eng, 4615)
    assert not r["ok"] and "71 lots would lose about" in r["error"] and "most you can buy here now is 3 lots" in r["error"]
    assert not eng.range.on
    assert "multiple of 65" in go(eng, 100)["error"]


@pytest.mark.parametrize("allow", [False, True])
def test_sideways_needs_an_explicit_choice(rig, allow):
    eng, q, ce, at = rig
    eng.s.sideways_rule, eng.candles = "block", Bars(SAW)
    go(eng, sideways=allow)
    at(87.4)
    assert bool(eng.positions) is allow
    assert allow or "sideways" in eng.range.status


def test_turns_off_with_kill_switch_close_all_and_daily_limits(rig):
    eng, q, ce, at = rig
    for act in (eng.kill_switch, eng.close_all):
        assert go(eng)["ok"]
        act()
        assert not eng.range.on
    go(eng)
    eng.rules.opened = 8
    at(87.4)
    assert not eng.range.on and not eng.positions


def test_turns_off_at_the_expiry_cutoff(rig):
    eng, q, ce, at = rig
    go(eng)
    eng.clock.dt = datetime(2026, 12, 22, 15, 1, tzinfo=IST)
    at(87.4)
    assert not eng.range.on and not eng.positions


def test_waits_out_the_break_after_a_loss(rig):
    eng, q, ce, at = rig
    go(eng)
    eng.rules.on_closed(-1, eng.clock())
    at(87.4)
    assert not eng.positions and "break" in eng.range.status
    eng.clock.dt += timedelta(minutes=16)
    at(87.4)
    assert eng.positions


def test_never_runs_live(tmp_path):
    kite = FakeKite()
    eng, q, chain = live_engine(tmp_path, kite)
    r = eng.range.start(24000, "CE", 88.0, 95.0, 65, True)
    assert not r["ok"] and "PRACTICE only" in r["error"]
    eng.monitor()
    assert kite.placed == []
