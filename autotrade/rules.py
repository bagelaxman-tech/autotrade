"""Trading rules that limit losses: loss per trade, a break after a loss, a trade count, a sideways market.

They only ever refuse NEW buys. Selling is never blocked by anything in this file.
"""
from __future__ import annotations

from datetime import datetime, timedelta

from .config import Settings
from .risk import Refused


class TradeRules:
    """Today's trade count and losing streak. Saved with the day's totals, so a restart doesn't reset them."""

    def __init__(self, settings: Settings):
        self.s = settings
        self.opened = 0                          # positions opened today
        self.losses_in_row = 0
        self.last_loss_at: datetime | None = None

    # ---- what happened ------------------------------------------------------
    def on_opened(self) -> None:
        self.opened += 1

    def on_closed(self, net: float, now: datetime) -> None:
        """A position is fully closed. net: its profit or loss after charges."""
        if net < 0:
            self.losses_in_row += 1
            self.last_loss_at = now
        else:
            self.losses_in_row = 0

    # ---- what is allowed ----------------------------------------------------
    def stopped_today(self, traded_in_kite: int = 0) -> str | None:
        """Reason new buys are over for the day, if they are."""
        s = self.s
        if s.max_losses_in_row and self.losses_in_row >= s.max_losses_in_row:
            return (f"{self.losses_in_row} losing trades in a row. No new buys for the rest of the day "
                    "(max_losses_in_row).")
        n = max(self.opened, traded_in_kite)
        if s.max_trades_per_day and n >= s.max_trades_per_day:
            return f"{n} trades today, the limit is {s.max_trades_per_day}. No new buys today (max_trades_per_day)."
        return None

    def break_until(self, now: datetime) -> datetime | None:
        if not self.s.loss_break_min or self.last_loss_at is None:
            return None
        until = self.last_loss_at + timedelta(minutes=self.s.loss_break_min)
        return until if now < until else None

    def check_break(self, now: datetime) -> None:
        until = self.break_until(now)
        if until:
            raise Refused(f"Taking a break after a losing trade. New buys open again at {until:%H:%M:%S}.")

    # ---- saved with the day -------------------------------------------------
    def snapshot(self) -> dict:
        return {"opened": self.opened, "losses_in_row": self.losses_in_row,
                "last_loss_at": self.last_loss_at.isoformat() if self.last_loss_at else None}

    def load(self, d: dict | None) -> None:
        d = d or {}
        self.opened = int(d.get("opened", 0))
        self.losses_in_row = int(d.get("losses_in_row", 0))
        t = d.get("last_loss_at")
        self.last_loss_at = datetime.fromisoformat(t) if t else None


SMOOTH_MIN = 10      # average over this many minutes, so the answer doesn't flip back and forth


def _efficiency(closes: list[float]) -> float:
    path = sum(abs(b - a) for a, b in zip(closes, closes[1:]))
    return abs(closes[-1] - closes[0]) / path if path else 0.0


def market_state(bars: list[dict], spot: float | None, window_min: int, threshold: float) -> dict:
    """Is Nifty going somewhere, or back and forth?

    bars: one-minute bars, oldest first. efficiency = how far price got over the window divided by how far
    it travelled in 5-minute steps: 1 is a straight line, 0 is back where it started. It is averaged over the
    last 10 minutes. The market counts as sideways when that is under the threshold AND the price is still
    inside the window's earlier range, so a breakout ends it at once. This describes the last hour; it does
    not predict the next one.
    """
    if not bars or spot is None:
        return {"state": "unknown"}
    end = bars[-1]["t"]
    win = [b for b in bars if b["t"] > end - window_min * 60]
    if len(win) < window_min * 0.75:
        return {"state": "unknown"}
    closes = [b["c"] for b in bars[:-1]] + [spot]
    effs = []
    for back in range(SMOOTH_MIN):
        last = len(closes) - 1 - back
        first = max(0, last - window_min)
        if last - first >= window_min // 2:
            effs.append(_efficiency([closes[k] for k in range(last, first - 1, -5)]))
    eff = sum(effs) / len(effs)
    earlier = [b for b in win if b["t"] <= end - 5 * 60]
    hi, lo = max(b["h"] for b in earlier), min(b["l"] for b in earlier)
    sideways = eff < threshold and lo <= spot <= hi
    return {"state": "sideways" if sideways else "moving", "efficiency": round(eff, 2),
            "high": round(hi, 2), "low": round(lo, 2)}
