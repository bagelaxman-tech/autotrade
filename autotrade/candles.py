"""Nifty 50 one-minute candles for the chart on the option chain page."""
from __future__ import annotations

import math
import random
import threading
from datetime import datetime, timedelta

from .market_calendar import IST


class Candles:
    """One-minute OHLC bars for today, built from index ticks (and an optional backfill)."""

    def __init__(self, max_bars: int = 900):
        self.max_bars = max_bars
        self._bars: dict[int, list[float]] = {}   # minute start (epoch s) -> [o, h, l, c]
        self._day = None
        self._lock = threading.Lock()

    def add(self, ts: float, price: float) -> None:
        if not price or price <= 0:
            return
        minute = int(ts // 60 * 60)
        day = datetime.fromtimestamp(ts, IST).date()
        with self._lock:
            if day != self._day:                  # new trading day: start a fresh chart
                self._bars, self._day = {}, day
            b = self._bars.get(minute)
            if b is None:
                self._bars[minute] = [price, price, price, price]
                if len(self._bars) > self.max_bars:
                    del self._bars[min(self._bars)]
            else:
                b[1], b[2], b[3] = max(b[1], price), min(b[2], price), price

    def backfill(self, bars: list[tuple[float, float, float, float, float]]) -> None:
        """bars: (minute start epoch s, open, high, low, close). Live ticks already seen win."""
        if not bars:
            return
        with self._lock:
            day = datetime.fromtimestamp(bars[-1][0], IST).date()
            if self._day is None:
                self._day = day
            if day != self._day:
                return
            for t, o, h, l, c in bars:
                self._bars.setdefault(int(t // 60 * 60), [o, h, l, c])

    def set_bars(self, bars) -> None:
        """Replace everything with these (minute start epoch s, o, h, l, c) bars (replay mode)."""
        with self._lock:
            self._bars = {int(t // 60 * 60): [o, h, l, c] for t, o, h, l, c in bars[-self.max_bars:]}
            self._day = datetime.fromtimestamp(bars[-1][0], IST).date() if bars else None

    def bars(self, interval_min: int = 1) -> list[dict]:
        """Bars merged to interval_min minutes, oldest first."""
        step = max(1, int(interval_min)) * 60
        with self._lock:
            items = sorted(self._bars.items())
        out: list[dict] = []
        for t, (o, h, l, c) in items:
            start = t // step * step
            if out and out[-1]["t"] == start:
                b = out[-1]
                b["h"], b["l"], b["c"] = max(b["h"], h), min(b["l"], l), c
            else:
                out.append({"t": start, "o": o, "h": h, "l": l, "c": c})
        for b in out:
            for k in ("o", "h", "l", "c"):
                b[k] = round(b[k], 2)
        return out


def sim_backfill(now: datetime, spot: float, prev_close: float, minutes: int = 150,
                 rng: random.Random | None = None) -> list[tuple]:
    """Made-up earlier bars for practice mode: a random path from near yesterday's close to the current price."""
    rng = rng or random.Random()
    end = now.replace(second=0, microsecond=0)
    n = max(2, minutes)
    start_px = prev_close * math.exp(rng.gauss(0, 0.002))      # opening gap
    sig = spot * 0.00045                                       # about 11 points a minute at 24,000
    walk = [0.0]
    for _ in range(n):
        walk.append(walk[-1] + rng.gauss(0, 1) * sig)
    # bend the walk so it ends exactly at the current price (a Brownian bridge)
    path = [start_px + w - (walk[-1] - (spot - start_px)) * i / n for i, w in enumerate(walk)]
    bars = []
    for i in range(n):
        t = (end - timedelta(minutes=n - i)).timestamp()
        o, c = path[i], path[i + 1]
        wick = abs(rng.gauss(0, sig * 0.5))
        bars.append((t, o, max(o, c) + wick * rng.random(), min(o, c) - wick * rng.random(), c))
    return bars


def pivots(h: float, l: float, c: float) -> dict:
    """Classic floor-trader pivots from the previous session's high, low and close."""
    p = (h + l + c) / 3
    return {"P": round(p, 2), "R1": round(2 * p - l, 2), "S1": round(2 * p - h, 2),
            "R2": round(p + (h - l), 2), "S2": round(p - (h - l), 2)}


def expected_ranges(spot: float, iv: float) -> dict:
    """1-standard-deviation moves implied by at-the-money IV (about 68% of days land inside).
    Nifty's overnight gap is usually well under its full-day move; we use half the daily move as a rough guide."""
    day = spot * iv / math.sqrt(252)
    gap = day * 0.5
    return {"day_move": round(day, 1), "day_low": round(spot - day, 1), "day_high": round(spot + day, 1),
            "open_move": round(gap, 1), "open_low": round(spot - gap, 1), "open_high": round(spot + gap, 1)}


def sim_prev_day(prev_close: float, rng: random.Random | None = None) -> dict:
    """A made-up previous session for practice mode."""
    rng = rng or random.Random()
    span = prev_close * rng.uniform(0.006, 0.013)
    lo = prev_close - span * rng.uniform(0.2, 0.8)
    return {"h": round(lo + span, 2), "l": round(lo, 2), "c": round(prev_close, 2)}
