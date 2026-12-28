"""The trading engine: turns a tap into a checked, priced limit order."""
from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable

from .broker import BrokerRejected, DryRunBroker, Order
from .auto_breakout import REASON as AUTO_REASON, AutoBreakout
from .market_calendar import MarketCalendar, now_ist
from .config import Settings
from .instruments import Contract, ContractTypeMismatch, OptionChain, verify_type
from .market import QuoteStore
from .pricing import PriceRejected, limit_price, offset_limit, round_to_tick
from .risk import Refused, RiskManager
from .range_rule import RangeRule
from .rules import TradeRules, market_state

FORCED = ("auto-sell", "kill switch")
ACCOUNT_EVERY_S = 3.0        # LIVE: how often the Kite positions are read
ACCOUNT_FRESH_S = 30.0       # older than this, fall back to the app's own numbers
FILL_SETTLE_S = 5.0          # after one of our fills, give Kite's positions time to catch up


@dataclass
class Position:
    contract: Contract
    qty: int
    avg_price: float
    stop: float | None = None
    target: float | None = None
    best: float = 0.0                  # highest exit price (bid) seen since entry, for the trailing stop
    trail_pct: float | None = None     # trailing stop distance; None = off
    trailing: bool = False             # the stop has been raised by the trailing rule
    buy_charges: float = 0.0           # charges paid on the buys still held


class Engine:
    def __init__(self, settings: Settings, chain: OptionChain, quotes: QuoteStore,
                 broker: DryRunBroker, clock: Callable[[], datetime] = now_ist,
                 wall: Callable[[], float] = time.time, mono: Callable[[], float] = time.monotonic):
        if not broker.live and not settings.dry_run:
            raise RuntimeError("Live mode needs the static-IP relay (build phase 4). Not in this build.")
        self.s, self.chain, self.quotes, self.broker, self.clock = settings, chain, quotes, broker, clock
        self.wall, self.mono = wall, mono  # injectable so simulations can run faster than real time
        self.cal = MarketCalendar(settings)
        self.risk = RiskManager(settings, self.cal)
        self.rules = TradeRules(settings)
        self.range = RangeRule(self)
        self.candles = None            # Nifty one-minute bars (candles.Candles), for the sideways rule
        self._account: list[dict] | None = None     # LIVE: every position in the Kite account today
        self._account_at = -1e9
        self._account_try = -1e9
        self._mismatch: dict[int, int] = {}         # token -> different quantity seen in Kite last time
        self._last_fill: dict[int, float] = {}
        self._must_exit: dict[int, str] = {}        # positions being closed by a limit or button, until gone
        self.positions: dict[int, Position] = {}
        self.realized = 0.0
        self.charges = 0.0             # estimated brokerage, taxes and fees on executed orders today
        self.orders_executed = 0       # chargeable (executed) orders today
        self.trades: list[dict] = []   # every closing sell today, for the summary
        self.best_trade = 0.0          # biggest profit from one closed position today
        self._trade_pnl: dict[int, float] = {}
        self._trade_net: dict[int, float] = {}      # same, after charges
        self.profit_locked: str | None = None
        self.events: list[dict] = []
        self.lock = threading.RLock()
        self._last_reprice: dict[str, float] = {}
        self._placed: dict[str, float] = {}
        self._exit_retry: dict[int, float] = {}
        self.log_path = Path(settings.log_dir) / f"{self.clock():%Y-%m-%d}.jsonl"
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        # Today's totals survive a restart, so restarting the app never resets the loss limit.
        mode = "" if settings.dry_run else "live-"     # practice and real money keep separate day totals
        self.day_path = Path(settings.log_dir) / f"day-state-{mode}{self.clock():%Y-%m-%d}.json"
        self._last_snap = None
        self._load_day()
        self.pos_path = Path(settings.log_dir) / "practice-positions.json"
        self._expiry_noted: set[int] = set()
        self._load_positions()
        self.auto = AutoBreakout(self)              # PRACTICE only; after the log folder and positions exist

    def _day_snapshot(self) -> dict:
        return {"realized": round(self.realized, 2), "charges": round(self.charges, 2),
                "orders_executed": self.orders_executed, "trades": self.trades, "best_trade": self.best_trade,
                "profit_locked": self.profit_locked, "warned": sorted(self.risk.warned),
                "entries_blocked_reason": self.risk.entries_blocked_reason, "halted": self.risk.halted,
                "backstop_hit": self.risk._backstop_hit, "past_at_start": self.risk.past_at_start,
                "rules": self.rules.snapshot()}

    def _save_day(self) -> None:
        snap = self._day_snapshot()
        if snap == self._last_snap:
            return
        tmp = self.day_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(snap, default=str), encoding="utf-8")
        tmp.replace(self.day_path)
        self._last_snap = json.loads(json.dumps(snap, default=str))

    def _load_day(self) -> None:
        try:
            d = json.loads(self.day_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        self.realized = float(d.get("realized", 0.0))
        self.charges = float(d.get("charges", 0.0))
        self.orders_executed = int(d.get("orders_executed", 0))
        self.trades = list(d.get("trades", []))
        self.best_trade = float(d.get("best_trade", 0.0))
        self.profit_locked = d.get("profit_locked")
        self.risk.warned = set(d.get("warned", []))
        self.risk.entries_blocked_reason = d.get("entries_blocked_reason")
        self.risk.halted = bool(d.get("halted", False))
        self.risk._backstop_hit = bool(d.get("backstop_hit", False))
        self.risk.past_at_start = bool(d.get("past_at_start", False))
        self.rules.load(d.get("rules"))
        self._last_snap = d
        self._event("info", f"Restored today's totals after a restart: booked ₹{self.realized:,.2f}, "
                            f"{len(self.trades)} closed trade{'s' if len(self.trades) != 1 else ''}")

    # ---- helpers ------------------------------------------------------------
    def expiry(self):
        return self.chain.current_expiry(self.clock().date())

    def spot(self) -> float | None:
        q = self.quotes.get(self.s.index_token)
        return q.ltp if q else None

    def lot_size(self) -> int:
        return self.chain.lot_size(self.expiry())

    def _log(self, kind: str, **data) -> None:
        rec = {"t": self.clock().isoformat(timespec="milliseconds"), "kind": kind,
               "mode": "practice" if self.s.dry_run else "LIVE", **data}
        with self.log_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, default=str) + "\n")

    def _event(self, level: str, msg: str) -> None:
        self.events.append({"t": self.clock().strftime("%H:%M:%S"), "level": level, "msg": msg})
        del self.events[:-200]
        self._log("event", level=level, msg=msg)

    def _refuse(self, msg: str, **ctx) -> dict:
        self._event("refused", msg)
        self._log("refused", reason=msg, **ctx)
        return {"ok": False, "error": msg}

    def mark(self, token: int) -> float | None:
        q = self.quotes.get(token)
        if not q:
            return None
        return q.bid or q.ltp

    def unrealized(self) -> float:
        total = 0.0
        for p in self.positions.values():
            m = self.mark(p.contract.token)
            if m is not None:
                total += (m - p.avg_price) * p.qty
        return total

    def day_loss(self) -> float:
        acct = self.account_pnl()
        if acct is not None:                    # the whole Kite account, including trades made in Kite itself
            return max(0.0, -(acct - self.charges))
        return max(0.0, -(self.net_realized() + self.unrealized()))

    # ---- the Kite account (LIVE) ----------------------------------------------
    def account_pnl(self) -> float | None:
        """Today's P&L on every F&O position in Kite, before charges, brought up to date with live prices."""
        if self._account is None or self.mono() - self._account_at > ACCOUNT_FRESH_S:
            return None
        total = 0.0
        for r in self._account:
            if r.get("exchange") != "NFO":
                continue
            m2m = r.get("m2m")
            total += float((r.get("pnl") if m2m is None else m2m) or 0)
            qty, last = int(r.get("quantity") or 0), r.get("last_price")
            m = self.mark(int(r.get("instrument_token") or 0)) if qty and last else None
            if m is not None:
                total += (m - float(last)) * qty * float(r.get("multiplier") or 1)
        return total

    def _kite_row(self, token: int) -> dict | None:
        """The row the app's own orders act on: same contract and same product (NRML/MIS)."""
        for r in self._account or []:
            if (r.get("exchange") == "NFO" and int(r.get("instrument_token") or 0) == token
                    and r.get("product", self.s.product) == self.s.product):
                return r
        return None

    def _kite_qty(self, token: int) -> int:
        r = self._kite_row(token)
        return max(0, int(r.get("quantity") or 0)) if r else 0

    def _read_account(self) -> bool:
        self._account_try = self.mono()
        rows = self.broker.account_rows()
        if rows is None:
            return False
        self._account, self._account_at = rows, self.mono()
        return True

    def _settling(self, token: int) -> bool:
        """Our own order is working or just filled, so Kite's quantity and ours may differ for a moment."""
        return (self.broker.working(token)
                or self.mono() - self._last_fill.get(token, -1e9) < FILL_SETTLE_S)

    def _sync_account(self) -> None:
        """LIVE: follow what is really held in Kite. Positions opened there get the app's exits; positions
        closed there are dropped, so the app never tries to sell something that is already gone."""
        if not (self.broker.live and self.s.watch_kite) or self.mono() - self._account_try < ACCOUNT_EVERY_S:
            return
        if not self._read_account():
            return
        tokens = set(self.positions) | {int(r.get("instrument_token") or 0) for r in self._account
                                        if r.get("exchange") == "NFO" and int(r.get("quantity") or 0) > 0}
        seen = {}
        for tok in tokens:
            held, p = self._kite_qty(tok), self.positions.get(tok)
            if held == (p.qty if p else 0) or self._settling(tok):
                continue
            if self._mismatch.get(tok) != held:     # act only when two reads in a row agree
                seen[tok] = held
                continue
            if p is None:
                before = set(self.positions)
                self.adopt_positions([self._kite_row(tok)])
                if set(self.positions) - before:
                    self.rules.on_opened()
            elif held < p.qty:
                self._closed_in_kite(p, held)
            else:
                extra = held - p.qty
                p.qty = held
                p.avg_price = float(self._kite_row(tok).get("average_price") or p.avg_price)
                p.stop, p.target = self._exit_levels(p.avg_price)
                p.best, p.trailing = max(p.avg_price, self.mark(tok) or 0), False
                self._event("info", f"{extra // p.contract.lot_size} more lot {p.contract.label} bought in Kite. "
                                    f"Now {held // p.contract.lot_size} lot at ₹{p.avg_price:.2f}; exits updated")
        self._mismatch = seen

    def _closed_in_kite(self, p: Position, held: int) -> None:
        """Some or all of this position was sold outside the app. The price is Kite's average for the day."""
        gone = p.qty - held
        px = float((self._kite_row(p.contract.token) or {}).get("day_sell_price") or 0) \
            or self.mark(p.contract.token) or p.avg_price
        self._event("warn", f"{gone // p.contract.lot_size} lot {p.contract.label} was closed in Kite, not by this "
                            f"app (about ₹{px:.2f}). The app has stopped managing it.")
        self._book_sale(p, gone, px, 0.0, "closed in Kite")

    def _confirmed_qty(self, p: Position) -> int:
        """How much of this position can really be sold. LIVE asks Kite just before every sell, because selling
        what is no longer held would open a short position. If Kite can't be read, the exit still goes out."""
        tok = p.contract.token
        if not self.broker.live or not self.s.watch_kite \
                or self.mono() - self._last_fill.get(tok, -1e9) < FILL_SETTLE_S:
            return p.qty
        if not self._read_account():
            return p.qty
        held = self._kite_qty(tok)
        if held < p.qty and not self.broker.working(tok):
            self._closed_in_kite(p, held)
        return min(held, p.qty)

    def go_live(self, rows: list[dict]) -> None:
        """First read of the Kite account when LIVE is switched on."""
        with self.lock:
            if self.s.watch_kite:
                self._account, self._account_at = rows, self.mono()
            self.adopt_positions(rows)
            msg = self.risk.start_past_limit(self.day_loss())
            if msg:
                self._event("danger", msg)
            self._save_day()

    def _traded_in_kite(self) -> int:
        return sum(1 for r in self._account or [] if r.get("exchange") == "NFO" and r.get("day_buy_quantity"))

    # ---- rules for new buys -----------------------------------------------------
    def market(self) -> dict:
        if self.candles is None or self.s.sideways_rule == "off":
            return {"state": "off" if self.s.sideways_rule == "off" else "unknown"}
        return market_state(self.candles.bars(1), self.spot(), self.s.sideways_window_min, self.s.sideways_threshold)

    def _planned_loss(self, c: Contract, qty: int, price: float,
                      stop_points: float | None = None) -> tuple[float, float]:
        """(loss on this contract if its stop is hit, today's loss if every open stop is hit), with this buy added.
        Without a stop the whole premium counts. stop_points: this buy's own stop, instead of the usual exits."""
        parts = [(qty, price)] + [(o.qty, o.limit) for o in self.broker.open_orders.values()
                                  if o.side == "BUY" and o.contract.token == c.token]
        p = self.positions.get(c.token)
        new_qty, new_cost = sum(q for q, _ in parts), sum(q * x for q, x in parts)
        tot, cost = new_qty + (p.qty if p else 0), new_cost + (p.qty * p.avg_price if p else 0)
        stop = (max(cost / tot - stop_points, 0.0) if stop_points is not None
                else self._exit_levels(cost / tot)[0] or 0.0)
        trade = cost - stop * tot
        now_worth = new_cost + (p.qty * (self.mark(c.token) or p.avg_price) if p else 0)
        day = self.day_loss() + max(0.0, now_worth - stop * tot)
        for q in self.positions.values():
            if q.contract.token != c.token:
                day += max(0.0, ((self.mark(q.contract.token) or q.avg_price) - (q.stop or 0.0)) * q.qty)
        for o in self.broker.open_orders.values():
            if o.side == "BUY" and o.contract.token != c.token:
                day += (o.limit - (self._exit_levels(o.limit)[0] or 0.0)) * o.qty
        return trade, day

    def _check_rules(self, c: Contract, qty: int, price: float, ignore_sideways: bool = False,
                     stop_points: float | None = None) -> None:
        reason = self.rules.stopped_today(self._traded_in_kite())
        if reason:
            raise Refused(reason)
        self.rules.check_break(self.clock())
        m = self.market()
        if m["state"] == "sideways" and self.s.sideways_rule == "block" and not ignore_sideways:
            raise Refused(f"Nifty is moving sideways between {m['low']:,.0f} and {m['high']:,.0f}. New buys open "
                          "again when it breaks out or starts trending (sideways_rule).")
        self._check_size(c, qty // c.lot_size, price, stop_points)

    def _open_buy(self, token: int) -> bool:
        return any(o.side == "BUY" and o.contract.token == token for o in self.broker.open_orders.values())

    def _check_size(self, c: Contract, lots: int, price: float, stop_points: float | None = None) -> None:
        """Refuse a buy whose planned loss is over the per-trade limit or what is left of the daily one."""
        def problem(n: int) -> str | None:
            trade, day = self._planned_loss(c, n * c.lot_size, price, stop_points)
            if self.s.max_loss_per_trade and trade > self.s.max_loss_per_trade:
                return (f"would lose about ₹{trade:,.0f} at the stop-loss, above the "
                        f"₹{self.s.max_loss_per_trade:,.0f} limit per trade")
            if self.s.max_loss_per_trade and day > self.s.daily_loss_limit:
                return (f"would take today's loss to about ₹{day:,.0f} if every stop is hit, above the "
                        f"₹{self.s.daily_loss_limit:,.0f} daily limit")
            return None

        why = problem(lots)
        if why:
            fits = next((n for n in range(lots - 1, 0, -1) if problem(n) is None), 0)
            raise Refused(f"{lots} lots {why}. " + (f"The most you can buy here now is {fits} lot{'s' if fits > 1 else ''}." if fits
                                                   else "Not even 1 lot fits."))

    def net_realized(self) -> float:
        """Booked P&L after estimated charges: what the loss limit and profit lock count."""
        return self.realized - self.charges

    def order_charges(self, side: str, qty: int, price: float) -> float:
        s, turnover = self.s, qty * price
        brokerage = s.brokerage_per_order
        exch = turnover * s.exchange_txn_pct / 100
        sebi = turnover * s.sebi_per_crore / 1e7
        stt = turnover * s.stt_sell_pct / 100 if side == "SELL" else 0.0
        stamp = turnover * s.stamp_buy_pct / 100 if side == "BUY" else 0.0
        gst = (brokerage + exch + sebi) * s.gst_pct / 100
        return round(brokerage + exch + sebi + stt + stamp + gst, 2)

    def _check_profit_lock(self) -> None:
        """Lock new entries once the profit target is booked and nothing is open."""
        lock = self.s.profit_lock
        if lock is None or self.profit_locked or self.positions:
            return
        if self.s.profit_lock_mode == "day" and self.net_realized() >= lock:
            self.profit_locked = (f"Profit target reached: ₹{self.net_realized():,.0f} booked today after charges "
                                  f"(lock at ₹{lock:,.0f}). No new entries for the rest of the day.")
        elif self.s.profit_lock_mode == "trade" and self.best_trade >= lock:
            self.profit_locked = (f"Profit target reached: one trade made ₹{self.best_trade:,.0f} "
                                  f"(lock at ₹{lock:,.0f}). No new entries for the rest of the day.")
        if self.profit_locked:
            self._event("info", self.profit_locked)

    def _pending_entries(self) -> int:
        return sum(1 for o in self.broker.open_orders.values() if o.side == "BUY")

    def _pending_sell_qty(self, token: int) -> int:
        return sum(o.qty for o in self.broker.open_orders.values()
                   if o.side == "SELL" and o.contract.token == token)

    def _exit_levels(self, entry: float) -> tuple[float | None, float | None]:
        s, t = self.s, self.s.tick_size
        stop = target = None
        if s.stop_loss_points is not None:
            stop = entry - s.stop_loss_points
        elif s.stop_loss_pct is not None:
            stop = entry * (1 - s.stop_loss_pct / 100)
        if s.target_points is not None:
            target = entry + s.target_points
        elif s.target_pct is not None:  # points win when both are set
            target = entry * (1 + s.target_pct / 100)
        return (round_to_tick(max(stop, t), t, up=False) if stop is not None else None,
                round_to_tick(target, t, up=True) if target is not None else None)

    # ---- taps --------------------------------------------------------------
    def tap(self, action: str, option_type: str) -> dict:
        """action BUY or SELL, option_type CE or PE (from separate keys)."""
        with self.lock:
            self._log("tap", action=action, option_type=option_type)
            if option_type not in ("CE", "PE") or action not in ("BUY", "SELL"):
                return self._refuse("Unknown key")
            return self._buy(option_type) if action == "BUY" else self._sell(option_type, "tap")

    def tap_contract(self, action: str, token: int, option_type: str, offset: float | None = None,
                     lots: int | None = None) -> dict:
        """One tap on a specific strike (option chain). option_type is the column tapped.
        offset: limit at last price + offset points; None prices off the bid/offer as usual."""
        with self.lock:
            self._log("tap", action=action, option_type=option_type, token=token, offset=offset, lots=lots)
            if lots is not None and not (1 <= lots <= self.s.max_lots_per_order):
                return self._refuse(f"Lots must be 1 to {self.s.max_lots_per_order} "
                                    "(max_lots_per_order in config.toml)")
            if offset is not None and (offset == 0 or abs(offset) > 50):
                return self._refuse("Price offset must be between -50 and +50 points, and not 0")
            if option_type not in ("CE", "PE") or action not in ("BUY", "SELL"):
                return self._refuse("Unknown key")
            try:
                self.chain.by_token(token)
            except KeyError:
                return self._refuse("That contract is not in today's Nifty instrument list")
            if action == "BUY":
                return self._buy(option_type, token, offset, lots)
            return self._sell(option_type, "tap", token, offset, lots)

    def _price(self, side, c, q, offset):
        if offset is None:
            return limit_price(side, q.bid, q.ask, q.ltp, c.tick_size, self.s.limit_offset_ticks,
                               self.s.price_band_pct, self.s.price_band_min_ticks)
        if q is None:
            raise PriceRejected("No live price for this contract yet")
        return offset_limit(side, q.bid, q.ask, q.ltp, c.tick_size, offset,
                            self.s.price_band_pct, self.s.price_band_min_ticks)

    @staticmethod
    def _reason(offset):
        return "tap" if offset is None else f"limit {offset:+g}"

    def _buy(self, opt: str, token: int | None = None, offset: float | None = None,
             lots: int | None = None, limit: float | None = None, reason: str | None = None,
             ignore_sideways: bool = False, stop_points: float | None = None) -> dict:
        """limit: never pay more than this. reason, ignore_sideways and stop_points: set by the automatic rules."""
        spot = self.spot()
        if spot is None:
            return self._refuse("No live Nifty price yet")
        self._check_profit_lock()
        if self.profit_locked:
            return self._refuse(self.profit_locked, option_type=opt)
        try:
            if token is None:
                c = self.chain.atm(self.expiry(), spot, opt)
            else:
                c = self.chain.by_token(token)
                if c.expiry < self.clock().date():
                    raise ValueError("That contract has expired")
            verify_type(c, opt)
            lot = c.lot_size
            if lot != self.s.expected_lot_size:
                self._event("warn", f"Kite lot size is {lot}, settings expected {self.s.expected_lot_size}. Using {lot}.")
            qty = (lots or self.s.lots_per_tap) * lot
            q = self.quotes.get(c.token)
            self.risk.check_entry(contract=c, qty=qty, quote=q,
                                  open_positions=len(self.positions) + self._pending_entries(),
                                  day_loss=self.day_loss(), now=self.clock(),
                                  wall=self.wall(), mono=self.mono())
            price = self._price("BUY", c, q, offset)
            if limit is not None:
                price = min(price, limit)
            self._check_rules(c, qty, price, ignore_sideways, stop_points)
            self.risk.record("BUY", opt, self.mono())
        except (Refused, PriceRejected, ContractTypeMismatch, ValueError) as e:
            return self._refuse(str(e), option_type=opt)
        return self._send(c, "BUY", qty, price, reason or self._reason(offset), ltp=q.ltp, bid=q.bid, ask=q.ask, spot=spot)

    def _sell(self, opt: str, reason: str, token: int | None = None, offset: float | None = None,
              lots: int | None = None) -> dict:
        held = [p for p in self.positions.values() if p.contract.option_type == opt]
        if token is not None:
            held = [p for p in held if p.contract.token == token]
            if not held:
                return self._refuse("You don't hold this contract (this tool never sells short)")
        if not held:
            kind = "CALL" if opt == "CE" else "PUT"
            return self._refuse(f"No open {kind} position to sell (this tool never sells short)")
        p = held[-1]
        free = p.qty - self._pending_sell_qty(p.contract.token)
        qty = min(free, (lots or self.s.lots_per_tap) * p.contract.lot_size)
        if qty <= 0:
            return self._refuse("A sell order for this position is already working")
        q = self.quotes.get(p.contract.token)
        try:
            verify_type(p.contract, opt)
            self.risk.check_exit(option_type=opt, quote=q, wall=self.wall(), mono=self.mono())
            price = self._price("SELL", p.contract, q, offset)
            qty = min(qty, self._confirmed_qty(p))
            if qty <= 0:
                raise Refused(f"Kite shows you no longer hold {p.contract.label}, so nothing was sent")
            self.risk.record("SELL", opt, self.mono())
        except (Refused, PriceRejected, ContractTypeMismatch) as e:
            return self._refuse(str(e), option_type=opt)
        reason = reason if offset is None else self._reason(offset)
        return self._send(p.contract, "SELL", qty, price, reason, ltp=q.ltp, bid=q.bid, ask=q.ask)

    def cancel_order(self, order_id: str) -> dict:
        with self.lock:
            o = self.broker.open_orders.get(order_id)
            if not o:
                return self._refuse("That order is no longer open")
            self.broker.cancel(order_id)
            self._log("cancel", order_id=order_id, reason="cancelled by you")
            self._event("order", f"Cancelled {o.side.lower()} {o.contract.label} at ₹{o.limit:.2f}")
            return {"ok": True}

    def _expiry_exits(self) -> None:
        """NRML positions can be carried; on expiry day sell what expires today before the close."""
        t = self.s.expiry_exit_time
        if t is None:
            return
        now = self.clock()
        if not self.cal.is_open(now) or now.time() < t:
            return
        for p in list(self.positions.values()):
            if p.contract.expiry == now.date() and self._pending_sell_qty(p.contract.token) < p.qty:
                if p.contract.token not in self._expiry_noted:
                    self._expiry_noted.add(p.contract.token)
                    self._event("warn", f"{p.contract.label} expires today: selling it at {t:%H:%M} "
                                        f"so nothing is left to exercise or expire")
                self._forced_exit(p, "expiry exit")

    def _save_positions(self) -> None:
        """Practice positions are kept on disk so NRML trades survive a restart or the next day."""
        if not self.s.dry_run:
            return                      # LIVE positions live in Kite and are picked up from there
        rows = [{"token": p.contract.token, "symbol": p.contract.tradingsymbol, "qty": p.qty, "avg": p.avg_price,
                 "stop": p.stop, "target": p.target, "trail_pct": p.trail_pct, "best": p.best,
                 "trailing": p.trailing, "buy_charges": p.buy_charges} for p in self.positions.values()]
        snap = json.dumps(rows)
        if snap == getattr(self, "_pos_snap", None):
            return
        tmp = self.pos_path.with_suffix(".tmp")
        tmp.write_text(snap, encoding="utf-8")
        tmp.replace(self.pos_path)
        self._pos_snap = snap

    def _load_positions(self) -> None:
        if not self.s.dry_run:
            return
        try:
            rows = json.loads(self.pos_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        today = self.clock().date()
        for r in rows:
            try:
                c = self.chain.by_token(int(r["token"]))
            except (KeyError, ValueError):
                c = None
            if c is None or c.tradingsymbol != r.get("symbol") or c.expiry < today:
                self._event("warn", f"Practice position {r.get('symbol')} from earlier is not in today's "
                                    f"contract list (expired?), so it was dropped")
                continue
            self.positions[c.token] = Position(c, int(r["qty"]), float(r["avg"]), r.get("stop"), r.get("target"),
                                               float(r.get("best") or r["avg"]), r.get("trail_pct"),
                                               bool(r.get("trailing")), float(r.get("buy_charges") or 0))
            self._event("info", f"Carried over practice position {c.label}: {int(r['qty']) // c.lot_size} lot "
                                f"at ₹{float(r['avg']):.2f}")
        self._pos_snap = json.dumps(rows)

    def adopt_positions(self, net_rows: list[dict]) -> list[str]:
        """Take over Nifty option positions already open in Kite (after a restart), so exits and limits apply."""
        notes = []
        with self.lock:
            for r in net_rows:
                if r.get("exchange") != "NFO" or not r.get("quantity"):
                    continue
                try:
                    c = self.chain.by_token(int(r["instrument_token"]))
                except (KeyError, ValueError):
                    notes.append(f"{r.get('tradingsymbol')}: not a Nifty option in today's list, not managed")
                    continue
                qty = int(r["quantity"])
                if qty > 0 and r.get("product", self.s.product) != self.s.product:
                    notes.append(f"{c.label}: held as {r['product']} in Kite, but the app sells as {self.s.product}. "
                                 "It is NOT managed: no stop-loss from the app. Exit it in Kite.")
                    continue
                if qty < 0:
                    notes.append(f"{c.label}: short {-qty} in Kite. The app only buys options and won't manage it.")
                    continue
                if c.token in self.positions:
                    continue
                avg = float(r.get("buy_price") or r.get("average_price") or 0)
                p = self.positions[c.token] = Position(c, qty, avg, trail_pct=self.s.trail_pct, best=avg)
                p.stop, p.target = self._exit_levels(avg)
                notes.append(f"Picked up {qty // c.lot_size} lot {c.label} at ₹{avg:.2f} from Kite; exits now apply")
            for n in notes:
                self._event("info", n)
        return notes

    def _trail(self, p: Position, mark: float) -> None:
        """Raise the stop behind the best price once the position is up trail_start_pct. Never lowers it."""
        p.best = max(p.best, mark)
        if not p.trail_pct or p.best < p.avg_price * (1 + self.s.trail_start_pct / 100):
            return
        t = p.contract.tick_size
        new = round_to_tick(p.best * (1 - p.trail_pct / 100), t, up=False)
        if p.stop is None or new > p.stop:
            if not p.trailing:
                self._event("info", f"Trailing stop on for {p.contract.label}: stop now ₹{new:.2f}, "
                                    f"{p.trail_pct:g}% below the best price ₹{p.best:.2f}")
            p.stop, p.trailing = new, True

    def set_exits(self, token: int, stop: float | None, target: float | None,
                  trail_pct: float | None) -> dict:
        """Change one position's stop-loss, target (prices) and trailing distance (%). 0 or None turns one off."""
        with self.lock:
            p = self.positions.get(token)
            if p is None:
                return self._refuse("No open position in that contract")
            m = self.mark(token)
            stop = stop or None
            target = target or None
            trail_pct = trail_pct or None
            if stop is not None and m is not None and stop >= m:
                return self._refuse(f"Stop-loss must be below the current bid ₹{m:.2f}")
            if target is not None and m is not None and target <= m:
                return self._refuse(f"Target must be above the current bid ₹{m:.2f}")
            if trail_pct is not None and not (0 < trail_pct < 100):
                return self._refuse("Trailing stop must be between 0 and 100%")
            t = p.contract.tick_size
            p.stop = round_to_tick(stop, t, up=False) if stop is not None else None
            p.target = round_to_tick(target, t, up=True) if target is not None else None
            p.trail_pct, p.trailing = trail_pct, False
            self._log("set_exits", token=token, stop=p.stop, target=p.target, trail_pct=trail_pct)
            self._event("info", f"Exits for {p.contract.label}: stop {('₹%.2f' % p.stop) if p.stop else 'off'}, "
                                f"target {('₹%.2f' % p.target) if p.target else 'off'}, "
                                f"trailing {f'{trail_pct:g}%' if trail_pct else 'off'}")
            return {"ok": True, "stop": p.stop, "target": p.target, "trail_pct": p.trail_pct}

    def _forced_exit(self, p: Position, reason: str) -> Order | None:
        """Exit for stop-loss, target, kill switch, auto-sell: no band check, must go."""
        # Your own waiting sells (S +1..+10) would hold the lots back: cancel them first.
        for oid, o in list(self.broker.open_orders.items()):
            if o.side == "SELL" and o.contract.token == p.contract.token and o.reason.startswith("limit"):
                self.broker.cancel(oid)
                self._log("cancel", order_id=oid, reason=f"replaced by {reason}")
                self._event("order", f"Cancelled waiting sell {o.contract.label} at ₹{o.limit:.2f} ({reason})")
        free = p.qty - self._pending_sell_qty(p.contract.token)
        if free <= 0 or self.mono() < self._exit_retry.get(p.contract.token, 0):
            return None                   # already selling, or the last exit was refused: retry every 5 s
        free = min(free, self._confirmed_qty(p))
        if free <= 0:
            return None
        q = self.quotes.get(p.contract.token)
        ref = (q.bid or q.ltp) if q else p.avg_price
        price = round_to_tick(max(ref - 2 * p.contract.tick_size, p.contract.tick_size),
                              p.contract.tick_size, up=False)
        res = self._send(p.contract, "SELL", free, price, reason,
                         ltp=q.ltp if q else None, bid=q.bid if q else None)
        if not res.get("ok"):
            self._exit_retry[p.contract.token] = self.mono() + 5
            self._event("danger", f"Could not send the {reason} exit for {p.contract.label}: {res.get('error')}. "
                                  f"Retrying every 5 s. Exit it in Kite yourself if this keeps failing.")
        return res.get("order")

    def _send(self, c: Contract, side: str, qty: int, price: float, reason: str, **ctx) -> dict:
        try:
            o = self.broker.place(c, side, qty, price, reason)
        except BrokerRejected as e:
            self._log("rejected", side=side, symbol=c.tradingsymbol, qty=qty, limit=price, reason=reason, error=str(e))
            return self._refuse(str(e))
        self._log("order", order_id=o.order_id, side=side, symbol=c.tradingsymbol, qty=qty,
                  limit=price, reason=reason, kite_params=o.params, **ctx)
        verb = "Buy" if side == "BUY" else "Sell"
        lots = qty // c.lot_size
        self._event("order", f"{'[PRACTICE] ' if self.s.dry_run else '[LIVE] '}{verb} {lots} lot "
                             f"{c.label} limit ₹{price:.2f} ({reason})")
        if o.status == "COMPLETE":
            self._on_fill(o)
        else:
            self._last_reprice[o.order_id] = self._placed[o.order_id] = self.mono()
        return {"ok": True, "order": o, "order_id": o.order_id, "status": o.status}

    def _on_fill(self, o: Order) -> None:
        c, px = o.contract, o.fill_price
        lots = o.qty // c.lot_size
        self._log("fill", order_id=o.order_id, side=o.side, symbol=c.tradingsymbol, qty=o.qty,
                  price=px, limit=o.limit, slippage_vs_limit=round(px - o.limit, 2))
        fee = self.order_charges(o.side, o.qty, px)
        self.charges += fee
        self.orders_executed += 1
        self._last_fill[c.token] = self.mono()
        if o.side == "BUY":
            p = self.positions.get(c.token)
            if p is None:
                self.rules.on_opened()
            if p:
                p.avg_price = (p.avg_price * p.qty + px * o.qty) / (p.qty + o.qty)
                p.qty += o.qty
            else:
                p = self.positions[c.token] = Position(c, o.qty, px, trail_pct=self.s.trail_pct)
            p.buy_charges += fee
            p.stop, p.target = self._exit_levels(p.avg_price)
            p.best, p.trailing = max(p.best, px), False
            self._event("fill", f"Bought {lots} lot {c.label}, at ₹{px:.2f}")
        else:
            p = self.positions.get(c.token)
            if p is None or p.qty < o.qty:
                self._event("danger", f"Sold {lots} lot {c.label}, more than the app thought you held. "
                                      "Check your Kite positions for a short position now.")
                if p is None:
                    return
            pnl = self._book_sale(p, o.qty, px, fee, o.reason)
            self._event("fill", f"Sold {lots} lot {c.label}, at ₹{px:.2f} "
                                f"({'profit' if pnl >= 0 else 'loss'} ₹{abs(pnl):,.2f})")

    def _book_sale(self, p: Position, qty: int, px: float, fee: float, reason: str) -> float:
        """Record a sale of part or all of a position. Returns its P&L before charges."""
        c = p.contract
        pnl = (px - p.avg_price) * qty
        self.realized += pnl
        share = p.buy_charges * min(1.0, qty / p.qty)
        p.buy_charges -= share
        trade_fee = round(share + fee, 2)
        self.trades.append({"t": self.clock().strftime("%H:%M:%S"), "label": c.label,
                            "option_type": c.option_type, "lots": qty // c.lot_size, "entry": round(p.avg_price, 2),
                            "exit": px, "pnl": round(pnl, 2), "charges": trade_fee,
                            "net": round(pnl - trade_fee, 2),
                            "pnl_pct": round((px / p.avg_price - 1) * 100, 2) if p.avg_price else None,
                            "reason": reason})
        self._trade_pnl[c.token] = self._trade_pnl.get(c.token, 0.0) + pnl
        self._trade_net[c.token] = self._trade_net.get(c.token, 0.0) + pnl - trade_fee
        p.qty -= qty
        if p.qty <= 0:
            del self.positions[c.token]
            self._must_exit.pop(c.token, None)
            self.best_trade = max(self.best_trade, self._trade_pnl.pop(c.token))
            self.rules.on_closed(self._trade_net.pop(c.token), self.clock())
            self._check_profit_lock()
        return pnl

    def _exit_until_gone(self, p: Position, reason: str) -> Order | None:
        """Forced exit that monitor() keeps trying if Kite refuses it."""
        self._must_exit[p.contract.token] = reason
        return self._forced_exit(p, reason)

    def _exit_waiting(self, p: Position) -> bool:
        """An exit is already working, or was just refused and will be retried shortly."""
        # Your own waiting limit sells don't count: a stop-loss cancels and replaces those.
        working = sum(o.qty for o in self.broker.open_orders.values()
                      if o.side == "SELL" and o.contract.token == p.contract.token and not o.reason.startswith("limit"))
        return (working >= p.qty
                or self.mono() < self._exit_retry.get(p.contract.token, 0))

    # ---- kill switch and monitor -------------------------------------------
    def close_all(self, option_type: str | None = None) -> dict:
        """Exit every CALL, every PUT, or everything, and cancel matching unfilled buys.
        Unlike the kill switch's loss limit, trading stays allowed afterwards."""
        with self.lock:
            what = {"CE": "CALLs", "PE": "PUTs", None: "positions"}[option_type]
            self._log("close_all", option_type=option_type)
            if self.range.on and option_type in (None, self.range.contract.option_type):
                self.range.stop("you closed positions")
            self.auto.skip_today("you closed positions")
            n = 0
            for oid, o in list(self.broker.open_orders.items()):
                if o.side == "BUY" and option_type in (None, o.contract.option_type):
                    self.broker.cancel(oid)
                    self._event("order", f"Cancelled unfilled buy {o.contract.label}")
            for p in list(self.positions.values()):
                if option_type in (None, p.contract.option_type):
                    if self._exit_until_gone(p, f"close all {what}"):
                        n += 1
            if not n:
                return self._refuse(f"No open {what} to close")
            self._event("warn", f"Closing all {what}: {n} sell order{'s' if n > 1 else ''} sent")
            return {"ok": True, "closing": n}

    def kill_switch(self) -> dict:
        with self.lock:
            self._log("kill_switch")
            self.range.stop("kill switch pressed")
            self.auto.stop("kill switch pressed")
            for oid, o in list(self.broker.open_orders.items()):
                if o.side == "BUY":
                    self.broker.cancel(oid)
                    self._event("order", f"Cancelled unfilled buy {o.contract.label}")
            for p in list(self.positions.values()):
                self._exit_until_gone(p, "kill switch")
            self._event("warn", "Kill switch pressed: cancelled open buys and exiting all positions")
            return {"ok": True}

    def monitor(self) -> None:
        """Run every ~0.5s: fills, stop-loss/target, loss limits, re-pricing exits."""
        with self.lock:
            for o in self.broker.poll():
                self._on_fill(o)
            for level, msg in self.broker.notes():
                self._event(level, msg)
            for tok in self.broker.rejected_sells():
                self._exit_retry[tok] = self.mono() + 5     # don't hammer Kite with the same refused exit
                self._account_try = -1e9                    # and look at what is really held
            self._sync_account()
            self._expiry_exits()
            for tok, why in list(self._must_exit.items()):
                if tok in self.positions:
                    self._forced_exit(self.positions[tok], why)
            self.range.step()
            self._auto_step()
            # stop-loss and target
            for p in list(self.positions.values()):
                m = self.mark(p.contract.token)
                if m is None:
                    continue
                self._trail(p, m)
                if self._exit_waiting(p):
                    continue
                if p.stop is not None and m <= p.stop:
                    why = "trailing stop" if p.trailing else "stop-loss"
                    self._event("warn", f"{why.capitalize()} hit on {p.contract.label} (₹{m:.2f} ≤ ₹{p.stop:.2f})")
                    self._forced_exit(p, why)
                elif p.target is not None and m >= p.target:
                    self._event("info", f"Target hit on {p.contract.label} (₹{m:.2f} ≥ ₹{p.target:.2f})")
                    self._forced_exit(p, "target")
            # day loss
            for kind, msg in self.risk.evaluate(self.day_loss()):
                self._event("danger" if kind == "squareoff" else "warn", msg)
                if kind == "squareoff":
                    for oid, o in list(self.broker.open_orders.items()):
                        if o.side == "BUY":
                            self.broker.cancel(oid)
                    why = "kill switch" if "Kill switch" in msg else "auto-sell"
                    for p in list(self.positions.values()):
                        self._exit_until_gone(p, why)
            # re-price working exits every second until filled; cancel buys that didn't fill
            now = self.mono()
            for oid, o in list(self.broker.open_orders.items()):
                if (o.side == "BUY" and o.reason in ("tap", "range buy", AUTO_REASON)
                        and now - self._placed.get(oid, now) >= self.s.entry_order_timeout_s):
                    self.broker.cancel(oid)
                    self._log("cancel", order_id=oid, reason="entry not filled in time")
                    self._event("warn", f"Buy {o.contract.label} at ₹{o.limit:.2f} didn't fill in "
                                        f"{self.s.entry_order_timeout_s:g}s, so it was cancelled")
            for oid, o in list(self.broker.open_orders.items()):
                # your own limit orders (chain -10..+10) wait at your price; exits get re-priced
                if (o.side == "SELL" and not o.reason.startswith("limit")
                        and now - self._last_reprice.get(oid, 0) >= 1.0):
                    q = self.quotes.get(o.contract.token)
                    if q and q.bid:
                        t = o.contract.tick_size
                        new = round_to_tick(max(q.bid - 2 * t, t), t, up=False)
                        if new != o.limit:
                            self.broker.modify(oid, new)
                            self._log("modify", order_id=oid, limit=new)
                    self._last_reprice[oid] = now
            for o in self.broker.poll():
                self._on_fill(o)
            self._save_day()
            self._save_positions()

    def _auto_step(self) -> None:
        """A fault in the automatic trader must never stop the stop-losses below it in monitor()."""
        try:
            self.auto.step()
        except Exception as e:
            self.auto.on, self.auto.status = False, f"Off: error ({e})"
            self._event("danger", f"Auto breakout turned itself off after an error: {e!r}")

    # ---- state for the screen ----------------------------------------------
    def state(self) -> dict:
        with self.lock:
            now = self.clock()
            spot = self.spot()
            try:
                exp = self.expiry()
                lot = self.chain.lot_size(exp)
            except ValueError:
                exp, lot = None, None
            atm = {}
            if spot is not None and exp:
                for opt in ("CE", "PE"):
                    c = self.chain.atm(exp, spot, opt)
                    q = self.quotes.get(c.token)
                    atm[opt] = {"label": c.label, "symbol": c.tradingsymbol, "strike": c.strike,
                                "ltp": q.ltp if q else None, "bid": q.bid if q else None,
                                "ask": q.ask if q else None}
            cols = {"CE": [], "PE": []}
            for p in self.positions.values():
                m = self.mark(p.contract.token)
                q = self.quotes.get(p.contract.token)
                cols[p.contract.option_type].append({
                    "token": p.contract.token, "option_type": p.contract.option_type,
                    "symbol": p.contract.tradingsymbol,
                    "chg_pct": round((q.ltp - q.close) / q.close * 100, 2) if q and q.close else None,
                    "label": p.contract.label, "qty": p.qty, "lots": p.qty // p.contract.lot_size,
                    "avg": p.avg_price, "mark": m, "ltp": q.ltp if q else None, "stop": p.stop, "target": p.target,
                    "best": p.best, "trail_pct": p.trail_pct, "trailing": p.trailing,
                    "pnl_pct": round((m / p.avg_price - 1) * 100, 2) if m is not None else None,
                    "pnl": round((m - p.avg_price) * p.qty, 2) if m is not None else None})
            q_idx = self.quotes.get(self.s.index_token)
            banners = []
            if exp and exp == now.date():
                banners.append(f"Expiry day. New entries stop at {self.s.expiry_day_cutoff:%H:%M}.")
            if not self.cal.is_open(now):
                if self.cal.is_trading_day(now.date()):
                    banners.append("Market closed right now. View only.")
                else:
                    banners.append(f"Market closed today. Next trading day "
                                   f"{self.cal.next_trading_day(now.date()):%a %d %b}. View only.")
            w = self.cal.holiday_list_warning(now.date())
            if w:
                banners.append(w)
            until = self.rules.break_until(now)
            if until:
                banners.append(f"Break after a losing trade: new buys open again at {until:%H:%M:%S}.")
            market = self.market()
            if market["state"] == "sideways":
                banners.append(f"Nifty is moving sideways between {market['low']:,.0f} and {market['high']:,.0f}."
                               + (" New buys are blocked until it breaks out." if self.s.sideways_rule == "block"
                                  else " Consider waiting for a breakout."))
            acct, in_kite = self.account_pnl(), self._traded_in_kite()
            if self.s.stop_loss_points is None and self.s.stop_loss_pct is None:
                banners.append("No stop-loss set. Set stop_loss_points in config.toml.")
            return {
                "mode": "PRACTICE" if self.s.dry_run else "LIVE",
                "now": now.strftime("%a %d %b %H:%M:%S"),
                "market_open": self.cal.is_open(now),
                "spot": spot, "price_age": round(self.wall() - q_idx.ts, 1) if q_idx else None,
                "expiry": exp.strftime("%a %d %b") if exp else None,
                "days_left": self.cal.trading_days_left(now.date(), exp) if exp else None,
                "lot_size": lot, "lots_per_tap": self.s.lots_per_tap,
                "max_lots": self.s.max_lots_per_order, "atm": atm,
                "positions": cols, "realized": round(self.realized, 2),
                "charges": round(self.charges, 2), "orders_executed": self.orders_executed,
                "net_realized": round(self.net_realized(), 2),
                "exit_rules": {"stop_loss_pct": self.s.stop_loss_pct, "target_pct": self.s.target_pct,
                               "stop_loss_points": self.s.stop_loss_points, "target_points": self.s.target_points,
                               "trail_pct": self.s.trail_pct, "trail_start_pct": self.s.trail_start_pct},
                "unrealized": round(self.unrealized(), 2), "day_loss": round(self.day_loss(), 2),
                "limits": {"daily_loss_limit": self.s.daily_loss_limit,
                           "daily_loss_action": self.s.daily_loss_action,
                           "warn_levels": self.s.warn_levels,
                           "auto_squareoff_loss": self.s.auto_squareoff_loss,
                           "capital": self.s.capital},
                "entries_blocked": (self.risk.entries_blocked_reason or self.profit_locked
                                    or self.rules.stopped_today(in_kite)),
                "rules": {"trades": max(self.rules.opened, in_kite), "max_trades": self.s.max_trades_per_day,
                          "losses_in_row": self.rules.losses_in_row, "max_losses_in_row": self.s.max_losses_in_row,
                          "break_until": until.strftime("%H:%M:%S") if until else None,
                          "max_loss_per_trade": self.s.max_loss_per_trade,
                          "sideways_rule": self.s.sideways_rule, "market": market},
                "range": self.range.state(),
                "auto": self.auto.state(),
                "kite_day_pnl": round(acct, 2) if acct is not None else None,
                "trades": self.trades[-50:][::-1],
                "summary": {"closed": len(self.trades),
                            "wins": sum(1 for t in self.trades if t.get("net", t["pnl"]) > 0),
                            "losses": sum(1 for t in self.trades if t.get("net", t["pnl"]) <= 0),
                            "best": max((t["pnl"] for t in self.trades), default=None),
                            "worst": min((t["pnl"] for t in self.trades), default=None)},
                "halted": self.risk.halted, "profit_lock": self.s.profit_lock,
                "banners": banners, "events": self.events[-40:][::-1],
                "open_orders": [{"id": o.order_id, "side": o.side, "label": o.contract.label,
                                 "qty": o.qty, "limit": o.limit, "reason": o.reason}
                                for o in self.broker.open_orders.values()],
            }
