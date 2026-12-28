import json
import time
from datetime import date, datetime, timedelta

import pytest

from autotrade.broker import DryRunBroker
from autotrade.config import Settings, validate
from autotrade.engine import Engine
from autotrade.instruments import ContractTypeMismatch, OptionChain, verify_type
from autotrade.market import QuoteStore, make_sim_chain
from autotrade.market_calendar import IST, MarketCalendar
from autotrade.pricing import PriceRejected, limit_price

MON = date(2026, 12, 21)   # a Monday; expiry Tue 22 Dec
TUE = date(2026, 12, 22)


class Clock:
    def __init__(self, dt):
        self.dt = dt

    def __call__(self):
        return self.dt


def make(tmp_path, at=datetime(2026, 12, 21, 10, 0, tzinfo=IST), spot=24010.0, **overrides):
    # These tests are about the engine; the loss rules have their own in test_rules.py.
    off = dict(max_loss_per_trade=0, max_trades_per_day=0, loss_break_min=0, max_losses_in_row=0, sideways_rule="off")
    s = Settings(log_dir=str(tmp_path), holidays=[date(2026, 12, 25), date(2027, 1, 26)], **{**off, **overrides})
    validate(s)
    chain = OptionChain(make_sim_chain(MON, spot=24000))
    q = QuoteStore()
    q.update(s.index_token, spot, None, None)
    eng = Engine(s, chain, q, DryRunBroker(q), clock=Clock(at))
    return eng, q, chain


def quote(q, c, ltp, spread=0.5):
    q.update(c.token, ltp, ltp - spread, ltp + spread)


def test_atm_and_expiry(tmp_path):
    eng, q, chain = make(tmp_path)
    assert eng.expiry() == TUE
    assert chain.atm_strike(TUE, 24010) == 24000
    assert chain.atm_strike(TUE, 24030) == 24050
    assert chain.atm(TUE, 24010, "PE").option_type == "PE"
    assert chain.lot_size(TUE) == 65
    # after expiry passes it moves on by itself
    assert chain.current_expiry(TUE + timedelta(days=1)) == date(2026, 12, 29)


def test_contract_type_check():
    chain = OptionChain(make_sim_chain(MON))
    ce = chain.atm(TUE, 24000, "CE")
    with pytest.raises(ContractTypeMismatch):
        verify_type(ce, "PE")


def test_limit_pricing_and_band():
    assert limit_price("BUY", 99.5, 100.0, 100.0, 0.05, 1, 3) == 100.05
    assert limit_price("SELL", 99.5, 100.0, 100.0, 0.05, 1, 3) == 99.45
    with pytest.raises(PriceRejected):
        limit_price("BUY", 90, 104, 100, 0.05, 1, 3)  # 4.05% above last
    with pytest.raises(PriceRejected):
        limit_price("BUY", 99, None, 100, 0.05, 1, 3)


def test_buy_ce_dry_run_logs_and_fills(tmp_path):
    eng, q, chain = make(tmp_path)
    ce = chain.atm(TUE, 24010, "CE")
    quote(q, ce, 120.0)
    r = eng.tap("BUY", "CE")
    assert r["ok"], r
    o = r["order"]
    assert o.order_id.startswith("DRY-")
    assert o.params == {"variety": "regular", "exchange": "NFO", "tradingsymbol": ce.tradingsymbol,
                        "transaction_type": "BUY", "quantity": 65, "product": "MIS",
                        "order_type": "LIMIT", "price": 120.55, "validity": "DAY"}
    assert eng.positions[ce.token].qty == 65
    assert eng.positions[ce.token].avg_price == 120.5
    kinds = [json.loads(l)["kind"] for l in eng.log_path.read_text().splitlines()]
    assert "order" in kinds and "fill" in kinds
    assert any("Bought 1 lot NIFTY 24000 CALL, expiry 22 Dec, at ₹120.50" in e["msg"] for e in eng.events)


def test_buy_pe_uses_put(tmp_path):
    eng, q, chain = make(tmp_path)
    pe = chain.atm(TUE, 24010, "PE")
    quote(q, pe, 100.0)
    r = eng.tap("BUY", "PE")
    assert r["ok"] and r["order"].contract.option_type == "PE"


def test_sell_closes_and_never_shorts(tmp_path):
    eng, q, chain = make(tmp_path)
    r = eng.tap("SELL", "CE")
    assert not r["ok"] and "never sells short" in r["error"]
    ce = chain.atm(TUE, 24010, "CE")
    quote(q, ce, 120.0)
    eng.tap("BUY", "CE")
    quote(q, ce, 130.0)
    eng.risk._last_tap.clear(); eng.risk._recent.clear()
    r = eng.tap("SELL", "CE")
    assert r["ok"] and not eng.positions
    assert eng.realized == pytest.approx((129.5 - 120.5) * 65)


def test_max_lots_and_positions(tmp_path):
    with pytest.raises(ValueError):
        validate(Settings(lots_per_tap=2, max_lots_per_order=1))
    eng, q, chain = make(tmp_path, max_open_positions=1)
    ce, pe = chain.atm(TUE, 24010, "CE"), chain.atm(TUE, 24010, "PE")
    quote(q, ce, 120.0); quote(q, pe, 100.0)
    assert eng.tap("BUY", "CE")["ok"]
    r = eng.tap("BUY", "PE")
    assert not r["ok"] and "open positions" in r["error"]


def test_double_tap_and_rate(tmp_path):
    eng, q, chain = make(tmp_path, max_open_positions=5)
    ce = chain.atm(TUE, 24010, "CE")
    quote(q, ce, 120.0)
    assert eng.tap("BUY", "CE")["ok"]
    r = eng.tap("BUY", "CE")
    assert not r["ok"] and "double-tap" in r["error"]


def test_stale_prices_refused(tmp_path):
    eng, q, chain = make(tmp_path)
    ce = chain.atm(TUE, 24010, "CE")
    q.update(ce.token, 120, 119.5, 120.5, ts=time.time() - 5)
    r = eng.tap("BUY", "CE")
    assert not r["ok"] and "old" in r["error"]


def test_market_closed_and_holiday(tmp_path):
    eng, q, chain = make(tmp_path, at=datetime(2026, 12, 25, 10, 0, tzinfo=IST))
    ce = chain.atm(TUE, 24010, "CE")
    quote(q, ce, 120.0)
    # 25 Dec is a holiday; contracts for 22 Dec have expired so pick 29 Dec chain
    r = eng.tap("BUY", "CE")
    assert not r["ok"] and "Market is closed today. Next trading day: Mon 28 Dec" in r["error"]
    eng2, q2, chain2 = make(tmp_path, at=datetime(2026, 12, 21, 8, 0, tzinfo=IST))
    quote(q2, chain2.atm(TUE, 24010, "CE"), 120.0)
    assert "closed right now" in eng2.tap("BUY", "CE")["error"]


def test_expiry_day_cutoff(tmp_path):
    eng, q, chain = make(tmp_path, at=datetime(2026, 12, 22, 15, 5, tzinfo=IST))
    quote(q, chain.atm(TUE, 24010, "CE"), 120.0)
    r = eng.tap("BUY", "CE")
    assert not r["ok"] and "Expiry day" in r["error"]
    assert any("Expiry day" in b for b in eng.state()["banners"])


def test_calendar_days_left_and_holiday_warning():
    cal = MarketCalendar(Settings(holidays=[date(2026, 12, 25)]))
    assert cal.trading_days_left(MON, TUE) == 1
    assert "2027" in cal.holiday_list_warning(date(2026, 12, 19))
    assert cal.next_trading_day(date(2026, 12, 24)) == date(2026, 12, 28)


def test_stop_loss_and_target(tmp_path):
    eng, q, chain = make(tmp_path, stop_loss_points=10, target_points=20, max_open_positions=5)
    ce = chain.atm(TUE, 24010, "CE")
    quote(q, ce, 120.0)
    eng.tap("BUY", "CE")
    p = eng.positions[ce.token]
    assert (p.stop, p.target) == (110.5, 140.5)
    quote(q, ce, 110.0)          # bid 109.5 <= stop
    eng.monitor()
    assert not eng.positions
    assert eng.realized < 0


def test_stop_loss_can_be_turned_off(tmp_path):
    eng, q, chain = make(tmp_path, stop_loss_points=None, target_points=None, stop_loss_pct=None, target_pct=None, trail_pct=None)
    ce = chain.atm(TUE, 24010, "CE")
    quote(q, ce, 120.0)
    eng.tap("BUY", "CE")
    assert eng.positions[ce.token].stop is None
    assert any("No stop-loss set" in b for b in eng.state()["banners"])


def _lose(eng, q, chain, loss_per_unit, opt="CE"):
    c = chain.atm(TUE, 24010, opt)
    quote(q, c, 500.0)
    assert eng.tap("BUY", opt)["ok"]
    quote(q, c, 500.0 - loss_per_unit)
    eng.monitor()
    return c


def test_daily_loss_limit_blocks_new_entries(tmp_path):
    # small limits so one 65-unit position can trip them
    eng, q, chain = make(tmp_path, capital=10_000, daily_loss_limit=1_000, daily_loss_action="block",
                         warn_levels=[2_000, 3_000], auto_squareoff_loss=8_000, max_open_positions=5,
                         stop_loss_points=None, target_points=None, stop_loss_pct=None, target_pct=None, trail_pct=None)
    _lose(eng, q, chain, 20)    # (500.5 - 479.5) * 65 = 1365 loss
    assert eng.risk.entries_blocked_reason
    pe = chain.atm(TUE, 24010, "PE")
    quote(q, pe, 100.0)
    r = eng.tap("BUY", "PE")
    assert not r["ok"] and "Daily loss limit" in r["error"]
    assert eng.positions  # existing position is kept, only new entries blocked


def test_warnings_and_auto_squareoff(tmp_path):
    eng, q, chain = make(tmp_path, capital=10_000, daily_loss_limit=1_000, daily_loss_action="block",
                         warn_levels=[2_000, 3_000], auto_squareoff_loss=8_000, max_open_positions=5,
                         stop_loss_points=None, target_points=None, stop_loss_pct=None, target_pct=None, trail_pct=None)
    c = _lose(eng, q, chain, 35)   # ~2340 loss -> first warning
    warns = [e for e in eng.events if e["level"] == "warn" and "Warning" in e["msg"]]
    assert len(warns) == 1
    quote(q, c, 370.0)             # ~8515 loss -> auto-sell
    eng.monitor()
    assert eng.risk.halted
    assert not eng.positions       # everything sold
    assert any(e["level"] == "danger" for e in eng.events)
    assert "Auto-sell fired" in eng.tap("BUY", "PE")["error"]
    eng.monitor()                  # warnings fire once only
    assert len([e for e in eng.events if "Warning" in e["msg"]]) == 2


def test_default_limits():
    s = Settings()
    assert s.dry_run is True
    assert (s.capital, s.daily_loss_limit, s.auto_squareoff_loss) == (400_000, 10_000, 320_000)
    assert s.daily_loss_action == "kill"
    assert s.warn_levels == [5_000, 7_500]
    assert (s.stop_loss_pct, s.target_pct, s.trail_pct, s.trail_start_pct) == (10, 20, 10, 10)
    assert (s.profit_lock, s.profit_lock_mode) == (20_000, "day")
    assert s.price_band_pct == 3.0 and s.expected_lot_size == 65
    assert s.max_open_positions is None


def test_live_mode_refused(tmp_path):
    with pytest.raises(RuntimeError):
        make(tmp_path, dry_run=False)


def test_kill_switch(tmp_path):
    eng, q, chain = make(tmp_path, max_open_positions=5)
    ce, pe = chain.atm(TUE, 24010, "CE"), chain.atm(TUE, 24010, "PE")
    quote(q, ce, 120.0); quote(q, pe, 100.0)
    eng.tap("BUY", "CE"); eng.tap("BUY", "PE")
    assert len(eng.positions) == 2
    eng.kill_switch()
    assert not eng.positions


def test_daily_limit_fires_kill_switch_by_default(tmp_path):
    # default ₹10,000 limit with "kill": warnings at 5k / 7.5k, then sell everything and stop
    eng, q, chain = make(tmp_path, max_open_positions=5, stop_loss_points=None, target_points=None, stop_loss_pct=None, target_pct=None, trail_pct=None)
    ce, pe = chain.atm(TUE, 24010, "CE"), chain.atm(TUE, 24010, "PE")
    quote(q, ce, 300.0); quote(q, pe, 300.0)
    assert eng.tap("BUY", "CE")["ok"] and eng.tap("BUY", "PE")["ok"]
    quote(q, ce, 250.0); quote(q, pe, 250.0)   # (300.5-249.5)*65*2 = ₹6,630
    eng.monitor()
    assert len([e for e in eng.events if "Warning" in e["msg"]]) == 1 and eng.positions
    quote(q, ce, 220.0); quote(q, pe, 220.0)   # ₹10,530
    eng.monitor()
    assert eng.risk.halted and not eng.positions
    assert eng.realized < -10_000
    r = eng.tap("BUY", "CE")
    assert not r["ok"] and "Kill switch fired" in r["error"]
    assert any("kill switch" in e["msg"] for e in eng.events if e["level"] == "order")


def test_profit_lock_day(tmp_path):
    eng, q, chain = make(tmp_path, max_open_positions=5, stop_loss_points=None, target_points=None, stop_loss_pct=None, target_pct=None, trail_pct=None,
                         profit_lock=1_000)
    ce = chain.atm(TUE, 24010, "CE")
    quote(q, ce, 120.0)
    eng.tap("BUY", "CE")
    quote(q, ce, 140.0)              # +19 * 65 = ₹1,235 open, not yet booked
    assert eng.profit_locked is None
    eng.risk._last_tap.clear(); eng.risk._recent.clear()
    assert eng.tap("SELL", "CE")["ok"]
    assert eng.profit_locked and "Profit target reached" in eng.profit_locked
    eng.risk._last_tap.clear(); eng.risk._recent.clear()
    r = eng.tap("BUY", "PE")
    assert not r["ok"] and "Profit target reached" in r["error"]
    assert eng.tap("BUY", "CE")["error"].startswith("Profit target reached")


def test_profit_lock_waits_until_flat(tmp_path):
    eng, q, chain = make(tmp_path, max_open_positions=5, stop_loss_points=None, target_points=None, stop_loss_pct=None, target_pct=None, trail_pct=None,
                         profit_lock=1_000)
    ce, pe = chain.atm(TUE, 24010, "CE"), chain.atm(TUE, 24010, "PE")
    quote(q, ce, 120.0); quote(q, pe, 100.0)
    eng.tap("BUY", "CE"); eng.tap("BUY", "PE")
    quote(q, ce, 140.0)
    eng.risk._last_tap.clear(); eng.risk._recent.clear()
    eng.tap("SELL", "CE")            # ₹1,235 booked but the PUT is still open
    assert eng.profit_locked is None
    eng.risk._last_tap.clear(); eng.risk._recent.clear()
    eng.tap("SELL", "PE")            # flat now: booked 1235 - 65 = ₹1,170
    assert eng.profit_locked


def test_profit_lock_trade_mode(tmp_path):
    eng, q, chain = make(tmp_path, max_open_positions=5, stop_loss_points=None, target_points=None, stop_loss_pct=None, target_pct=None, trail_pct=None,
                         profit_lock=1_000, profit_lock_mode="trade")
    ce = chain.atm(TUE, 24010, "CE")
    quote(q, ce, 120.0); eng.tap("BUY", "CE")
    quote(q, ce, 130.0); eng.risk._last_tap.clear(); eng.risk._recent.clear(); eng.tap("SELL", "CE")   # ₹585 trade
    assert eng.profit_locked is None
    eng.risk._last_tap.clear(); eng.risk._recent.clear(); quote(q, ce, 130.0); eng.tap("BUY", "CE")
    quote(q, ce, 150.0); eng.risk._last_tap.clear(); eng.risk._recent.clear(); eng.tap("SELL", "CE")   # ₹1,235 trade
    assert eng.profit_locked and "one trade" in eng.profit_locked


def test_state_has_positions_trades_and_summary(tmp_path):
    eng, q, chain = make(tmp_path, max_open_positions=5)
    ce = chain.atm(TUE, 24010, "CE")
    quote(q, ce, 120.0); eng.tap("BUY", "CE")
    st = eng.state()
    p = st["positions"]["CE"][0]
    assert p["token"] == ce.token and p["option_type"] == "CE"
    quote(q, ce, 130.0); eng.risk._last_tap.clear(); eng.risk._recent.clear()
    eng.tap_contract("SELL", ce.token, "CE")
    st = eng.state()
    assert st["summary"] == {"closed": 1, "wins": 1, "losses": 0, "best": 585.0, "worst": 585.0}
    assert st["trades"][0]["reason"] == "tap" and st["trades"][0]["pnl"] == 585.0


def test_price_band_allows_a_few_ticks_on_cheap_options():
    # ₹3 option: ask + 1 tick is 3.3% above last, but only 2 ticks away
    assert limit_price("BUY", 3.0, 3.05, 3.0, 0.05, 1, 3, 3) == 3.10
    with pytest.raises(PriceRejected):
        limit_price("BUY", 3.0, 3.05, 3.0, 0.05, 1, 3, 0)
    with pytest.raises(PriceRejected):
        limit_price("BUY", 3.0, 3.20, 3.0, 0.05, 1, 3, 3)   # 5 ticks away: still refused


def test_refused_tap_does_not_start_double_tap_timer(tmp_path):
    eng, q, chain = make(tmp_path)
    ce = chain.atm(TUE, 24010, "CE")
    q.update(ce.token, 100.0, 95.0, 110.0)      # thin market: limit 10% away, refused
    assert "guard" in eng.tap("BUY", "CE")["error"]
    quote(q, ce, 100.0)                         # market fills in right away
    assert eng.tap("BUY", "CE")["ok"]


def test_unfilled_buy_is_cancelled(tmp_path):
    eng, q, chain = make(tmp_path)
    clock = {"m": 1000.0}
    eng.mono = lambda: clock["m"]
    ce = chain.atm(TUE, 24010, "CE")
    quote(q, ce, 120.0)
    eng.broker.slippage = lambda o: 5          # offer jumps 5 ticks before the order lands
    r = eng.tap("BUY", "CE")
    assert r["ok"] and r["status"] == "OPEN"
    eng.monitor()
    assert eng.broker.open_orders               # still working
    clock["m"] += 5.1
    eng.monitor()
    assert not eng.broker.open_orders and not eng.positions
    assert any("didn't fill" in e["msg"] for e in eng.events)


def test_no_position_limit_by_default(tmp_path):
    eng, q, chain = make(tmp_path)
    clock = {"m": 0.0}
    eng.mono = lambda: clock["m"]
    for k in (23900, 23950, 24000, 24050, 24100):
        for opt in ("CE", "PE"):
            c = chain._by_key[(TUE, k, opt)]
            quote(q, c, 100.0)
            clock["m"] += 1
            assert eng.tap_contract("BUY", c.token, opt)["ok"]
    clock["m"] += 1
    assert eng.tap_contract("BUY", c.token, "PE")["ok"]       # add to a held strike
    assert len(eng.positions) == 10 and eng.positions[c.token].qty == 130


def test_close_all_by_type(tmp_path):
    eng, q, chain = make(tmp_path)
    clock = {"m": 0.0}
    eng.mono = lambda: clock["m"]
    toks = []
    for k, opt in ((24000, "CE"), (24050, "CE"), (24000, "PE")):
        c = chain._by_key[(TUE, k, opt)]
        quote(q, c, 100.0); clock["m"] += 1
        assert eng.tap_contract("BUY", c.token, opt)["ok"]
    assert eng.close_all("CE") == {"ok": True, "closing": 2}
    assert [p.contract.option_type for p in eng.positions.values()] == ["PE"]
    assert not eng.close_all("CE")["ok"]
    assert eng.close_all(None)["ok"] and not eng.positions
    assert not eng.risk.halted                       # trading still allowed
    clock["m"] += 1
    assert eng.tap("BUY", "CE")["ok"]


def test_price_offset_buttons(tmp_path):
    from autotrade.pricing import offset_limit
    assert offset_limit("BUY", 99.5, 100.5, 100.0, 0.05, 5, 3, 3) == 105.0
    assert offset_limit("BUY", 99.5, 100.5, 100.0, 0.05, -5, 3, 3) == 95.0
    assert offset_limit("SELL", 99.5, 100.5, 100.0, 0.05, -10, 3, 3) == 90.0
    with pytest.raises(PriceRejected):          # buying into a thin book: offer 10% away
        offset_limit("BUY", 99.0, 110.0, 100.0, 0.05, 10, 3, 3)

    eng, q, chain = make(tmp_path)
    clock = {"m": 0.0}
    eng.mono = lambda: clock["m"]
    c = chain._by_key[(TUE, 24000, "PE")]
    quote(q, c, 100.0)
    r = eng.tap_contract("BUY", c.token, "PE", 5)          # +5: fills at the offer
    assert r["ok"] and r["status"] == "COMPLETE" and eng.positions[c.token].avg_price == 100.5
    clock["m"] += 1
    r = eng.tap_contract("BUY", c.token, "PE", -5)         # -5: waits at 95
    assert r["status"] == "OPEN" and r["order"].limit == 95.0 and r["order"].reason == "limit -5"
    clock["m"] += 30
    eng.monitor()
    assert eng.broker.open_orders                          # your limit is not timed out
    quote(q, c, 94.0)                                       # market comes down to it
    eng.monitor()
    assert not eng.broker.open_orders and eng.positions[c.token].qty == 130
    clock["m"] += 1
    r = eng.tap_contract("SELL", c.token, "PE", 10)        # +10: sell waits at 104
    assert r["status"] == "OPEN" and r["order"].limit == 104.0
    clock["m"] += 5
    eng.monitor()
    assert eng.broker.open_orders[r["order_id"]].limit == 104.0   # not re-priced
    assert eng.cancel_order(r["order_id"])["ok"] and not eng.broker.open_orders
    assert not eng.tap_contract("BUY", c.token, "PE", 0)["ok"]


def test_waiting_sell_does_not_block_exits(tmp_path):
    eng, q, chain = make(tmp_path)
    clock = {"m": 0.0}
    eng.mono = lambda: clock["m"]
    c = chain._by_key[(TUE, 24000, "CE")]
    quote(q, c, 100.0)
    assert eng.tap_contract("BUY", c.token, "CE")["ok"]
    clock["m"] += 1
    assert eng.tap_contract("SELL", c.token, "CE", 10)["status"] == "OPEN"
    assert eng.close_all("CE")["ok"] and not eng.positions and not eng.broker.open_orders
    # same for the kill switch and the stop-loss
    clock["m"] += 1; quote(q, c, 100.0)
    eng.tap_contract("BUY", c.token, "CE"); clock["m"] += 1
    eng.tap_contract("SELL", c.token, "CE", 10)
    eng.kill_switch()
    assert not eng.positions and not eng.broker.open_orders
    clock["m"] += 1; quote(q, c, 100.0)
    eng.tap_contract("BUY", c.token, "CE"); clock["m"] += 1
    eng.tap_contract("SELL", c.token, "CE", 10)
    quote(q, c, 80.0)                       # below the 15-point stop
    eng.monitor()
    assert not eng.positions and any(t["reason"] == "stop-loss" for t in eng.trades)


def test_restart_keeps_todays_loss_and_kill_switch(tmp_path):
    eng, q, chain = make(tmp_path, stop_loss_points=None, target_points=None, stop_loss_pct=None, target_pct=None, trail_pct=None)
    ce, pe = chain.atm(TUE, 24010, "CE"), chain.atm(TUE, 24010, "PE")
    quote(q, ce, 300.0); quote(q, pe, 300.0)
    assert eng.tap("BUY", "CE")["ok"] and eng.tap("BUY", "PE")["ok"]
    quote(q, ce, 220.0); quote(q, pe, 220.0)
    eng.monitor()
    assert eng.risk.halted and eng.realized < -10_000
    # the app restarts the same day: totals, trades and the stop carry over
    eng2, q2, chain2 = make(tmp_path)
    assert eng2.realized == round(eng.realized, 2) and len(eng2.trades) == 2 and eng2.risk.halted
    quote(q2, chain2.atm(TUE, 24010, "CE"), 300.0)
    assert not eng2.tap("BUY", "CE")["ok"]
    assert any("Restored today's totals" in e["msg"] for e in eng2.events)
    # the next day starts fresh
    eng3, _, _ = make(tmp_path, at=datetime(2026, 12, 22, 10, 0, tzinfo=IST))
    assert eng3.realized == 0 and not eng3.risk.halted


def test_percent_stop_target_and_trailing(tmp_path):
    eng, q, chain = make(tmp_path, stop_loss_pct=5, target_pct=15, trail_pct=5, trail_start_pct=5)
    ce = chain.atm(TUE, 24010, "CE")
    quote(q, ce, 100.0)
    assert eng.tap("BUY", "CE")["ok"]
    p = eng.positions[ce.token]
    assert p.stop == pytest.approx(p.avg_price * 0.95, abs=0.05) and p.target == pytest.approx(p.avg_price * 1.15, abs=0.05)
    quote(q, ce, 110.0); eng.monitor()       # up ~9.5%: trailing starts, stop moves above entry
    assert p.trailing and p.stop > p.avg_price
    raised = p.stop
    quote(q, ce, 107.0); eng.monitor()       # dips but above the stop: still held, stop never lowered
    assert ce.token in eng.positions and p.stop == raised
    quote(q, ce, 103.0); eng.monitor()       # falls through the trailing stop
    assert ce.token not in eng.positions
    t = eng.trades[-1]
    assert t["reason"] == "trailing stop" and t["pnl"] > 0 and t["charges"] > 40 and t["net"] < t["pnl"]


def test_charges_and_edit_exits(tmp_path):
    eng, q, chain = make(tmp_path)
    ce = chain.atm(TUE, 24010, "CE")
    quote(q, ce, 200.0)
    assert eng.tap("BUY", "CE")["ok"]
    assert eng.orders_executed == 1 and 20 < eng.charges < 30          # ₹20 + GST + fees, no STT on a buy
    assert not eng.set_exits(ce.token, 250.0, None, None)["ok"]          # stop above the bid is refused
    r = eng.set_exits(ce.token, 180.0, 260.0, 0)
    assert r["ok"] and r["stop"] == 180.0 and r["target"] == 260.0 and r["trail_pct"] is None
    eng.risk._last_tap.clear(); eng.risk._recent.clear()
    assert eng.tap("SELL", "CE")["ok"]
    assert eng.orders_executed == 2
    sell_fee = eng.order_charges("SELL", 65, eng.trades[-1]["exit"])
    assert sell_fee > eng.order_charges("BUY", 65, eng.trades[-1]["exit"])   # STT is on the sell side
    assert eng.state()["net_realized"] == round(eng.realized - eng.charges, 2)


def test_nrml_default_and_practice_positions_carry_over(tmp_path):
    eng, q, chain = make(tmp_path)
    assert eng.s.product == "NRML" and eng.broker.product in ("NRML", "MIS")
    ce = chain.atm(TUE, 24010, "CE")
    quote(q, ce, 100.0)
    assert eng.tap("BUY", "CE")["ok"]
    eng.monitor()
    # the app restarts (or it is the next morning): the practice position is still there, with its exits
    eng2, q2, _ = make(tmp_path)
    p = eng2.positions[ce.token]
    assert p.qty == 65 and p.stop == eng.positions[ce.token].stop
    assert any("Carried over practice position" in e["msg"] for e in eng2.events)


def test_expiry_day_exit(tmp_path):
    eng, q, chain = make(tmp_path, at=datetime(2026, 12, 22, 14, 50, tzinfo=IST))   # expiry Tuesday
    ce = chain.atm(TUE, 24010, "CE")
    quote(q, ce, 50.0)
    assert eng.tap("BUY", "CE")["ok"]
    eng.monitor()
    eng.clock.dt = datetime(2026, 12, 22, 15, 10, tzinfo=IST)
    eng.monitor()
    assert ce.token in eng.positions                     # 15:10: still held
    eng.clock.dt = datetime(2026, 12, 22, 15, 15, tzinfo=IST)
    eng.monitor()
    assert ce.token not in eng.positions and eng.trades[-1]["reason"] == "expiry exit"
