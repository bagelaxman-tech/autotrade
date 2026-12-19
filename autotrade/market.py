"""Live prices: a quote store fed by Kite's WebSocket, or by a simulator in practice."""
from __future__ import annotations

import logging
import math
import random
import threading
import time
from dataclasses import dataclass

log = logging.getLogger(__name__)


@dataclass
class Quote:
    ltp: float
    bid: float | None
    ask: float | None
    ts: float  # time.time() when received


class QuoteStore:
    def __init__(self):
        self._q: dict[int, Quote] = {}
        self._lock = threading.Lock()

    def update(self, token: int, ltp: float, bid: float | None, ask: float | None,
               ts: float | None = None) -> None:
        with self._lock:
            self._q[token] = Quote(ltp, bid, ask, ts if ts is not None else time.time())

    def get(self, token: int) -> Quote | None:
        with self._lock:
            return self._q.get(token)


class KiteFeed:
    """Streams the Nifty index and near-the-money options from KiteTicker (full mode)."""

    def __init__(self, api_key: str, access_token: str, store: QuoteStore):
        from kiteconnect import KiteTicker  # imported here so tests don't need a network
        self.store = store
        self.tokens: list[int] = []
        self.kws = KiteTicker(api_key, access_token)
        self.kws.on_ticks = self._on_ticks
        self.kws.on_connect = self._on_connect
        self.kws.on_close = lambda ws, code, reason: log.warning("Feed closed: %s %s", code, reason)
        self.kws.on_error = lambda ws, code, reason: log.error("Feed error: %s %s", code, reason)

    def start(self, tokens: list[int]) -> None:
        self.tokens = list(tokens)
        self.kws.connect(threaded=True)

    def resubscribe(self, tokens: list[int]) -> None:
        new = [t for t in tokens if t not in self.tokens]
        if new and self.kws.is_connected():
            self.kws.subscribe(new)
            self.kws.set_mode(self.kws.MODE_FULL, new)
        self.tokens = sorted(set(self.tokens) | set(tokens))

    def _on_connect(self, ws, response):
        ws.subscribe(self.tokens)
        ws.set_mode(ws.MODE_FULL, self.tokens)

    def _on_ticks(self, ws, ticks):
        now = time.time()
        for t in ticks:
            depth = t.get("depth") or {}
            buy = (depth.get("buy") or [{}])[0].get("price") or None
            sell = (depth.get("sell") or [{}])[0].get("price") or None
            self.store.update(t["instrument_token"], t.get("last_price"), buy, sell, now)


class SimFeed:
    """Made-up prices for practising without a Kite login. Never used for real orders."""

    def __init__(self, store: QuoteStore, index_token: int, chain, expiry, spot: float = 24000.0,
                 seed: int | None = None):
        self.store, self.index_token, self.chain, self.expiry = store, index_token, chain, expiry
        self.spot = spot
        self.rng = random.Random(seed)
        self._stop = threading.Event()

    def option_price(self, strike: float, opt: str) -> float:
        intrinsic = max(0.0, self.spot - strike) if opt == "CE" else max(0.0, strike - self.spot)
        time_value = 110 * math.exp(-abs(self.spot - strike) / 250)
        return round(max(0.05, intrinsic + time_value) * 20) / 20

    def step(self) -> None:
        self.spot += self.rng.gauss(0, 1.5)
        now = time.time()
        self.store.update(self.index_token, round(self.spot, 2), None, None, now)
        for c in self.chain.contracts:
            if c.expiry != self.expiry:
                continue
            p = self.option_price(c.strike, c.option_type)
            spread = max(0.05, round(p * 0.002 * 20) / 20)
            self.store.update(c.token, p, round(max(0.05, p - spread), 2), round(p + spread, 2), now)

    def start(self, interval: float = 0.25) -> None:
        def run():
            while not self._stop.is_set():
                self.step()
                time.sleep(interval)
        self.step()
        threading.Thread(target=run, daemon=True, name="simfeed").start()

    def stop(self) -> None:
        self._stop.set()


def make_sim_chain(today, spot: float = 24000.0, lot_size: int = 65) -> list[dict]:
    """A made-up instrument list shaped like kite.instruments('NFO'), for practice/tests."""
    from datetime import timedelta
    rows, token = [], 10_000_000
    # next two Tuesdays (Nifty weekly expiry day), including today if Tuesday
    d = today
    expiries = []
    while len(expiries) < 2:
        if d.weekday() == 1:
            expiries.append(d)
        d += timedelta(days=1)
    base = int(round(spot / 50) * 50)
    for exp in expiries:
        for k in range(base - 1000, base + 1001, 50):
            for opt in ("CE", "PE"):
                token += 1
                rows.append({
                    "instrument_token": token, "exchange_token": token // 256,
                    "tradingsymbol": f"NIFTY{exp:%y}{exp.month}{exp:%d}{k}{opt}",
                    "name": "NIFTY", "last_price": 0.0, "expiry": exp, "strike": float(k),
                    "tick_size": 0.05, "lot_size": lot_size, "instrument_type": opt,
                    "segment": "NFO-OPT", "exchange": "NFO",
                })
    return rows
