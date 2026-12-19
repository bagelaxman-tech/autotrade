"""Live prices: a quote store fed by Kite's WebSocket, or by a simulator in practice."""
from __future__ import annotations

import logging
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
    close: float | None = None    # previous day's close, for change %
    oi: int | None = None         # open interest (units)
    oi_open: int | None = None    # first OI seen today, for OI change
    volume: int | None = None     # units traded today


class QuoteStore:
    def __init__(self):
        self._q: dict[int, Quote] = {}
        self._lock = threading.Lock()

    def update(self, token: int, ltp: float, bid: float | None, ask: float | None,
               ts: float | None = None, close: float | None = None, oi: int | None = None,
               volume: int | None = None, oi_prev: int | None = None) -> None:
        """oi_prev: previous day's OI if known; otherwise OI change counts from the first tick seen."""
        with self._lock:
            old = self._q.get(token)
            oi_open = oi_prev if oi_prev is not None else (old.oi_open if old and old.oi_open is not None else oi)
            self._q[token] = Quote(ltp, bid, ask, ts if ts is not None else time.time(),
                                   close if close is not None else (old.close if old else None),
                                   oi if oi is not None else (old.oi if old else None),
                                   oi_open,
                                   volume if volume is not None else (old.volume if old else None))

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
            self.store.update(t["instrument_token"], t.get("last_price"), buy, sell, now,
                              close=(t.get("ohlc") or {}).get("close"), oi=t.get("oi"),
                              volume=t.get("volume_traded"))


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
