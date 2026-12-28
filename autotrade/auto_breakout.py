"""Automatic first-hour breakout trades. PRACTICE only: it never sends a real order.

Once a day, on live prices:
  1. 9:15 to 10:15: note Nifty's high and low.
  2. After that, the first time Nifty goes above the high it buys the at-the-money CALL of the nearest expiry;
     below the low, the PUT. One trade a day, none after 15:00.
  3. Stop-loss a fixed number of points under the entry (auto_stop_points). No target.
  4. Whatever is still open is sold at 15:15.

These are the rules tested in tools/strategy_compare.py, where the result was too close to zero to call. The
point of running it in practice is to collect a fair record, so every day is written down, including days
without a trade. Every buy passes the same checks and loss rules as a tap. The sideways rule is skipped,
because leaving the first hour's range is this rule's own signal.

It stays on across restarts and days until you turn it off, but only while the app is running and logged in.
"""
from __future__ import annotations

import csv
import json
from datetime import date, datetime, time
from pathlib import Path

RANGE_FROM, RANGE_TO = time(9, 15), time(10, 15)
LAST_ENTRY, EXIT_AT = time(15, 0), time(15, 15)
RANGE_MIN = 60
MIN_BARS = 55               # minutes of the first hour that must be known
WATCH_GAP_S = 60            # not watching for longer than this: check whether the breakout was missed
ENTRY_WINDOW_S = 120        # keep trying to buy for this long after the breakout, then let it go
RETRY_S = 5.0
REASON = "auto breakout"
COLUMNS = ["date", "contract", "entry_time", "entry", "exit_time", "exit", "exit_reason", "before_charges",
           "charges", "net", "note", "range_low", "range_high"]


class AutoBreakout:
    def __init__(self, engine):
        self.e = engine
        self.on = False
        self.status = "Off"
        self.day: str | None = None         # the day `done` and `signal` belong to
        self.done: str | None = None        # why there is no (more) trading today
        self.signal: dict | None = None     # {"opt", "at"} once Nifty has left the range
        self.trade: dict | None = None      # the open or pending trade
        self.rows: list[dict] = []          # one per finished day
        self.low = self.high = None
        self._watched_at: float | None = None
        self._next_try = 0.0
        self._csv_due = False
        self.use_files("")

    # ---- files ---------------------------------------------------------------
    def use_files(self, tag: str) -> None:
        """tag keeps made-up prices (--sim) out of the real record."""
        base = Path(self.e.s.log_dir)
        self.path, self.csv_path = base / f"auto-breakout{tag}.json", base / f"auto-breakout{tag}.csv"
        self.on, self.rows, self.trade, self.done, self.signal, self.day = False, [], None, None, None, None
        if not self._practice():
            return
        try:
            d = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        self.on, self.rows, self.trade = bool(d.get("on")), list(d.get("rows", [])), d.get("trade")
        self.day, self.done, self.signal = d.get("day"), d.get("done"), d.get("signal")
        self.status = "Starting" if self.on else "Off"

    def _save(self) -> None:
        d = {"on": self.on, "day": self.day, "done": self.done, "signal": self.signal, "trade": self.trade,
             "rows": self.rows}
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(d, default=str), encoding="utf-8")
        tmp.replace(self.path)

    def _write_csv(self) -> None:
        """The same record for Excel. Windows refuses while Excel has it open, so it is retried."""
        try:
            with self.csv_path.open("w", newline="", encoding="utf-8-sig") as f:
                w = csv.DictWriter(f, COLUMNS, restval="")
                w.writeheader()
                w.writerows(self.rows)
            self._csv_due = False
        except OSError:
            self._csv_due = True

    # ---- on and off ------------------------------------------------------------
    def _practice(self) -> bool:
        return self.e.s.dry_run and not self.e.broker.live

    def start(self) -> dict:
        e = self.e
        with e.lock:
            if not self._practice():
                return e._refuse("Auto breakout works in PRACTICE only. It never sends real orders.")
            if self.on:
                return e._refuse("Auto breakout is already on")
            lot = e.lot_size()
            risk, limit = e.s.auto_stop_points * lot * e.s.auto_lots, e.s.max_loss_per_trade
            if limit and risk > limit:
                return e._refuse(f"{e.s.auto_lots} lot with a {e.s.auto_stop_points:g}-point stop could lose "
                                 f"₹{risk:,.0f}, above the ₹{limit:,.0f} limit per trade")
            self.on, self.status, self._watched_at = True, "Starting", None
            e._event("info", f"Auto breakout ON (PRACTICE): {e.s.auto_lots} lot, one trade a day, "
                             f"{e.s.auto_stop_points:g}-point stop, sells at {EXIT_AT:%H:%M}")
            self._save()
            return {"ok": True}

    def stop(self, why: str = "turned off by you") -> dict:
        """No more automatic buys. An open trade keeps its stop-loss and is still sold at 15:15."""
        e = self.e
        with e.lock:
            if self.on:
                self.on, self.status = False, f"Off: {why}"
                self._cancel_buy()
                e._event("warn", f"Auto breakout off: {why}")
                self._save()
            return {"ok": True}

    def _cancel_buy(self) -> None:
        for oid, o in list(self.e.broker.open_orders.items()):
            if o.side == "BUY" and o.reason == REASON:
                self.e.broker.cancel(oid)

    def skip_today(self, why: str) -> None:
        """You closed everything: don't buy again today."""
        if self.on and not self.done and not (self.trade and self.trade.get("armed")):
            self._cancel_buy()
            self.trade = None
            self._finish(note=why)

    # ---- every tick --------------------------------------------------------------
    def step(self) -> None:
        if self._csv_due and self.e.mono() >= self._next_try:
            self._next_try = self.e.mono() + RETRY_S
            self._write_csv()
        if not self._practice() or not (self.on or self.trade):
            return
        now = self.e.clock()
        today = now.date().isoformat()
        if self.day != today:
            self.day, self.done, self.signal = today, None, None
            self.low = self.high = self._watched_at = None
        if self.trade:
            self._manage(now)
        elif self.on:
            self._look(now)

    def _manage(self, now: datetime) -> None:
        e, t = self.e, self.trade
        p = e.positions.get(t["token"])
        if p is not None:
            if not t.get("armed"):
                # the first fill: this rule's stop replaces the app's usual percentage exits
                p.stop = max(p.contract.tick_size, round(p.avg_price - e.s.auto_stop_points, 2))
                p.target, p.trail_pct, p.trailing = None, None, False
                t.update(armed=True, entry=round(p.avg_price, 2), entry_time=now.strftime("%H:%M:%S"))
                e._event("info", f"Auto breakout holds {p.contract.label} from ₹{p.avg_price:.2f}, "
                                 f"stop-loss ₹{p.stop:.2f}")
                self._save()
            stop = f", stop-loss ₹{p.stop:.2f}" if p.stop else ""
            self.status = f"Holding {p.contract.label}{stop}, selling at {EXIT_AT:%H:%M}"
            late = t["date"] != now.date().isoformat()      # the app was off at 15:15
            if (late or now.time() >= EXIT_AT) and e.cal.is_open(now) and t["token"] not in e._must_exit:
                e._exit_until_gone(p, "time exit")
            return
        # no position: sold, or the buy never filled
        first = t["trades_before"] if t["date"] == now.date().isoformat() else 0
        sold = [x for x in e.trades[first:] if x["label"] == t["label"]]
        if sold:
            lots = sum(x["lots"] for x in sold)
            self._finish(t["date"], contract=t["label"], entry_time=t.get("entry_time", ""), entry=sold[0]["entry"],
                         exit_time=sold[-1]["t"], exit=round(sum(x["exit"] * x["lots"] for x in sold) / lots, 2),
                         exit_reason=sold[-1]["reason"], before_charges=round(sum(x["pnl"] for x in sold), 2),
                         charges=round(sum(x["charges"] for x in sold), 2),
                         net=round(sum(x["net"] for x in sold), 2))
        elif t.get("armed"):
            self._finish(t["date"], contract=t["label"], entry_time=t.get("entry_time", ""), entry=t["entry"],
                         note="the position disappeared without a sale (expired while the app was off?)")
        elif not e._open_buy(t["token"]):
            self.trade = None                                # not filled in time; _look tries again

    def _finish(self, day: str | None = None, **row) -> None:
        """Write the day's line and stop for today."""
        row = {"date": day or self.day, **row}
        if self.low is not None:
            row.update(range_low=self.low, range_high=self.high)
        self.rows.append(row)
        self.trade = None
        if row["date"] == self.day:
            self.done = row.get("note") or f"{row['exit_reason']}, ₹{row['net']:,.2f} after charges"
            self.status = f"Done for today: {self.done}"
        net = f"{row['contract']} {row['exit_reason']}, ₹{row['net']:,.2f} after charges" if "net" in row \
            else f"no result: {row['note']}"
        self.e._event("info", f"Auto breakout, {row['date']}: {net}")
        self.e._log("auto_breakout", **row)
        self._save()
        self._write_csv()

    def _first_hour(self, now: datetime) -> tuple[list[dict], list[dict]]:
        """Nifty's one-minute bars of the first hour, and the finished ones after it."""
        if self.e.candles is None:
            return [], []
        t0 = now.replace(hour=RANGE_FROM.hour, minute=RANGE_FROM.minute, second=0, microsecond=0).timestamp()
        t1 = t0 + RANGE_MIN * 60
        bars = self.e.candles.bars(1)
        return ([b for b in bars if t0 <= b["t"] < t1],
                [b for b in bars if t1 <= b["t"] and b["t"] + 60 <= now.timestamp()])

    def _look(self, now: datetime) -> None:
        e = self.e
        if self.done:
            self.status = f"Done for today: {self.done}"
            return
        if not e.cal.is_open(now) or now.time() < RANGE_FROM:
            self.status = "Waiting for the market to open"
            return
        if now.time() < RANGE_TO:
            self.status = f"Watching Nifty's first hour, until {RANGE_TO:%H:%M}"
            return
        if now.time() >= LAST_ENTRY:
            self._finish(note="Nifty stayed inside its first-hour range" if self.low is not None
                         else "the app started too late, or the first hour's prices were not available")
            return
        hour, later = self._first_hour(now)
        if self.low is None:
            if len(hour) < MIN_BARS:
                self.status = f"Can't trade yet: only {len(hour)} of the first hour's 60 minutes are known"
                return
            self.low, self.high = min(b["l"] for b in hour), max(b["h"] for b in hour)
            e._event("info", f"Auto breakout: first hour {self.low:,.2f} to {self.high:,.2f}")
        q = e.quotes.get(e.s.index_token)
        if q is None or e.wall() - q.ts > e.s.stale_price_seconds:
            self.status = "Waiting for a live Nifty price"
            return
        spot, mono = q.ltp, e.mono()
        outside = "CE" if spot > self.high else "PE" if spot < self.low else None
        if self.signal is None:
            resumed = self._watched_at is None or mono - self._watched_at > WATCH_GAP_S
            self._watched_at = mono
            just_opened = (now.hour * 60 + now.minute) - (RANGE_TO.hour * 60 + RANGE_TO.minute) < 2
            if resumed and not just_opened and (
                    outside or any(b["h"] > self.high or b["l"] < self.low for b in later)):
                self._finish(note="Nifty had already left the range while the app was not watching")
                return
            if outside is None:
                self.status = f"Waiting for Nifty to leave {self.low:,.0f} to {self.high:,.0f} (now {spot:,.0f})"
                return
            self.signal = {"opt": outside, "at": now.isoformat()}
            e._event("info", f"Auto breakout: Nifty {spot:,.2f} is {'above' if outside == 'CE' else 'below'} "
                             "its first-hour range")
            self._save()
        if (now - datetime.fromisoformat(self.signal["at"])).total_seconds() > ENTRY_WINDOW_S:
            self._finish(note=f"could not buy after the breakout ({self.signal.get('why', 'orders did not fill')})")
            return
        if mono < self._next_try:
            return
        self._next_try = mono + RETRY_S
        opt = self.signal["opt"]
        c = e.chain.atm(e.expiry(), spot, opt)
        if c.token in e.positions or e._open_buy(c.token):
            self._finish(note=f"you already held {c.label}")
            return
        before = len(e.trades)
        # Set first: a practice order can fill at once.
        self.trade = {"date": self.day, "token": c.token, "label": c.label, "trades_before": before}
        r = e._buy(opt, c.token, lots=e.s.auto_lots, reason=REASON, ignore_sideways=True,
                   stop_points=e.s.auto_stop_points)
        if r["ok"]:
            self.status = f"Buying {c.label}"
        else:
            self.trade = None
            self.signal["why"] = r["error"]
            self.status = f"Trying to buy: {r['error']}"
        self._save()

    # ---- for the screen ------------------------------------------------------------
    def summary(self) -> dict:
        nets = [r["net"] for r in self.rows if "net" in r]
        total = peak = drop = 0.0
        for x in nets:
            total += x
            peak = max(peak, total)
            drop = max(drop, peak - total)
        return {"days": len(self.rows), "trades": len(nets), "wins": sum(x > 0 for x in nets),
                "net": round(total, 2), "average": round(total / len(nets), 2) if nets else None,
                "worst": min(nets, default=None), "drawdown": round(drop, 2)}

    def state(self) -> dict:
        return {"on": self.on, "status": self.status, "practice_only": True, "summary": self.summary(),
                "file": self.csv_path.name, "last": self.rows[-1] if self.rows else None}
