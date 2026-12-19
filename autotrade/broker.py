"""Where orders go.

This build has only the practice (dry-run) broker: it logs the order it would
have placed and simulates the fill from live prices. Nothing is sent to Kite.
A live broker that sends orders through the Mumbai static-IP relay comes in
phases 4 and 5 of the build plan.
"""
from __future__ import annotations

import itertools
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
