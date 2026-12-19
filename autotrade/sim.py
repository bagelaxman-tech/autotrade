"""Realistic synthetic market for demo mode and scenario tests.

Nothing here touches Kite. It produces Nifty-like index moves (volatility that
clusters and spikes, occasional jumps), option premiums from Black-Scholes with
a volatility smile and time decay toward expiry, bid/offer spreads that widen
in fast markets, and fills that sometimes slip by a tick or two.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta

from .market import QuoteStore
from .market_calendar import IST

R = 0.065                     # risk-free rate
SESSION_MIN = 375             # 9:15 to 15:30
YEAR_MIN = 252 * SESSION_MIN


def _ncdf(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def bs_price(spot: float, strike: float, t_years: float, iv: float, opt: str) -> float:
    if t_years <= 0 or iv <= 0:
        return max(0.0, spot - strike) if opt == "CE" else max(0.0, strike - spot)
    sq = iv * math.sqrt(t_years)
    d1 = (math.log(spot / strike) + (R + iv * iv / 2) * t_years) / sq
    d2 = d1 - sq
    if opt == "CE":
        return spot * _ncdf(d1) - strike * math.exp(-R * t_years) * _ncdf(d2)
    return strike * math.exp(-R * t_years) * _ncdf(-d2) - spot * _ncdf(-d1)


def trading_minutes_to_expiry(now: datetime, expiry: date, is_trading_day) -> float:
    """Trading minutes left until 15:30 on expiry day (decay only runs in market hours)."""
    close = time(15, 30)
    mins = 0.0
    d = now.date()
    if d == expiry or is_trading_day(d):
        end = datetime.combine(d, close, tzinfo=now.tzinfo)
        start = max(now, datetime.combine(d, time(9, 15), tzinfo=now.tzinfo))
        mins += max(0.0, (end - start).total_seconds() / 60)
    d += timedelta(days=1)
    while d <= expiry:
        if is_trading_day(d):
            mins += SESSION_MIN
        d += timedelta(days=1)
    # Overnight and weekends still decay a little in practice: add a small carry.
    return mins + max(0, (expiry - now.date()).days) * 30


@dataclass
class Regime:
    """A stretch of the day: how long, the drift, and how jumpy."""
    minutes: float
    drift_pts_per_hour: float = 0.0
    vol: float = 1.0          # multiplier on base volatility


@dataclass
class MarketParams:
    start_spot: float = 24000.0
    base_vol: float = 0.13            # annualised, like India VIX ~13
    atm_iv: float = 0.13
    spike_per_hour: float = 0.15      # chance per hour of a volatility spike
    jump_per_hour: float = 0.05       # chance per hour of a sudden 0.3-0.6% jump
    regimes: list[Regime] = field(default_factory=lambda: [Regime(SESSION_MIN)])
    strikes_each_side: int = 8


class RealisticMarket:
    def __init__(self, chain, expiry: date, quotes: QuoteStore, index_token: int,
                 params: MarketParams, rng: random.Random, is_trading_day):
        self.chain, self.expiry, self.quotes, self.index_token = chain, expiry, quotes, index_token
        self.p, self.rng, self.is_trading_day = params, rng, is_trading_day
        self.spot = params.start_spot
        self.vol_mult = 1.0            # clustering: decays back toward the regime level
        self.elapsed_min = 0.0
        self.contracts = [c for c in chain.contracts if c.expiry == expiry]
        self.strikes = sorted({c.strike for c in self.contracts})
        self.by_strike = {(c.strike, c.option_type): c for c in self.contracts}

    def regime(self) -> Regime:
        m = self.elapsed_min
        for r in self.p.regimes:
            if m < r.minutes:
                return r
            m -= r.minutes
        return self.p.regimes[-1]

    def step(self, now: datetime, dt_s: float, ts: float) -> None:
        rg = self.regime()
        dt_min = dt_s / 60
        self.elapsed_min += dt_min
        # volatility clustering and spikes
        target = rg.vol
        self.vol_mult += (target - self.vol_mult) * min(1.0, dt_min / 20)
        if self.rng.random() < self.p.spike_per_hour * dt_min / 60:
            self.vol_mult *= self.rng.uniform(1.4, 2.0)
        vol = self.p.base_vol * self.vol_mult
        sigma = vol * math.sqrt(dt_min / YEAR_MIN)
        drift = rg.drift_pts_per_hour * dt_min / 60 / self.spot
        ret = drift + sigma * self.rng.gauss(0, 1)
        if self.rng.random() < self.p.jump_per_hour * dt_min / 60:
            ret += self.rng.choice((-1, 1)) * self.rng.uniform(0.003, 0.006)
            self.vol_mult *= 1.3
        self.spot *= math.exp(ret)
        self.quotes.update(self.index_token, round(self.spot, 2), None, None, ts)
        self._quote_options(now, ts)

    def iv_for(self, strike: float) -> float:
        m = math.log(strike / self.spot)
        level = self.p.atm_iv * (0.75 + 0.25 * self.vol_mult)
        return max(0.05, level * (1 - 1.2 * m + 25 * m * m))  # put skew + smile

    def _quote_options(self, now: datetime, ts: float) -> None:
        t = max(1.0, trading_minutes_to_expiry(now, self.expiry, self.is_trading_day)) / YEAR_MIN
        atm = min(self.strikes, key=lambda k: abs(k - self.spot))
        i = self.strikes.index(atm)
        n = self.p.strikes_each_side
        for k in self.strikes[max(0, i - n): i + n + 1]:
            iv = self.iv_for(k)
            for opt in ("CE", "PE"):
                c = self.by_strike.get((k, opt))
                if not c:
                    continue
                fair = max(0.05, bs_price(self.spot, k, t, iv, opt))
                tick = c.tick_size
                half_ticks = max(1, round(fair * 0.0006 * self.vol_mult / tick))
                mid = round(fair / tick) * tick
                bid = max(tick, mid - half_ticks * tick)
                ask = mid + half_ticks * tick
                # last trade somewhere inside the spread
                ltp = round(self.rng.uniform(bid, ask) / tick) * tick
                self.quotes.update(c.token, round(ltp, 2), round(bid, 2), round(ask, 2), ts)


def slippage_model(rng: random.Random, market: RealisticMarket | None = None):
    """Adverse ticks between tapping and the order reaching the exchange."""
    def slip(order) -> int:
        fast = market.vol_mult if market else 1.0
        r = rng.random()
        if r < 0.55:
            return 0
        if r < 0.85:
            return 1
        return 2 + (int(rng.random() * fast) if fast > 1.5 else 0)
    return slip


class SimClock:
    """Simulated time, so a whole trading day can run in seconds."""

    def __init__(self, start: datetime):
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def wall(self) -> float:
        return self.now.timestamp()

    mono = wall

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def sim_start(d: date, hhmm: str = "09:15") -> datetime:
    h, m = map(int, hhmm.split(":"))
    return datetime(d.year, d.month, d.day, h, m, tzinfo=IST)


class LiveSim:
    """Runs the realistic market in real time for the --sim screen."""

    def __init__(self, market: RealisticMarket, interval: float = 0.5):
        import threading
        self.m, self.interval = market, interval
        self._stop = threading.Event()

    def start(self) -> None:
        import threading
        import time as _t
        from .market_calendar import now_ist

        self.m.step(now_ist(), 0, _t.time())

        def run():
            while not self._stop.is_set():
                _t.sleep(self.interval)
                self.m.step(now_ist(), self.interval, _t.time())
        threading.Thread(target=run, daemon=True, name="livesim").start()

    def stop(self) -> None:
        self._stop.set()
