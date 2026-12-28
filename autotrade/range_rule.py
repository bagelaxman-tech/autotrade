"""Range rule: buy one option near a low price, sell it at a higher one, and repeat.

PRACTICE only. It is off until you start it, and off again after a restart. Every buy goes through the same
checks as a tap, plus the loss rules, and gets the app's normal stop-loss. If a trade ends any other way than
at the sell price (stop-loss, kill switch, your own sell), the range is taken as broken and the rule stops.
"""
from __future__ import annotations

from .risk import Refused

RETRY_S = 5.0
REASON = "range buy"


class RangeRule:
    def __init__(self, engine):
        self.e = engine
        self.on = False
        self.contract = None
        self.buy = self.sell = 0.0
        self.lots = self.rounds = 0
        self.buy_when_sideways = False
        self.status = "Off"
        self._holding = 0            # quantity bought by this rule and still open
        self._next_try = 0.0

    def start(self, strike: int, option_type: str, buy: float, sell: float, qty: int,
              buy_when_sideways: bool) -> dict:
        e = self.e
        with e.lock:
            if not e.s.dry_run:
                return e._refuse("The range rule works in PRACTICE only for now. It never sends real orders.")
            if self.on:
                return e._refuse("The range rule is already running. Stop it first.")
            c = e.chain._by_key.get((e.expiry(), strike, option_type))
            if c is None:
                return e._refuse(f"{strike} {option_type} is not in the nearest expiry's list")
            stop = e._exit_levels(buy)[0] if buy > 0 else None
            if not 0 < buy < sell:
                return e._refuse("The sell price must be above the buy price")
            if stop is None:
                return e._refuse("The range rule needs a stop-loss (stop_loss_pct in config.toml)")
            if qty <= 0 or qty % c.lot_size:
                return e._refuse(f"Quantity must be a multiple of {c.lot_size}")
            if c.token in e.positions or e._open_buy(c.token):
                return e._refuse(f"You already hold or are buying {c.label}. Close it first.")
            lots = qty // c.lot_size
            try:
                e._check_size(c, lots, buy)
            except Refused as err:
                return e._refuse(str(err))
            if lots > e.s.max_lots_per_order:
                return e._refuse(f"{lots} lots is above the {e.s.max_lots_per_order} lots allowed per order "
                                 "(max_lots_per_order)")
            self.contract, self.buy, self.sell, self.lots = c, buy, sell, lots
            self.buy_when_sideways = buy_when_sideways
            self.rounds = self._holding = 0
            self._next_try = 0.0
            self.on, self.status = True, f"Waiting for ₹{buy:.2f}"
            e._event("info", f"Range rule started: {lots} lot {c.label}, buy near ₹{buy:.2f}, sell at ₹{sell:.2f}, "
                             f"stop-loss ₹{stop:.2f}")
            return {"ok": True}

    def stop(self, why: str = "stopped by you") -> dict:
        """No more buys. An open position stays open with its stop-loss and target."""
        e = self.e
        with e.lock:
            if self.on:
                self.on, self.status = False, f"Off: {why}"
                for oid, o in list(e.broker.open_orders.items()):
                    if o.reason == REASON:
                        e.broker.cancel(oid)
                e._event("warn", f"Range rule off: {why}")
            return {"ok": True}

    def step(self) -> None:
        """Called by the engine's monitor on every tick."""
        if not self.on:
            return
        e, c = self.e, self.contract
        p = e.positions.get(c.token)
        if p is not None:
            if p.qty > self._holding:        # new fill: sell at the range's price, not the usual target
                p.target = self.sell
            self._holding = p.qty
            self.status = f"Holding {p.qty // c.lot_size} lot, selling at ₹{self.sell:.2f}"
            return
        if self._holding:
            self._holding = 0
            last = next((t["reason"] for t in reversed(e.trades) if t["label"] == c.label), "")
            if last != "target":
                self.stop(f"the last trade ended by {last or 'something else'}, so the range is broken")
                return
            self.rounds += 1
        done = (e.risk.entries_blocked_reason or e.profit_locked or e.rules.stopped_today(e._traded_in_kite()))
        if done:
            self.stop(done)
            return
        now = e.clock()
        if not e.cal.is_open(now):
            self.stop("the market is closed")
            return
        if c.expiry < now.date() or c.expiry == now.date() and now.time() >= e.s.expiry_day_cutoff:
            self.stop("too close to expiry for new buys")
            return
        if e._open_buy(c.token):
            self.status = "Buying"
            return
        q = e.quotes.get(c.token)
        if q is None or not q.ask:
            self.status = "Waiting for a price"
            return
        if not self.buy - e.s.range_zone <= q.ask <= self.buy:
            self.status = f"Waiting for ₹{self.buy:.2f} (offer is ₹{q.ask:.2f})"
            return
        if e.mono() < self._next_try:
            return
        self._next_try = e.mono() + RETRY_S
        try:
            e._check_rules(c, self.lots * c.lot_size, self.buy, ignore_sideways=self.buy_when_sideways)
        except Refused as err:
            self.status = f"Waiting: {err}"
            return
        r = e._buy(c.option_type, c.token, lots=self.lots, limit=self.buy, reason=REASON,
                   ignore_sideways=self.buy_when_sideways)
        self.status = "Buying" if r["ok"] else f"Waiting: {r['error']}"

    def state(self) -> dict:
        s = self.e.s
        c = self.contract if self.on else None
        return {"on": self.on, "status": self.status, "rounds": self.rounds, "practice_only": True,
                "strike": c.strike if c else s.range_strike, "option_type": c.option_type if c else s.range_type,
                "buy": self.buy if c else s.range_buy, "sell": self.sell if c else s.range_sell,
                "qty": self.lots * c.lot_size if c else s.range_qty, "buy_when_sideways": self.buy_when_sideways}
