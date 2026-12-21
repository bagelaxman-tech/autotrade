"""Replay a past trading day as if the market opens when the app starts.

Fetch the day once (saved under logs/replay/), then start the app with --replay:

  python -m autotrade.replay fetch 2026-12-18                 # real Nifty minutes from Yahoo, no login
  python -m autotrade.replay fetch 2026-12-18 --source kite   # Kite: Nifty and real option prices
  python -m autotrade --replay 2026-12-18 --speed 1           # the app opens at 09:15 of that day

Nifty moves through that day's real one-minute candles. Option prices are the real ones when the
day was fetched from Kite (needs Kite's historical data add-on); otherwise they are modelled from
the real Nifty move (Black-Scholes with a smile, IV from that day's India VIX). Orders are always
practice orders.
"""
from __future__ import annotations

import argparse
import json
import math
import time as _time
from datetime import date, datetime, time, timedelta
from pathlib import Path

from .greeks import YEAR_MIN, bs_price, trading_minutes_to_expiry
from .market_calendar import IST
from .sim import MarketParams, RealisticMarket

NIFTY_TOKEN, VIX_TOKEN = 256265, 264969
OPEN, CLOSE = time(9, 15), time(15, 30)


# ---------------------------------------------------------------- the saved day

def replay_path(log_dir: str | Path, day: date) -> Path:
    return Path(log_dir) / "replay" / f"NIFTY-{day.isoformat()}.json"


def _clean_bars(rows, day: date) -> list[list[float]]:
    """[(epoch, o, h, l, c)] -> one bar per minute 09:15..15:29 of that day, gaps filled flat."""
    by_min: dict[int, list[float]] = {}
    for t, o, h, l, c in rows:
        if None in (o, h, l, c) or not (o > 0 and h > 0 and l > 0 and c > 0):
            continue
        t = int(t // 60 * 60)
        dt = datetime.fromtimestamp(t, IST)
        if dt.date() != day or not (OPEN <= dt.time() < CLOSE):
            continue
        by_min[t] = [float(o), max(float(h), o, c), min(float(l), o, c), float(c)]
    if not by_min:
        return []
    start = int(datetime.combine(day, OPEN, IST).timestamp())
    first, last = min(by_min), max(by_min)
    out, prev = [], by_min[first][0]
    for t in range(min(start, first), last + 60, 60):
        b = by_min.get(t)
        if b is None:
            b = [prev, prev, prev, prev]
        out.append([t, *b])
        prev = b[3]
    return out


def save_day(path: Path, day: date, bars, prev_day: dict | None, vix: float | None,
             source: str, options: dict | None = None) -> dict:
    bars = _clean_bars(bars, day)
    if not bars:
        raise SystemExit(f"No Nifty minute candles found for {day}. Was the market open that day?")
    data = {"date": day.isoformat(), "source": source, "bars": bars, "prev_day": prev_day,
            "vix": vix, "options": options or {}}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return data


def load_day(path: Path) -> dict:
    if not path.exists():
        raise SystemExit(f"No saved data at {path}.\nFetch it first:  python -m autotrade.replay fetch "
                         f"{path.stem.removeprefix('NIFTY-')}")
    d = json.loads(path.read_text(encoding="utf-8"))
    d["date"] = date.fromisoformat(d["date"])
    return d


# ---------------------------------------------------------------- fetching

def fetch_yahoo(day: date, get=None) -> dict:
    """Nifty 50 one-minute candles from Yahoo Finance (kept about 7 days, no login)."""
    if get is None:
        import requests

        def get(url, params):
            r = requests.get(url, params=params, timeout=20, headers={"User-Agent": "Mozilla/5.0"})
            r.raise_for_status()
            return r.json()
    base = "https://query1.finance.yahoo.com/v8/finance/chart/"
    d0 = int(datetime.combine(day, time(0, 0), IST).timestamp())
    d1 = d0 + 86400

    def series(sym, interval, p1, p2):
        j = get(base + sym, {"interval": interval, "period1": p1, "period2": p2})
        res = (j.get("chart") or {}).get("result") or []
        if not res or not res[0].get("timestamp"):
            return []
        q = res[0]["indicators"]["quote"][0]
        return list(zip(res[0]["timestamp"], q["open"], q["high"], q["low"], q["close"]))

    bars = series("%5ENSEI", "1m", d0, d1)
    if not bars:
        raise SystemExit(f"Yahoo has no minute candles for {day}. It keeps them for about 7 days only; "
                         "try --source kite.")
    prev_day = None
    days = [r for r in series("%5ENSEI", "1d", d0 - 12 * 86400, d0)
            if r[4] and datetime.fromtimestamp(r[0], IST).date() < day]
    if days:
        _, o, h, l, c = days[-1]
        prev_day = {"h": h, "l": l, "c": c}
    vix = None
    try:
        v = [r for r in series("%5EINDIAVIX", "1d", d0 - 12 * 86400, d1) if r[1]]
        same = [r for r in v if datetime.fromtimestamp(r[0], IST).date() == day]
        vix = (same[-1][1] if same else v[-1][4]) if v else None   # that day's opening VIX
    except Exception:
        pass
    return {"bars": bars, "prev_day": prev_day, "vix": vix}


def fetch_kite(kite, day: date, nfo_rows: list[dict], strikes_each_side: int = 12,
               sleep=_time.sleep) -> dict:
    """Nifty minutes, prev day, VIX and real option minutes for the nearest expiry (historical add-on)."""
    start, end = datetime.combine(day, OPEN), datetime.combine(day, CLOSE)
    try:
        rows = kite.historical_data(NIFTY_TOKEN, start, end, "minute")
    except Exception as e:
        raise SystemExit(f"Kite refused historical data ({e}). This needs Kite's historical data "
                         "add-on; use --source yahoo instead.")
    bars = [(r["date"].timestamp(), r["open"], r["high"], r["low"], r["close"]) for r in rows]
    prev_day, vix = None, None
    days = [d for d in kite.historical_data(NIFTY_TOKEN, start - timedelta(days=12), start, "day")
            if d["date"].date() < day]
    if days:
        prev_day = {"h": days[-1]["high"], "l": days[-1]["low"], "c": days[-1]["close"]}
    try:
        v = kite.historical_data(VIX_TOKEN, start, end, "day")
        vix = v[-1]["open"] if v else None
    except Exception:
        pass
    # Options: nearest expiry on that day, strikes covering the day's range
    lo = min(b[3] for b in bars) if bars else 0
    hi = max(b[2] for b in bars) if bars else 0
    opts = [r for r in nfo_rows if r.get("name") == "NIFTY" and r.get("segment") == "NFO-OPT"
            and r["expiry"] >= day]
    options: dict[str, list] = {}
    if opts and bars:
        expiry = min(r["expiry"] for r in opts)
        want = [r for r in opts if r["expiry"] == expiry
                and lo - strikes_each_side * 50 <= r["strike"] <= hi + strikes_each_side * 50]
        for i, r in enumerate(sorted(want, key=lambda r: (r["strike"], r["instrument_type"]))):
            try:
                rr = kite.historical_data(r["instrument_token"], start, end, "minute", oi=True)
            except Exception:
                continue
            key = f"{expiry.isoformat()}|{int(r['strike'])}|{r['instrument_type']}"
            options[key] = [[x["date"].timestamp(), x["open"], x["high"], x["low"], x["close"],
                             x.get("oi") or 0, x.get("volume") or 0] for x in rr]
            if i % 3 == 2:
                sleep(1.0)      # Kite allows 3 historical requests a second
    return {"bars": bars, "prev_day": prev_day, "vix": vix, "options": options}


# ---------------------------------------------------------------- playing it back

def path_points(o, h, l, c):
    """Where the price was through a minute: open, then the nearer extreme, the other, close."""
    if c >= o:
        return [(0.0, o), (0.3, l), (0.7, h), (1.0, c)]
    return [(0.0, o), (0.3, h), (0.7, l), (1.0, c)]


def price_at(bar, frac: float) -> float:
    pts = path_points(*bar[1:5])
    for (f0, p0), (f1, p1) in zip(pts, pts[1:]):
        if frac <= f1:
            return p0 + (p1 - p0) * (frac - f0) / (f1 - f0)
    return pts[-1][1]


def partial_bar(bar, frac: float) -> list[float]:
    """The bar as it looked frac of the way through its minute."""
    pts = [p for f, p in path_points(*bar[1:5]) if f <= frac] + [price_at(bar, frac)]
    return [bar[0], bar[1], max(pts), min(pts), pts[-1]]


class ReplayClock:
    """That day's time, starting at `start` when the app starts and running `speed` times faster."""

    def __init__(self, start: datetime, speed: float = 1.0, wall=_time.time):
        self.start, self.speed, self._wall = start, max(0.1, float(speed)), wall
        self.t0 = wall()

    def __call__(self) -> datetime:
        return self.start + timedelta(seconds=(self._wall() - self.t0) * self.speed)


class ReplayMarket(RealisticMarket):
    """RealisticMarket whose Nifty follows a recorded day instead of a random walk."""

    def __init__(self, chain, expiry, quotes, index_token, data: dict, rng, is_trading_day):
        bars = data["bars"]
        vix = data.get("vix")
        iv = (vix / 100) if vix and 5 < vix < 80 else 0.13
        super().__init__(chain, expiry, quotes, index_token,
                         MarketParams(start_spot=bars[0][1], atm_iv=iv, base_vol=iv), rng, is_trading_day)
        self.data, self.bars = data, bars
        self.t_first, self.t_end = bars[0][0], bars[-1][0] + 60
        prev = (data.get("prev_day") or {}).get("c")
        self.prev_spot = float(prev) if prev else bars[0][1]
        self.real = {k: {int(r[0]): r for r in v} for k, v in (data.get("options") or {}).items()}
        self.now_ts = self.t_first
        self._stepped = False

    # where are we in the day
    def bar_index(self, ts: float) -> tuple[int, float]:
        i = int((ts - self.t_first) // 60)
        if i < 0:
            return 0, 0.0
        if i >= len(self.bars):
            return len(self.bars) - 1, 1.0
        return i, (ts - self.bars[i][0]) / 60

    def finished(self) -> bool:
        return self.now_ts >= self.t_end

    def spot_at(self, ts: float) -> float:
        i, f = self.bar_index(ts)
        return price_at(self.bars[i], f)

    def bars_so_far(self) -> list[list[float]]:
        i, f = self.bar_index(self.now_ts)
        done = self.bars[:i]
        return done + [partial_bar(self.bars[i], f)] if f > 0 or not done else done

    def _vol_target(self) -> float:
        """How busy the market is: average one-minute range of the last 15 minutes against a normal
        minute. Only what has happened so far counts (the current minute up to now)."""
        i, f = self.bar_index(self.now_ts)
        done = self.bars[max(0, i - 15): i]
        cur = partial_bar(self.bars[i], f)
        ranges = [b[2] - b[3] for b in done] + ([cur[2] - cur[3]] if f > 0 else [])
        if not ranges:
            return 1.0
        return min(2.0, max(0.7, (sum(ranges) / len(ranges)) / (0.0004 * self.spot)))

    def step(self, now: datetime, dt_s: float, ts: float) -> None:
        prev_ts = self.now_ts if self._stepped else None
        self.now_ts = now.timestamp()
        self.spot = self.spot_at(self.now_ts)
        target = self._vol_target()
        if prev_ts is None:
            self.vol_mult = 1.0 if self.now_ts <= self.t_first + 60 else target
        else:
            # eases toward the target over ~20 replayed minutes, so option prices never jump on it
            dt_min = max(0.0, self.now_ts - prev_ts) / 60
            self.vol_mult += (target - self.vol_mult) * min(1.0, dt_min / 20)
        self._stepped = True
        self.quotes.update(self.index_token, round(self.spot, 2), None, None, ts,
                           close=round(self.prev_spot, 2))
        self._quote_options(now, ts)

    def iv_for(self, strike: float) -> float:
        m = math.log(strike / self.spot)
        level = self.p.atm_iv * (0.92 + 0.08 * self.vol_mult)   # fast markets lift IV a little
        return max(0.05, level * (1 - 1.2 * m + 25 * m * m))

    def _real_price(self, c) -> float | None:
        rows = self.real.get(f"{c.expiry.isoformat()}|{int(c.strike)}|{c.option_type}")
        if not rows:
            return None
        i, f = self.bar_index(self.now_ts)
        t = int(self.bars[i][0])
        r = rows.get(t)
        if r is None:   # no trade that minute: last traded price before it
            before = [k for k in rows if k < t]
            return rows[max(before)][4] if before else None
        return price_at(r, f)

    def _quote_options(self, now: datetime, ts: float) -> None:
        if not self.real:
            return super()._quote_options(now, ts)
        # real option prices where we have them; the model fills in the rest
        super()._quote_options(now, ts)
        for c in list(self.by_key.values()):
            p = self._real_price(c)
            if p is None:
                continue
            q = self.quotes.get(c.token)
            tick = c.tick_size
            mid = round(p / tick) * tick
            half = max(1, round(mid * 0.0006 * self.vol_mult / tick)) * tick
            self.quotes.update(c.token, round(mid, 2), round(max(tick, mid - half), 2), round(mid + half, 2),
                               ts, close=q.close if q else None, oi=q.oi if q else None,
                               volume=q.volume if q else None, oi_prev=q.oi_open if q else None)


class ReplayFeed:
    """Steps the replayed market twice a second on the replay clock (like LiveSim)."""

    def __init__(self, market: ReplayMarket, clock: ReplayClock, interval: float = 0.5):
        import threading
        self.m, self.clock, self.interval = market, clock, interval
        later = [e for e in market.chain.expiries() if e > market.expiry][:3]
        market.expiries = [market.expiry] + later
        market.p.strikes_each_side = 15
        self._stop = threading.Event()

    def start(self) -> None:
        import threading
        self.m.step(self.clock(), 0, _time.time())

        def run():
            while not self._stop.is_set():
                _time.sleep(self.interval)
                self.m.step(self.clock(), self.interval, _time.time())
        threading.Thread(target=run, daemon=True, name="replay").start()

    def stop(self) -> None:
        self._stop.set()


# ---------------------------------------------------------------- command line

def _kite_login(port: int):
    import webbrowser

    from kiteconnect import KiteConnect

    from .config import load_credentials
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
    from kite_order_test import wait_for_token  # same tiny local catcher for Kite's redirect
    creds = load_credentials()
    if not creds["api_key"] or not creds["api_secret"]:
        raise SystemExit("KITE_API_KEY / KITE_API_SECRET missing from .env.")
    kite = KiteConnect(api_key=creds["api_key"])
    print(f"Opening Zerodha's login page. Log in there (port {port} must be free: stop the app first).")
    webbrowser.open(kite.login_url())
    sess = kite.generate_session(wait_for_token(port), api_secret=creds["api_secret"])
    kite.set_access_token(sess["access_token"])
    return kite


def main(argv=None) -> None:
    from .config import load_settings
    ap = argparse.ArgumentParser(prog="python -m autotrade.replay",
                                 description="Save a past day's market data for --replay")
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch", help="download one day and save it under logs/replay/")
    f.add_argument("day", help="YYYY-MM-DD, e.g. 2026-12-18")
    f.add_argument("--source", choices=("yahoo", "kite"), default="yahoo")
    f.add_argument("--port", type=int, default=8765, help="port in your Kite app's redirect URL")
    f.add_argument("--config", default=None)
    a = ap.parse_args(argv)
    day = date.fromisoformat(a.day)
    s = load_settings(a.config)
    path = replay_path(s.log_dir, day)
    if a.source == "yahoo":
        got = fetch_yahoo(day)
    else:
        kite = _kite_login(a.port)
        got = fetch_kite(kite, day, kite.instruments("NFO"))
    data = save_day(path, day, got["bars"], got.get("prev_day"), got.get("vix"), a.source, got.get("options"))
    b = data["bars"]
    print(f"Saved {len(b)} minutes of Nifty for {day} to {path}")
    print(f"  open {b[0][1]:.2f}  high {max(x[2] for x in b):.2f}  low {min(x[3] for x in b):.2f}  "
          f"close {b[-1][4]:.2f}")
    print(f"  previous close {(data['prev_day'] or {}).get('c')}  India VIX {data['vix']}")
    print(f"  real option prices: {len(data['options'])} contracts" if data["options"]
          else "  option prices will be modelled from the real Nifty move")
    print(f"\nStart it:  python -m autotrade --replay {day} --speed 1")


if __name__ == "__main__":
    main()
