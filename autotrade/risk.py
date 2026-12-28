"""Safety checks every tap must pass, and the day's loss limits."""
from __future__ import annotations

import time
from collections import deque
from datetime import datetime

from .market_calendar import MarketCalendar
from .config import Settings
from .instruments import Contract
from .market import Quote


class Refused(Exception):
    """A tap was refused. The message is shown on screen in plain words."""


class RiskManager:
    def __init__(self, settings: Settings, calendar: MarketCalendar):
        self.s = settings
        self.cal = calendar
        self._recent: deque[float] = deque()
        self._last_tap: dict[tuple, float] = {}
        self.warned: set[float] = set()
        self.entries_blocked_reason: str | None = None
        self.halted = False  # everything was sold by a loss limit: no more entries today
        self._backstop_hit = False
        self.past_at_start = False  # the limit was already passed when LIVE was switched on

    # ---- per-tap checks -----------------------------------------------
    def _rate_and_double_tap(self, key: tuple, mono: float) -> None:
        last = self._last_tap.get(key)
        if last is not None and (mono - last) * 1000 < self.s.double_tap_ms:
            raise Refused("Ignored a repeated tap (double-tap guard)")
        while self._recent and mono - self._recent[0] >= 1.0:
            self._recent.popleft()
        if len(self._recent) >= self.s.max_orders_per_second:
            raise Refused(f"More than {self.s.max_orders_per_second} orders in a second")

    def record(self, action: str, option_type: str, mono: float | None = None) -> None:
        """Count an order that passed every check. A refused tap doesn't start the double-tap timer."""
        self._record((action, option_type), time.monotonic() if mono is None else mono)

    def _record(self, key: tuple, mono: float) -> None:
        self._last_tap[key] = mono
        self._recent.append(mono)

    def _fresh(self, quote: Quote | None, wall: float) -> None:
        if quote is None:
            raise Refused("No live price for this contract yet")
        age = wall - quote.ts
        if age > self.s.stale_price_seconds:
            raise Refused(f"Prices are {age:.1f}s old. Waiting for live prices.")

    def check_entry(self, *, contract: Contract, qty: int, quote: Quote | None,
                    open_positions: int, day_loss: float, now: datetime,
                    wall: float | None = None, mono: float | None = None) -> None:
        wall = time.time() if wall is None else wall
        mono = time.monotonic() if mono is None else mono
        if self.halted:
            raise Refused(self.entries_blocked_reason if self.entries_blocked_reason and
                          (self.past_at_start or
                           self.s.daily_loss_action == "kill" and not self._backstop_hit)
                          else "Auto-sell fired today. New entries are blocked until tomorrow.")
        if not self.cal.is_open(now):
            if self.cal.is_trading_day(now.date()):
                raise Refused("Market is closed right now")
            nxt = self.cal.next_trading_day(now.date())
            raise Refused(f"Market is closed today. Next trading day: {nxt:%a %d %b}")
        if contract.expiry == now.date() and now.time() >= self.s.expiry_day_cutoff:
            raise Refused(f"Expiry day: no new entries after {self.s.expiry_day_cutoff:%H:%M}")
        self._fresh(quote, wall)
        max_qty = self.s.max_lots_per_order * contract.lot_size
        if qty > max_qty:
            raise Refused(f"{qty} units is above the {max_qty}-unit cap per order")
        if self.s.max_open_positions is not None and open_positions >= self.s.max_open_positions:
            raise Refused(f"Already {open_positions} open positions (limit {self.s.max_open_positions})")
        if self.entries_blocked_reason:  # sticky for the rest of the day
            raise Refused(self.entries_blocked_reason)
        if day_loss >= self.s.daily_loss_limit:
            self.entries_blocked_reason = (
                f"Daily loss limit of ₹{self.s.daily_loss_limit:,.0f} reached. New entries blocked.")
            raise Refused(self.entries_blocked_reason)
        self._rate_and_double_tap(("BUY", contract.option_type), mono)

    def check_exit(self, *, option_type: str, quote: Quote | None,
                   wall: float | None = None, mono: float | None = None) -> None:
        """Exits are allowed even after limits fire, but still need a live price."""
        wall = time.time() if wall is None else wall
        mono = time.monotonic() if mono is None else mono
        self._fresh(quote, wall)
        self._rate_and_double_tap(("SELL", option_type), mono)

    # ---- day loss ---------------------------------------------------------
    def start_past_limit(self, day_loss: float) -> str | None:
        """LIVE switched on after today's loss already passed the limit: no new buys, but don't dump
        what is open the moment the app connects. Each position still has its own stop."""
        if day_loss < self.s.daily_loss_limit or self.past_at_start:
            return None
        self.halted = self._backstop_hit = self.past_at_start = True
        self.warned.update(self.s.warn_levels)
        self.entries_blocked_reason = (
            f"Today's loss in Kite is ₹{day_loss:,.0f}, past the ₹{self.s.daily_loss_limit:,.0f} limit. "
            "New buys are blocked until tomorrow. Open positions keep their stop-loss.")
        return self.entries_blocked_reason

    def evaluate(self, day_loss: float) -> list[tuple[str, str]]:
        """Return events for the current loss: ('warn', msg), ('block', msg), ('squareoff', msg)."""
        events = []
        for level in sorted(self.s.warn_levels):
            if day_loss >= level and level not in self.warned:
                self.warned.add(level)
                nxt = (self.s.daily_loss_limit if self.s.daily_loss_action == "kill"
                       else self.s.auto_squareoff_loss)
                events.append(("warn", f"Warning: today's loss is ₹{day_loss:,.0f}, past ₹{level:,.0f}. "
                                       f"Everything is sold at ₹{nxt:,.0f}."))
        if day_loss >= self.s.daily_loss_limit and not self.entries_blocked_reason:
            if self.s.daily_loss_action == "kill":
                self.entries_blocked_reason = (
                    f"Daily loss limit of ₹{self.s.daily_loss_limit:,.0f} reached. "
                    "Kill switch fired: everything sold, trading stopped for today.")
                if not self.halted:
                    self.halted = True
                    events.append(("squareoff", self.entries_blocked_reason))
            else:
                self.entries_blocked_reason = (
                    f"Daily loss limit of ₹{self.s.daily_loss_limit:,.0f} reached. New entries blocked.")
                events.append(("block", self.entries_blocked_reason))
        if day_loss >= self.s.auto_squareoff_loss and not self._backstop_hit:
            self._backstop_hit = True
            self.halted = True
            events.append(("squareoff", f"Loss ₹{day_loss:,.0f} reached the auto-sell level "
                                        f"₹{self.s.auto_squareoff_loss:,.0f}. Selling everything."))
        return events
