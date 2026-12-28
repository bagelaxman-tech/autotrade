"""Where orders go.

DryRunBroker (practice, the default) logs the order it would have placed and
fills it from live prices. Nothing is sent to Kite.

KiteBroker (LIVE) sends real LIMIT orders to Kite. It is only used after you
log in with Kite and switch to LIVE on screen, which needs the book to be flat.
Kite only accepts API orders from the static IP registered on its developer
console; a rejection says so in plain words.
"""
from __future__ import annotations

import itertools
import time
from dataclasses import dataclass, field

from .instruments import Contract
from .market import QuoteStore


@dataclass
class Order:
    order_id: str
    contract: Contract
    side: str          # BUY / SELL
    qty: int
    limit: float
    reason: str        # "tap", "stop-loss", "target", "kill switch", "auto-sell"
    status: str = "OPEN"   # OPEN / COMPLETE / CANCELLED
    fill_price: float | None = None
    params: dict = field(default_factory=dict)


class DryRunBroker:
    live = False

    def __init__(self, quotes: QuoteStore, product: str = "MIS", slippage=None):
        """slippage: optional callable(order) -> adverse ticks, to make practice fills realistic."""
        self.quotes = quotes
        self.product = product
        self.slippage = slippage
        self._ids = itertools.count(1)
        self.open_orders: dict[str, Order] = {}

    def kite_params(self, c: Contract, side: str, qty: int, limit: float) -> dict:
        """Exactly what kite.place_order would receive in live mode."""
        return {
            "variety": "regular", "exchange": "NFO", "tradingsymbol": c.tradingsymbol,
            "transaction_type": side, "quantity": qty, "product": self.product,
            "order_type": "LIMIT", "price": limit, "validity": "DAY",
        }

    def place(self, c: Contract, side: str, qty: int, limit: float, reason: str) -> Order:
        o = Order(f"DRY-{next(self._ids):05d}", c, side, qty, limit, reason,
                  params=self.kite_params(c, side, qty, limit))
        self._try_fill(o)
        if o.status == "OPEN":
            self.open_orders[o.order_id] = o
        return o

    def _try_fill(self, o: Order) -> None:
        q = self.quotes.get(o.contract.token)
        if not q:
            return
        slip = (self.slippage(o) if self.slippage else 0) * o.contract.tick_size
        if o.side == "BUY" and q.ask:
            px = round(q.ask + slip, 2)   # the offer may move up before the order lands
            if o.limit >= px:             # otherwise it rests at the limit, unfilled
                o.status, o.fill_price = "COMPLETE", px
        elif o.side == "SELL" and q.bid:
            px = round(q.bid - slip, 2)
            if o.limit <= px:
                o.status, o.fill_price = "COMPLETE", px

    def poll(self) -> list[Order]:
        """Fill resting orders the market has reached. Returns newly filled orders."""
        filled = []
        for oid, o in list(self.open_orders.items()):
            self._try_fill(o)
            if o.status == "COMPLETE":
                filled.append(self.open_orders.pop(oid))
        return filled

    def modify(self, order_id: str, limit: float) -> None:
        o = self.open_orders[order_id]
        o.limit = limit
        o.params["price"] = limit

    def cancel(self, order_id: str) -> None:
        o = self.open_orders.pop(order_id, None)
        if o:
            o.status = "CANCELLED"

    def notes(self) -> list[tuple[str, str]]:
        return []

    def rejected_sells(self) -> list[int]:
        return []

    def account_rows(self) -> list[dict] | None:
        return None      # practice has no Kite account to compare with


class BrokerRejected(Exception):
    """Kite refused the order. The message is written for the trader."""


def plain_kite_error(e: Exception) -> str:
    name, msg = type(e).__name__, str(e)
    low = msg.lower()
    if "ip" in low and ("configured" in low or "allowed" in low or "whitelist" in low):
        return ("Kite refused: this computer's internet IP isn't registered for your Kite app. It may have "
                "changed. Add the current IP on the Kite developer console, then tap again.")
    if name == "TokenException" or "token" in low and ("expired" in low or "invalid" in low):
        return "Kite login has expired. Log in with Kite again, then tap again."
    if "margin" in low or "insufficient" in low or "funds" in low:
        return f"Kite refused: not enough funds or margin. ({msg})"
    if "not open" in low or "market" in low and "closed" in low:
        return f"Kite refused: the market is closed. ({msg})"
    if name in ("NetworkException", "ConnectionError", "Timeout", "ReadTimeout"):
        return "Couldn't reach Kite (network). Nothing was placed. Check the internet and tap again."
    return f"Kite refused the order: {msg}"


class KiteBroker:
    """Real orders through Kite Connect. Same interface as DryRunBroker."""
    live = True
    MAX_MODIFY = 20          # Zerodha caps modifications per order; stop re-pricing well before

    def __init__(self, kite, product: str = "MIS", poll_every: float = 0.7, clock=time.monotonic):
        self.kite, self.product = kite, product
        self.poll_every, self.clock = poll_every, clock
        self._orders: dict[str, Order] = {}      # every order we still need to watch, incl. cancel-requested
        self._cancelling: set[str] = set()
        self._filled: dict[str, tuple[int, float]] = {}   # order id -> (filled qty, average price) seen so far
        self._mods: dict[str, int] = {}
        self._notes: list[tuple[str, str]] = []
        self._last_poll = -1e9
        self._rejected_sells: list[int] = []     # tokens whose sell Kite rejected after accepting it
        self._account_down = False

    @property
    def open_orders(self) -> dict[str, Order]:
        """Orders still working at Kite that we have not asked to cancel."""
        return {k: o for k, o in self._orders.items() if k not in self._cancelling}

    def kite_params(self, c: Contract, side: str, qty: int, limit: float) -> dict:
        return {
            "variety": "regular", "exchange": "NFO", "tradingsymbol": c.tradingsymbol,
            "transaction_type": side, "quantity": qty, "product": self.product,
            "order_type": "LIMIT", "price": limit, "validity": "DAY", "tag": "autotrade",
        }

    def place(self, c: Contract, side: str, qty: int, limit: float, reason: str) -> Order:
        params = self.kite_params(c, side, qty, limit)
        try:
            oid = str(self.kite.place_order(**params))
        except Exception as e:
            raise BrokerRejected(plain_kite_error(e)) from e
        o = Order(oid, c, side, qty, limit, reason, params=params)
        self._orders[oid] = o
        self._last_poll = -1e9          # look at it on the next poll
        return o

    def poll(self) -> list[Order]:
        """New fills since the last look, as Orders whose qty is just the newly filled part."""
        if not self._orders or self.clock() - self._last_poll < self.poll_every:
            return []
        self._last_poll = self.clock()
        try:
            rows = {str(r["order_id"]): r for r in self.kite.orders()}
        except Exception as e:
            self._notes.append(("warn", f"Couldn't read the Kite order book: {plain_kite_error(e)}"))
            return []
        fills = []
        for oid, o in list(self._orders.items()):
            r = rows.get(oid)
            if r is None:
                continue
            got = int(r.get("filled_quantity") or 0)
            avg = float(r.get("average_price") or 0)
            prev_q, prev_avg = self._filled.get(oid, (0, 0.0))
            if got > prev_q and avg > 0:
                new_q = got - prev_q
                px = round((avg * got - prev_avg * prev_q) / new_q, 2)
                fills.append(Order(oid, o.contract, o.side, new_q, o.limit, o.reason, "COMPLETE", px, o.params))
                self._filled[oid] = (got, avg)
            status = r.get("status")
            if status == "COMPLETE":
                o.status = "COMPLETE"
                self._drop(oid)
            elif status in ("REJECTED", "CANCELLED"):
                o.status = status
                if status == "REJECTED":
                    if o.side == "SELL":
                        self._rejected_sells.append(o.contract.token)
                    self._notes.append(("refused", plain_kite_error(Exception(r.get("status_message") or "rejected"))
                                        + f" ({o.side} {o.contract.label})"))
                elif oid not in self._cancelling:
                    self._notes.append(("warn", f"Kite cancelled {o.side} {o.contract.label}: "
                                                f"{r.get('status_message') or 'no reason given'}"))
                self._drop(oid)
        return fills

    def _drop(self, oid: str) -> None:
        self._orders.pop(oid, None)
        self._cancelling.discard(oid)
        self._mods.pop(oid, None)

    def modify(self, order_id: str, limit: float) -> None:
        o = self._orders.get(order_id)
        if o is None or order_id in self._cancelling:
            return
        n = self._mods.get(order_id, 0)
        if n >= self.MAX_MODIFY:
            return
        try:
            self.kite.modify_order(variety="regular", order_id=order_id, price=limit)
            self._mods[order_id] = n + 1
            o.limit = o.params["price"] = limit
        except Exception as e:
            self._notes.append(("warn", f"Couldn't re-price {o.contract.label}: {plain_kite_error(e)}"))

    def cancel(self, order_id: str) -> None:
        if order_id not in self._orders or order_id in self._cancelling:
            return
        self._cancelling.add(order_id)      # keep watching it: a fill can still arrive before the cancel lands
        try:
            self.kite.cancel_order(variety="regular", order_id=order_id)
        except Exception as e:
            self._notes.append(("warn", f"Cancel may not have gone through: {plain_kite_error(e)}"))
        self._last_poll = -1e9

    def notes(self) -> list[tuple[str, str]]:
        out, self._notes = self._notes, []
        return out

    def rejected_sells(self) -> list[int]:
        out, self._rejected_sells = self._rejected_sells, []
        return out

    def working(self, token: int) -> bool:
        """Any order of ours on this contract that could still fill, including ones being cancelled."""
        return any(o.contract.token == token for o in self._orders.values())

    def account_rows(self) -> list[dict] | None:
        """Every net position in the Kite account today (closed ones too), or None if it can't be read."""
        try:
            rows = list(self.kite.positions()["net"])
        except Exception as e:
            if not self._account_down:           # say it once, not every few seconds
                self._notes.append(("warn", f"Couldn't read your Kite positions: {plain_kite_error(e)}"))
            self._account_down = True
            return None
        self._account_down = False
        return rows
