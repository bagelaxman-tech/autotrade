"""The loss rules: they refuse new buys, never a sell, and LIVE follows what Kite really holds."""
from datetime import timedelta

import pytest

from autotrade.config import Settings, validate
from autotrade.rules import market_state

from tests.test_engine import TUE, make, quote
from tests.test_live import FakeKite, live_engine


def lose(eng, q, c, frm=100.0, to=85.0):
    """Buy one lot and get stopped out."""
    quote(q, c, frm)
    r = eng.tap_contract("BUY", c.token, c.option_type)
    assert r["ok"], r
    quote(q, c, to)
    eng.monitor()
    assert c.token not in eng.positions
    eng.risk._last_tap.clear()
    eng.risk._recent.clear()


class Bars:
    def __init__(self, closes):
        self.b = [{"t": 60 * i, "o": a, "h": max(a, b), "l": min(a, b), "c": b}
                  for i, (a, b) in enumerate(zip(closes, closes[1:]))]

    def bars(self, interval=1):
        return self.b


SAW = [24000 + (20 if i // 5 % 2 else -20) for i in range(62)]
UP = [24000 + 2 * i for i in range(62)]


# ---- the rules -----------------------------------------------------------------
def test_loss_per_trade_caps_lots_and_says_how_many_fit(tmp_path):
    eng, q, chain = make(tmp_path, max_loss_per_trade=4000)
    ce = chain.atm(TUE, 24010, "CE")
    quote(q, ce, 100.0)                       # 10% stop: about ₹660 a lot
    r = eng.tap_contract("BUY", ce.token, "CE", lots=10)
    assert not r["ok"] and "above the ₹4,000 limit per trade" in r["error"] and "is 6 lots" in r["error"]
    assert eng.tap_contract("BUY", ce.token, "CE", lots=6)["ok"]
    eng.risk._last_tap.clear()
    quote(q, ce, 100.0)
    r = eng.tap_contract("BUY", ce.token, "CE", lots=1)      # adding to it counts what is already held
    assert not r["ok"] and "Not even 1 lot" in r["error"]


def test_no_stop_means_the_whole_premium_is_at_risk(tmp_path):
    eng, q, chain = make(tmp_path, max_loss_per_trade=4000, stop_loss_pct=None)
    quote(q, chain.atm(TUE, 24010, "CE"), 100.0)
    assert "Not even 1 lot" in eng.tap("BUY", "CE")["error"]


def test_buy_must_fit_in_what_is_left_of_the_daily_limit(tmp_path):
    eng, q, chain = make(tmp_path, max_loss_per_trade=4000)
    ce = chain.atm(TUE, 24010, "CE")
    quote(q, ce, 100.0)
    eng.realized = -8500.0
    r = eng.tap_contract("BUY", ce.token, "CE", lots=5)
    assert not r["ok"] and "₹10,000 daily limit" in r["error"] and "is 2 lots" in r["error"]


def test_break_after_a_losing_trade_then_open_again(tmp_path):
    eng, q, chain = make(tmp_path, loss_break_min=15)
    ce, pe = chain.atm(TUE, 24010, "CE"), chain.atm(TUE, 24010, "PE")
    lose(eng, q, ce)
    quote(q, pe, 100.0)
    r = eng.tap("BUY", "PE")                  # no jumping straight from a losing CALL into a PUT
    assert not r["ok"] and "10:15:00" in r["error"]
    assert any("Break after a losing trade" in b for b in eng.state()["banners"])
    eng.clock.dt += timedelta(minutes=15)
    assert eng.tap("BUY", "PE")["ok"]


def test_losing_streak_ends_the_day_and_survives_a_restart(tmp_path):
    eng, q, chain = make(tmp_path, max_losses_in_row=2)
    ce = chain.atm(TUE, 24010, "CE")
    lose(eng, q, ce)
    lose(eng, q, ce)
    quote(q, ce, 100.0)
    assert "2 losing trades in a row" in eng.tap("BUY", "CE")["error"]
    eng2, q2, _ = make(tmp_path, max_losses_in_row=2)
    quote(q2, ce, 100.0)
    assert "2 losing trades in a row" in eng2.tap("BUY", "CE")["error"]
    assert "losing trades" in eng2.state()["entries_blocked"]


def test_trade_count(tmp_path):
    eng, q, chain = make(tmp_path, max_trades_per_day=1)
    ce, pe = chain.atm(TUE, 24010, "CE"), chain.atm(TUE, 24010, "PE")
    quote(q, ce, 100.0)
    quote(q, pe, 100.0)
    assert eng.tap("BUY", "CE")["ok"]
    assert "the limit is 1" in eng.tap("BUY", "PE")["error"]


def test_market_state():
    f = lambda closes, spot: market_state(Bars(closes).bars(), spot, 60, 0.2)["state"]
    assert f(SAW, 24000) == "sideways"
    assert f(SAW, 24060) == "moving"          # broke out of the hour's range
    assert f(UP, 24123) == "moving"
    assert f(SAW[:20], 24000) == "unknown"    # too early to say: buys are allowed


@pytest.mark.parametrize("rule,ok", [("block", False), ("warn", True), ("off", True)])
def test_sideways_rule(tmp_path, rule, ok):
    eng, q, chain = make(tmp_path, spot=24000.0, sideways_rule=rule)
    eng.candles = Bars(SAW)
    quote(q, chain.atm(TUE, 24000, "CE"), 100.0)
    r = eng.tap("BUY", "CE")
    assert r["ok"] is ok, r
    assert any("sideways" in b for b in eng.state()["banners"]) is (rule != "off")


def test_no_rule_ever_blocks_a_sell(tmp_path):
    eng, q, chain = make(tmp_path, spot=24000.0, max_loss_per_trade=4000, max_trades_per_day=1, loss_break_min=15,
                         max_losses_in_row=1)
    ce = chain.atm(TUE, 24000, "CE")
    quote(q, ce, 100.0)
    assert eng.tap("BUY", "CE")["ok"]
    eng.s.sideways_rule, eng.candles = "block", Bars(SAW)
    eng.rules.on_closed(-1, eng.clock())      # streak hit, on a break, trade count used, sideways
    eng.s.max_loss_per_trade = 1
    assert not eng.tap("BUY", "PE")["ok"]
    assert eng.tap("SELL", "CE")["ok"] and not eng.positions


def test_bad_rule_settings_are_refused():
    for bad in ({"sideways_rule": "maybe"}, {"max_loss_per_trade": -1}, {"sideways_window_min": 5}):
        with pytest.raises(ValueError):
            validate(Settings(**bad))


# ---- LIVE follows the Kite account ------------------------------------------------
class Account(FakeKite):
    def __init__(self):
        super().__init__()
        self.rows, self.down = [], False

    def positions(self):
        if self.down:
            raise ConnectionError("down")
        return {"net": self.rows}


def row(c, qty, avg=100.0, last=100.0, m2m=0.0, **kw):
    return {"exchange": "NFO", "instrument_token": c.token, "tradingsymbol": c.tradingsymbol, "product": "NRML",
            "quantity": qty, "buy_price": avg, "average_price": avg if qty else 0, "last_price": last, "m2m": m2m,
            "pnl": m2m, "multiplier": 1, "day_buy_quantity": 650, **kw}


class Tick:
    """Engine clock where every look is 4 seconds later, so each monitor() reads the account."""
    t = 1000.0

    def __call__(self):
        self.t += 4.0
        return self.t


@pytest.fixture
def live(tmp_path):
    kite = Account()
    eng, q, chain = live_engine(tmp_path, kite)
    eng.mono = Tick()
    return eng, q, chain.atm(TUE, 24010, "CE"), chain.atm(TUE, 24010, "PE"), kite


def test_stop_never_sells_what_was_already_closed_in_kite(live):
    """21 Dec 2026: the position was closed in Kite, and the stop then sent 300+ sells for it."""
    eng, q, ce, _, kite = live
    quote(q, ce, 100.0)
    kite.rows = [row(ce, 650)]
    eng.go_live(kite.rows)
    kite.rows = [row(ce, 0, m2m=-650.0, day_sell_price=99.0)]
    quote(q, ce, 80.0)                        # through the stop on the very first tick after that
    for _ in range(5):
        eng.monitor()
    assert kite.placed == [] and not eng.positions
    assert eng.trades[-1]["reason"] == "closed in Kite" and eng.trades[-1]["exit"] == 99.0


def test_tap_sell_of_a_position_closed_in_kite_sends_nothing(live):
    eng, q, ce, _, kite = live
    quote(q, ce, 100.0)
    eng.go_live([row(ce, 65)])
    kite.rows = [row(ce, 0)]
    r = eng.tap("SELL", "CE")
    assert not r["ok"] and "no longer hold" in r["error"] and kite.placed == []


def test_part_closed_in_kite_sells_only_the_rest(live):
    eng, q, ce, _, kite = live
    quote(q, ce, 100.0)
    eng.go_live([row(ce, 650)])
    kite.rows = [row(ce, 130)]
    quote(q, ce, 80.0)
    eng.monitor()
    assert [p["quantity"] for p in kite.placed] == [130]


def test_exit_still_goes_out_when_kite_positions_cannot_be_read(live):
    eng, q, ce, _, kite = live
    quote(q, ce, 100.0)
    eng.go_live([row(ce, 65)])
    kite.down = True
    quote(q, ce, 80.0)
    eng.monitor()
    assert [p["transaction_type"] for p in kite.placed] == ["SELL"]


def test_rejected_exit_waits_before_trying_again(live):
    eng, q, ce, _, kite = live
    step = {"t": 1000.0}
    eng.mono = lambda: step["t"]
    quote(q, ce, 100.0)
    kite.rows = [row(ce, 65)]
    eng.go_live(kite.rows)
    quote(q, ce, 80.0)
    for _ in range(20):                       # 10 seconds of half-second ticks, every sell rejected
        eng.monitor()
        for o in kite.book.values():
            if o["status"] == "OPEN":
                o.update(status="REJECTED", status_message="Insufficient funds")
        step["t"] += 0.5
    assert 1 < len(kite.placed) <= 3          # keeps trying, without hammering


def test_trade_made_in_kite_gets_exits_and_counts(live):
    eng, q, ce, _, kite = live
    eng.go_live([])
    quote(q, ce, 100.0)
    kite.rows = [row(ce, 130)]
    eng.monitor()
    assert not eng.positions                  # one read is not enough
    eng.monitor()
    assert eng.positions[ce.token].qty == 130 and eng.positions[ce.token].stop == 90.0
    assert eng.rules.opened == 1


def test_loss_made_in_kite_counts_and_stops_the_day(live):
    eng, q, ce, pe, kite = live
    eng.go_live([])
    quote(q, ce, 100.0)
    kite.rows = [row(pe, 0, m2m=-9000.0), row(ce, 130, last=100.0)]
    eng.monitor()
    eng.monitor()
    assert not eng.risk.halted
    kite.rows = [row(pe, 0, m2m=-9900.0), row(ce, 130, last=100.0)]
    eng.monitor()                             # 9,900 lost + open CALL marked at the bid (-65)... still inside
    assert not eng.risk.halted
    quote(q, ce, 98.0)
    eng.monitor()
    assert eng.risk.halted and kite.placed[-1]["quantity"] == 130 and kite.placed[-1]["transaction_type"] == "SELL"


def test_going_live_already_past_the_limit_blocks_buys_but_dumps_nothing(live, tmp_path):
    eng, q, ce, pe, kite = live
    quote(q, ce, 94.05)
    kite.rows = [row(pe, 0, m2m=-459462.0), row(ce, 4355, avg=88.71, last=94.05, m2m=9285.0)]
    eng.go_live(kite.rows)
    for _ in range(4):
        eng.monitor()
    assert kite.placed == [] and eng.positions[ce.token].qty == 4355
    r = eng.tap("BUY", "CE")
    assert not r["ok"] and "past the ₹10,000 limit" in r["error"]
    # the same after a restart: it must not sell everything because the big loss is seen "again"
    eng2, q2, _ = live_engine(tmp_path, kite)
    eng2.mono = Tick()
    quote(q2, ce, 94.05)
    eng2.go_live(kite.rows)
    eng2.monitor()
    assert kite.placed == []
    quote(q2, ce, 79.0)                       # its own stop still works
    eng2.monitor()
    assert kite.placed[-1]["quantity"] == 4355


def test_other_product_is_not_managed(live):
    eng, q, ce, _, kite = live
    eng.go_live([row(ce, 65, product="MIS")])
    assert not eng.positions and any("NOT managed" in e["msg"] for e in eng.events)


def test_own_fill_is_not_mistaken_for_a_trade_in_kite(live):
    eng, q, ce, _, kite = live
    now = {"t": 1000.0}
    eng.mono = lambda: now["t"]
    eng.go_live([])
    quote(q, ce, 100.0)
    oid = eng.tap("BUY", "CE")["order_id"]
    kite.fill(oid, 65, 100.5)
    kite.rows = []                            # Kite's positions have not caught up yet
    for _ in range(8):                        # 4 seconds
        eng.monitor()
        now["t"] += 0.5
    kite.rows = [row(ce, 65, avg=100.5)]
    for _ in range(40):
        eng.monitor()
        now["t"] += 0.5
    assert eng.positions[ce.token].qty == 65 and eng.rules.opened == 1 and not eng.trades
