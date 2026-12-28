"""Run whole simulated trading days against the real engine, faster than real time.

    python -m autotrade.scenarios                 # named scenarios + 200 random days
    python -m autotrade.scenarios --days 50 --out sim-out

A simple test bot does the tapping so every guard gets exercised. The bot is
only a way to press the keys; it is not a trading strategy recommendation.
"""
from __future__ import annotations

import argparse
import json
import random
import statistics
import tempfile
from collections import Counter, deque
from dataclasses import dataclass, field, replace
from datetime import date, time
from pathlib import Path

from .broker import DryRunBroker
from .candles import Candles
from .config import Settings, validate
from .engine import Engine
from .instruments import OptionChain
from .market import QuoteStore, make_sim_chain
from .market_calendar import MarketCalendar
from .sim import MarketParams, RealisticMarket, Regime, SimClock, sim_start, slippage_model

STEP_S = 2.0
# The named scenarios show one guard each (kill switch, profit lock...), so the other loss rules are off there.
RULES_OFF = {"max_loss_per_trade": 0, "max_trades_per_day": 0, "loss_break_min": 0, "max_losses_in_row": 0,
             "sideways_rule": "off"}
MON, TUE = date(2026, 12, 21), date(2026, 12, 22)   # TUE is a weekly expiry


@dataclass
class Bot:
    style: str = "momentum"        # "momentum" buys in the direction of the move; "dip" buys against it
    lookback_min: float = 5
    threshold_pts: float = 25
    decide_every_s: float = 30
    cooldown_min: float = 3
    max_hold_min: float = 45
    start: time = time(9, 20)
    stop: time = time(15, 25)
    hist: deque = field(default_factory=deque)
    last_decision: float = -1e9
    last_exit: float = -1e9
    entered_at: dict = field(default_factory=dict)
    refusals: Counter = field(default_factory=Counter)

    def act(self, eng: Engine, clock: SimClock) -> None:
        t = clock.wall()
        spot = eng.spot()
        self.hist.append((t, spot))
        while self.hist and t - self.hist[0][0] > self.lookback_min * 60:
            self.hist.popleft()
        # time exit
        for tok, p in list(eng.positions.items()):
            self.entered_at.setdefault(tok, t)
            if t - self.entered_at[tok] > self.max_hold_min * 60:
                self._tap(eng, "SELL", p.contract.option_type)
        for tok in list(self.entered_at):
            if tok not in eng.positions:
                del self.entered_at[tok]
                self.last_exit = t
        if t - self.last_decision < self.decide_every_s:
            return
        self.last_decision = t
        now = clock().time()
        if not (self.start <= now <= self.stop) or eng.positions or t - self.last_exit < self.cooldown_min * 60:
            return
        if len(self.hist) < 2 or t - self.hist[0][0] < self.lookback_min * 60 * 0.9:
            return
        move = spot - self.hist[0][1]
        if abs(move) < self.threshold_pts:
            return
        up = move > 0
        if self.style == "dip":
            up = not up
        self._tap(eng, "BUY", "CE" if up else "PE")

    def _tap(self, eng, action, opt):
        r = eng.tap(action, opt)
        if not r["ok"]:
            self.refusals[r["error"].split(":")[0].split(".")[0][:60]] += 1


@dataclass
class Scenario:
    name: str
    story: str
    day: date
    market: MarketParams
    bot: Bot
    seed: int
    start: str = "09:15"
    end: str = "15:30"
    settings: dict = field(default_factory=dict)


def run_day(sc: Scenario, log_dir: Path) -> dict:
    run_dir = log_dir / sc.name.replace(" ", "_").replace(",", "").replace("₹", "")
    for old in [*run_dir.glob("*.jsonl"), *run_dir.glob("day-state-*.json"), *run_dir.glob("practice-positions.json")]:
        old.unlink()                       # one fresh log per run
    s = Settings(log_dir=str(run_dir), holidays=[date(2026, 12, 25)],
                 **sc.settings)
    validate(s)
    rng = random.Random(sc.seed)
    clock = SimClock(sim_start(sc.day, sc.start))
    chain = OptionChain(make_sim_chain(sc.day, spot=sc.market.start_spot, lot_size=65))
    quotes = QuoteStore()
    cal = MarketCalendar(s)
    expiry = chain.current_expiry(sc.day)
    mkt = RealisticMarket(chain, expiry, quotes, s.index_token, sc.market, rng, cal.is_trading_day)
    broker = DryRunBroker(quotes, s.product, slippage=slippage_model(random.Random(sc.seed + 1), mkt))
    mkt.step(clock(), 0, clock.wall())
    eng = Engine(s, chain, quotes, broker, clock=clock, wall=clock.wall, mono=clock.mono)
    eng.candles = Candles()
    end = sim_start(sc.day, sc.end)
    open_spot, hi, lo = mkt.spot, mkt.spot, mkt.spot
    premium_path = []
    while clock() < end:
        clock.advance(STEP_S)
        mkt.step(clock(), STEP_S, clock.wall())
        hi, lo = max(hi, mkt.spot), min(lo, mkt.spot)
        eng.candles.add(clock.wall(), mkt.spot)
        sc.bot.act(eng, clock)
        eng.monitor()
        if int(clock.wall()) % 900 == 0:
            c = chain.atm(expiry, mkt.spot, "PE")
            q = quotes.get(c.token)
            premium_path.append((clock().strftime("%H:%M"), round(mkt.spot), c.strike, q.ltp))
    return summarize(sc, eng, open_spot, mkt.spot, hi, lo, premium_path)


def summarize(sc, eng, open_spot, close_spot, hi, lo, premium_path) -> dict:
    recs = [json.loads(l) for l in eng.log_path.read_text(encoding="utf-8").splitlines()]
    orders = {r["order_id"]: r for r in recs if r["kind"] == "order"}
    fills = [r for r in recs if r["kind"] == "fill"]
    trades, entry = [], {}
    slips = []
    for f in fills:
        o = orders[f["order_id"]]
        if f["side"] == "BUY":
            entry[f["symbol"]] = (f, o)
            if o.get("ask"):
                slips.append(f["price"] - o["ask"])
        else:
            ef, eo = entry.pop(f["symbol"], (None, None))
            if o["reason"] == "tap" and o.get("bid"):
                slips.append(o["bid"] - f["price"])
            if ef:
                trades.append({
                    "symbol": f["symbol"], "side": ef["symbol"][-2:], "entry": ef["price"],
                    "exit": f["price"], "reason": o["reason"],
                    "pnl": round((f["price"] - ef["price"]) * f["qty"], 2),
                    "in": ef["t"][11:19], "out": f["t"][11:19]})
    reasons = Counter(t["reason"] for t in trades)
    sl_gaps = []
    for t in trades:
        if t["reason"] == "stop-loss":
            stop = t["entry"] - eng.s.stop_loss_points if eng.s.stop_loss_points else None
            if stop:
                sl_gaps.append(round(stop - t["exit"], 2))
    key_events = [e for e in eng.events if e["level"] in ("warn", "danger", "info")
                  and "lot size" not in e["msg"]]
    return {
        "name": sc.name, "story": sc.story, "day": sc.day.isoformat(),
        "nifty": {"open": round(open_spot), "close": round(close_spot), "high": round(hi), "low": round(lo)},
        "trades": trades, "exit_reasons": dict(reasons), "realized": round(eng.realized, 2),
        "charges": round(eng.charges, 2), "net": round(eng.net_realized(), 2), "orders": eng.orders_executed,
        "open_positions": len(eng.positions), "kill_switch": eng.risk.halted,
        "profit_locked": bool(eng.profit_locked),
        "refusals": dict(eng_refusals(eng)), "bot_refusals": dict(sc.bot.refusals),
        "avg_slippage_rupees_per_unit": round(statistics.mean(slips), 3) if slips else 0,
        "stop_loss_gap_points": sl_gaps, "premium_path": premium_path,
        "events": [f'{e["t"]} {e["msg"]}' for e in key_events][-12:],
    }


def eng_refusals(eng) -> Counter:
    return Counter(e["msg"].split(".")[0][:70] for e in eng.events if e["level"] == "refused")


def named_scenarios() -> list[Scenario]:
    out = _named()
    for sc in out:
        sc.settings = {**RULES_OFF, **sc.settings}
    return out


def _named() -> list[Scenario]:
    return [
        Scenario(
            "Trend day, targets",
            "Nifty climbs steadily all day with normal volatility. The bot buys calls as it rises.",
            MON, MarketParams(regimes=[Regime(375, 70, 0.9)], spike_per_hour=0.05, jump_per_hour=0),
            Bot(), seed=11),
        Scenario(
            "Morning rally then reversal, stop-losses",
            "Nifty rallies for an hour, then turns and falls fast. Calls bought on the way up get stopped out.",
            MON, MarketParams(regimes=[Regime(70, 120, 1.0), Regime(60, -260, 1.8), Regime(245, 0, 1.0)],
                              jump_per_hour=0),
            Bot(), seed=21),
        Scenario(
            "Falling market, ₹10k kill switch",
            "Nifty sells off in waves with volatility spikes and a sudden drop. The bot keeps buying calls "
            "on every dip, like a trader trying to catch the bottom.",
            MON, MarketParams(regimes=[Regime(375, -110, 1.8)], spike_per_hour=0.5, jump_per_hour=0.3),
            Bot(style="dip", threshold_pts=20, cooldown_min=1), seed=23),
        Scenario(
            "Big trend day, ₹20k profit lock",
            "A strong one-way day (about +600 points) with smooth moves. The bot keeps buying calls in the "
            "direction of the trend.",
            MON, MarketParams(regimes=[Regime(375, 105, 0.8)], spike_per_hour=0.02, jump_per_hour=0),
            Bot(threshold_pts=15, cooldown_min=1, decide_every_s=10), seed=31,
            settings={"stop_loss_points": 15, "target_points": 30, "trail_pct": None}),
        Scenario(
            "Expiry day, decay and 3 PM cut-off",
            "Expiry Tuesday, Nifty drifts sideways. The bot holds an option for an hour after lunch, then tries "
            "to enter after 3 PM.",
            TUE, MarketParams(regimes=[Regime(375, 0, 0.8)], spike_per_hour=0, jump_per_hour=0),
            Bot(start=time(13, 0), threshold_pts=0.01, max_hold_min=60, cooldown_min=60, decide_every_s=60),
            seed=51, start="12:55", settings={"stop_loss_points": None, "target_points": None, "stop_loss_pct": None,
                                             "target_pct": None, "trail_pct": None}),
    ]


def random_days(n: int, seed: int = 1000) -> list[Scenario]:
    rng = random.Random(seed)
    out = []
    for i in range(n):
        k = rng.choice((1, 2, 3))
        cuts = sorted(rng.uniform(30, 345) for _ in range(k - 1))
        lens = [b - a for a, b in zip([0] + cuts, cuts + [375])]
        regimes = [Regime(m, rng.gauss(0, 60), rng.lognormvariate(0, 0.35)) for m in lens]
        mp = MarketParams(start_spot=rng.uniform(23000, 25000), base_vol=rng.uniform(0.10, 0.18),
                          regimes=regimes)
        mp.atm_iv = mp.base_vol * rng.uniform(0.95, 1.15)
        out.append(Scenario(f"random-{i:03d}", "", MON, mp, Bot(), seed=seed + i))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=200)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    out = Path(args.out or tempfile.mkdtemp(prefix="autotrade-sim-"))
    out.mkdir(parents=True, exist_ok=True)
    named = [run_day(sc, out / "logs") for sc in named_scenarios()]
    rand = [run_day(sc, out / "logs") for sc in random_days(args.days)]
    (out / "results.json").write_text(json.dumps({"named": named, "random": rand}, indent=1, default=str), encoding="utf-8")
    print(json.dumps(named, indent=1, default=str)[:20000])
    pnl = [r["net"] for r in rand]
    print("\nRandom days:", len(rand), "mean", statistics.mean(pnl), "kill", sum(r["kill_switch"] for r in rand),
          "lock", sum(r["profit_locked"] for r in rand))
    print("Output:", out)


if __name__ == "__main__":
    main()
