"""Compare option strategies on real Nifty and India VIX history. Offline; sends no orders.

    python tools/strategy_compare.py DATA_DIR
DATA_DIR holds Yahoo chart JSON: nd.json (Nifty daily), vd.json (VIX daily), n60.json (Nifty hourly).

Real: Nifty prices and India VIX. Modelled: every option price (Black-Scholes from that day's VIX, with
the simulator's skew). Moves are rescaled so each trade starts with Nifty at 25,000 and 1 lot = 65.
Settings are picked on the first period only and then scored on the later one.
"""
from __future__ import annotations

import itertools
import json
import math
import sys
from datetime import datetime, timedelta, timezone

import numpy as np

LOT, R, S0 = 65, 0.065, 25000.0
IST = timezone(timedelta(hours=5, minutes=30))
SPLIT = 2019
ndf = lambda x: 0.5 * (1 + math.erf(x / math.sqrt(2)))


def load(path):
    r = json.load(open(path))["chart"]["result"][0]
    q = r["indicators"]["quote"][0]
    return [(datetime.fromtimestamp(t, IST), *v) for t, *v in
            zip(r["timestamp"], q["open"], q["high"], q["low"], q["close"]) if None not in v]


def opt(s, k, days, vix, cp, iv_scale=1.0):
    t = max(days, 0.02) / 365
    m = math.log(k / s)
    iv = max(0.05, vix / 100 * iv_scale * min(2.0, max(0.6, 1 - 1.2 * m + 25 * m * m)))
    sq = iv * math.sqrt(t)
    d1 = (math.log(s / k) + (R + iv * iv / 2) * t) / sq
    disc = k * math.exp(-R * t)
    c = s * ndf(d1) - disc * ndf(d1 - sq)
    return max(0.05, c if cp == "C" else c - s + disc)


def fee(px, buy):
    v = px * LOT
    e = v * 0.0003553 + v * 1e-6
    return (20 + e) * 1.18 + v * (0.00003 if buy else 0.0015)


def gap(px):
    return max(0.10, 0.0015 * px) + 0.03


def value(legs, s, days, vix, x):
    return sum(q * opt(s, k, days, vix, cp, x) for cp, k, q in legs)


def side_cost(legs, s, days, vix, x, opening):
    c = 0.0
    for cp, k, q in legs:
        px = opt(s, k, days, vix, cp, x)
        c += gap(px) * LOT + fee(px, (q > 0) == opening)
    return c


def r50(x):
    return round(x / 50) * 50


def build(kind, p, s, sd, direction):
    if kind == "debit spread":
        a = r50(s)
        return [("C", a, 1), ("C", a + p["width"], -1)] if direction > 0 else [("P", a, 1), ("P", a - p["width"], -1)]
    if kind == "credit spread":
        if direction > 0:
            a = r50(s - p["dist"] * sd)
            return [("P", a, -1), ("P", a - p["width"], 1)]
        a = r50(s + p["dist"] * sd)
        return [("C", a, -1), ("C", a + p["width"], 1)]
    if kind == "iron condor":
        a, b = r50(s - p["dist"] * sd), r50(s + p["dist"] * sd)
        return [("P", a, -1), ("P", a - p["width"], 1), ("C", b, -1), ("C", b + p["width"], 1)]
    return [("C" if direction > 0 else "P", r50(s), 1)]


def signal(kind, p, c, i):
    if kind in ("debit spread", "credit spread"):
        return 1 if c[i] > c[i - p["trend"]:i].mean() else -1
    if kind == "iron condor":
        if p["sideways"]:
            w = c[i - 20:i + 1]
            if abs(w[-1] - w[0]) / np.abs(np.diff(w)).sum() > 0.2:
                return 0
        return 1
    w = c[i - p["n"]:i]
    return 1 if c[i] > w.max() else -1 if c[i] < w.min() else 0


def backtest(kind, p, days, x=1.0, dte=30):
    """days: (date, close, vix). One position at a time, entered and checked at daily closes."""
    c = np.array([d[1] for d in days])
    out, i = [], 100
    while i < len(days) - 1:
        go = signal(kind, p, c, i)
        if not go:
            i += 1
            continue
        d0, base, vix = days[i]
        legs = build(kind, p, S0, S0 * vix / 100 * math.sqrt(dte / 365), go)
        v0 = value(legs, S0, dte, vix, x)
        cost0 = side_cost(legs, S0, dte, vix, x, True)
        if kind == "breakout":
            risk = p["stop"] + cost0 * 2
        else:
            risk = (v0 if v0 > 0 else p["width"] + v0) * LOT + cost0 * 2
        for j in range(i + 1, len(days)):
            left = dte - (days[j][0] - d0).days
            s = S0 * c[j] / base
            v = value(legs, s, max(left, 0), days[j][2], x)
            pnl = (v - v0) * LOT
            done = left <= 7 or j == len(days) - 1
            if kind == "breakout":
                done |= pnl <= -p["stop"] or j - i >= p["hold"]
            elif p.get("take"):
                done |= pnl >= p["take"] * (-v0 if v0 < 0 else p["width"] - v0) * LOT
            if done:
                break
        cost = cost0 + side_cost(legs, s, max(left, 0), days[j][2], x, False)
        out.append((d0.year, pnl - cost, cost, risk, abs(v0) * LOT, pnl))
        i = j + 1 if kind != "breakout" else j
    return np.array(out)


GRID = {
    "debit spread": dict(width=(50, 100, 200), trend=(20, 50, 100), take=(0, .5)),
    "credit spread": dict(width=(50, 100, 200), trend=(20, 50, 100), dist=(0, .5, 1), take=(0, .5)),
    "iron condor": dict(width=(50, 100, 200), dist=(.5, .75, 1, 1.5), sideways=(0, 1), take=(0, .5)),
    "breakout": dict(n=(10, 20, 55), hold=(5, 10), stop=(1800,)),
}


def stats(r):
    if len(r) < 2:
        return "no trades"
    x = r[:, 1]
    se = x.std(ddof=1) / math.sqrt(len(x))
    years = {int(y): x[r[:, 0] == y].sum() for y in np.unique(r[:, 0])}
    eq = np.cumsum(x)
    dd = (np.maximum.accumulate(np.maximum(eq, 0)) - eq).max()
    return (f"n={len(x)} avg={x.mean():.0f} (95% {x.mean() - 1.96 * se:.0f}..{x.mean() + 1.96 * se:.0f}) "
            f"before-costs={r[:, 5].mean():.0f} cost={r[:, 2].mean():.0f} win={(x > 0).mean() * 100:.0f}% "
            f"worst={x.min():.0f} total={x.sum():.0f} drawdown={dd:.0f} fits2000={(r[:, 3] <= 2000).mean() * 100:.0f}% "
            f"risk={r[:, 3].mean():.0f} premium={r[:, 4].mean():.0f} up-years={sum(v > 0 for v in years.values())}/{len(years)}")


def orb(hourly, vix, target, stop=28.0, x=1.0):
    """Intraday breakout: buy the at-the-money weekly option when Nifty leaves its first-hour range."""
    by = {}
    for b in hourly:
        by.setdefault(b[0].date(), []).append(b)
    dates = sorted(vix)
    out = []
    for d, bars in sorted(by.items()):
        prev = [y for y in dates[-900:] if y < d]
        if len(bars) < 6 or not prev:
            continue
        v, f = vix[prev[-1]], S0 / bars[0][1]
        dte = (1 - d.weekday()) % 7
        hi, lo = bars[0][2] * f, bars[0][3] * f
        pos = None
        for n, b in enumerate(bars[1:], 1):
            o, h, l, c = (z * f for z in b[1:5])
            left = dte + max(0.02, (6.25 - n - 1) / 6.25 * 0.6)
            if pos is None:
                up, dn = h > hi, l < lo
                if not (up or dn):
                    continue
                if up and dn:
                    up = c >= o
                cp, s = ("C", max(hi, o)) if up else ("P", min(lo, o))
                k = r50(s)
                e = opt(s, k, left + 0.05, v, cp, x)
                pos = (cp, k, e)
                now = opt(c, k, left, v, cp, x)
                px = e - stop if now <= e - stop else None
            else:
                cp, k, e = pos
                now = opt(c, k, left, v, cp, x)
                op = opt(o, k, left + 0.1, v, cp, x)
                bad, good = (opt(z, k, left, v, cp, x) for z in ((l, h) if cp == "C" else (h, l)))
                px = min(op, e - stop) if bad <= e - stop else e + target if target and good >= e + target else None
            if px is not None:
                break
        if pos is None:
            continue
        px = now if px is None else max(px, 0.05)
        cost = gap(e) * LOT + fee(e, True) + gap(px) * LOT + fee(px, False)
        g = (px - e) * LOT
        out.append((d.year, g - cost, cost, stop * LOT + cost, e * LOT, g))
    return np.array(out)


def main(folder):
    vix = {b[0].date(): b[4] for b in load(f"{folder}/vd.json")}
    days = [(b[0].date(), b[4], vix[b[0].date()]) for b in load(f"{folder}/nd.json") if b[0].date() in vix]
    days = days[:-1]                                             # today's bar is not finished
    a = [d for d in days if d[0].year < SPLIT]
    cut = next(i for i, d in enumerate(days) if d[0].year >= SPLIT)
    b = days[cut - 100:]
    print("choose on", a[0][0], a[-1][0], "| score on", days[cut][0], b[-1][0])
    for kind, g in GRID.items():
        combos = [dict(zip(g, v)) for v in itertools.product(*g.values())]
        res = [(p, backtest(kind, p, a)) for p in combos]
        for label, pool in (("any size", res), ("fits 2000", [z for z in res if (z[1][:, 3] <= 2000).mean() > .9])):
            if not pool:
                print(f"\n{kind} [{label}]: no setting fits")
                continue
            p, tr = max(pool, key=lambda z: z[1][:, 1].mean())
            print(f"\n{kind} [{label}] {p}\n  chosen on: {stats(tr)}\n  SCORED ON: {stats(backtest(kind, p, b))}")
            print(f"  options 10% cheaper than VIX: {stats(backtest(kind, p, b, .9))}")
        te = [backtest(kind, p, b)[:, 1].mean() for p in combos]
        print(f"  all {len(te)} settings, later period: {sum(t > 0 for t in te)} above zero, median {np.median(te):.0f}")
    h = load(f"{folder}/n60.json")
    h = [z for z in h if z[0].date() < h[-1][0].date()]
    mid = h[len(h) // 2][0]
    print("\nintraday breakout, first half / second half split at", mid.date())
    for t in (0, 30, 60):
        for nm, part in (("first", [z for z in h if z[0] < mid]), ("second", [z for z in h if z[0] >= mid])):
            print(f"  target {t} {nm}: {stats(orb(part, vix, t))}")


if __name__ == "__main__":
    main(sys.argv[1])
