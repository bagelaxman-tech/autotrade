"""Offline test of the "buy CE + PE, sell the winner, add to the loser" idea. Sends no orders.

    pip install numpy scipy
    python tools/straddle_study.py --days 4000 --out results.json
    python tools/straddle_study.py --real NIFTY-2026-12-18.json      # real Nifty minutes, modelled options

Rules tested (1 lot = 65):
  09:20  buy 1 lot CE and 1 lot PE at the at-the-money strike.
  A leg's first target is +5 points, later ones +6, on its average price.
  Leg hits target: sell all of it, buy 1 new lot on the same side, and then
    A "add":    buy 1 more lot of the other (losing) leg, every time.
    B "credit": buy nothing extra; the booked profit lowers the other leg's break-even.
  15:15  sell everything.
A third version, "rebuy" (--rebuy LOTS): same strike all day, sell a leg at +5, buy that leg back once
its price is 5 below where it was sold, never add to the other leg.
Guarded: at most 2 adds per leg; if the pair is down 2,000 rupees after charges, sell it all, wait
  15 minutes and start again; the third stop ends the day.

Option prices are MODELLED (Black-Scholes, flat volatility, zero rate). With real volatility equal to
the volatility paid for, those prices are fair, so any average loss is purely trading costs.
"""
from __future__ import annotations

import argparse
import json

import numpy as np
from scipy.special import ndtr

LOT, TICK, STEP_S = 65, 0.05, 1
SESSION = 375 * 60 // STEP_S
YEAR = 252 * SESSION
START, STOP = 5 * 60 // STEP_S, 360 * 60 // STEP_S      # 09:20 and 15:15


def paths(n: int, rng, iv: float, rv_ratio: float) -> np.ndarray:
    """Index paths: a random volatility for each day, plus rare 0.3-0.6% jumps."""
    var_day = (iv * rv_ratio) ** 2 / 252
    p_jump, jump_var = 0.05 * STEP_S / 3600, (0.003 ** 2 + 0.003 * 0.006 + 0.006 ** 2) / 3
    diff_var = var_day - p_jump * SESSION * jump_var
    mult = np.exp(0.3 * rng.standard_normal(n) - 0.09)     # mean of mult squared is 1
    s = np.empty((SESSION + 1, n))
    s[0] = 25000 + rng.uniform(-25, 25, n)
    for i in range(SESSION):
        r = mult * np.sqrt(diff_var / SESSION) * rng.standard_normal(n)
        j = rng.random(n) < p_jump
        r += j * rng.choice((-1, 1), n) * rng.uniform(0.003, 0.006, n)
        s[i + 1] = s[i] * np.exp(r)
    return s


def price(spot, k, t, iv, side):
    """side 0 = CE, 1 = PE; zero rate."""
    sq = iv * np.sqrt(t)
    d1 = np.log(spot / k) / sq + sq / 2
    ce = spot * ndtr(d1) - k * ndtr(d1 - sq)
    return ce if side == 0 else ce - spot + k


def charges(buy, value):
    exch, sebi = value * 0.0003553, value * 1e-6
    tax = value * (0.00003 if buy else 0.0015)
    return 20 + exch + sebi + tax + (20 + exch + sebi) * 0.18


def run(s, days_left, iv, mode, guarded, strike="atm", costs=True, seed=1, lots=1, day_stop=None, loops=None):
    """days_left: whole sessions after today until expiry (0 = expiry day). One result per path."""
    unit = LOT * lots
    rng = np.random.default_rng(seed)
    n = s.shape[1]
    sold = np.full((2, n), -np.inf)                          # "rebuy": price each leg was last sold at
    k, q, avg = np.zeros((2, n)), np.zeros((2, n)), np.zeros((2, n))
    credit, tgt, adds = np.zeros((2, n)), np.full((2, n), 5.0), np.zeros((2, n))
    cash, fees, slipcost = np.zeros(n), np.zeros(n), np.zeros(n)
    wins, orders, max_lots, max_cap = (np.zeros(n) for _ in range(4))
    active = np.zeros(n, bool)
    stops, resume, base, worst = np.zeros(n), np.full(n, START), np.zeros(n), np.zeros(n)

    def trade(m, side, lots, px, mid, buy):
        val = px * lots * unit
        fee = charges(buy, val) if costs else np.zeros(n)
        cash[m] += ((-val if buy else val) - fee)[m]
        fees[m] += fee[m]
        slipcost[m] += ((px - mid if buy else mid - px) * lots * unit)[m]
        orders[m] += 1

    def half(mid):
        return np.maximum(1, np.round(mid * 0.0006 / TICK)) * TICK if costs else 0.0

    def slip():
        r = rng.random(n)
        return np.where(r < .55, 0, np.where(r < .85, 1, 2)) * TICK if costs else 0.0

    def buy(m, side, lots, spot, t):
        if not m.any():
            return
        mid = price(spot, k[side], t, iv, side)
        px = mid + half(mid) + slip()
        trade(m, side, np.full(n, float(lots)), px, mid, True)
        new = q[side] + lots
        avg[side][m] = ((avg[side] * q[side] + px * lots) / new)[m]
        q[side][m] = new[m]

    def close_all(m, mids):
        for side in (0, 1):
            h = m & (q[side] > 0)
            if h.any():
                px = np.maximum(TICK, mids[side] - half(mids[side]) - slip())
                trade(h, side, q[side], px, mids[side], False)
            q[side][m] = 0
            credit[side][m] = adds[side][m] = 0
            tgt[side][m] = 5.0
        active[m] = False

    for i in range(START, STOP + 1):
        spot = s[i]
        t = (SESSION - i + days_left * SESSION) / YEAR
        go = ~active & (resume <= i) & (stops < 3) & (i < STOP - 900 // STEP_S)
        if go.any():
            base[go] = cash[go]
            atm = np.round(spot / 50) * 50
            for side in (0, 1):
                k[side][go] = atm[go]
                buy(go, side, 1, spot, t)
            active |= go
        mids = [price(spot, np.maximum(k[x], 1), t, iv, x) for x in (0, 1)]
        bids = [np.maximum(0, mids[x] - half(mids[x])) for x in (0, 1)]
        for side in (0, 1):
            other = 1 - side
            goal = avg[side] + tgt[side] - credit[side] / np.maximum(q[side] * unit, 1)
            hit = active & (q[side] > 0) & (bids[side] >= goal) & (i < STOP)
            if not hit.any():
                continue
            # Filled at the bid that reached the target. Capping it at the target while re-buying at the
            # moved price would charge the strategy for the gap between simulation steps.
            trade(hit, side, q[side], bids[side], mids[side], False)
            wins[hit] += 1
            # Profit is counted against the other leg once; a leg that used up its credit passes none on.
            surplus = np.where(credit[side] > 0, 0, (bids[side] - avg[side]) * q[side] * unit)
            q[side][hit] = credit[side][hit] = adds[side][hit] = 0
            if mode == "rebuy":
                sold[side][hit] = bids[side][hit]
                continue
            tgt[side][hit] = 6.0
            tgt[other][hit] = 6.0
            if mode == "credit":
                credit[other][hit] += surplus[hit]
            else:
                more = hit & ((adds[other] < 2) | (not guarded))
                buy(more, other, 1, spot, t)
                adds[other][more] += 1
            if strike == "atm":
                k[side][hit] = (np.round(spot / 50) * 50)[hit]
            buy(hit, side, 1, spot, t)
            mids[side] = price(spot, np.maximum(k[side], 1), t, iv, side)
            bids[side] = np.maximum(0, mids[side] - half(mids[side]))
        if mode == "rebuy" and i < STOP:
            for side in (0, 1):
                back = active & (q[side] == 0) & (mids[side] + half(mids[side]) <= sold[side] - 5)
                buy(back, side, 1, spot, t)
        cap = (avg * q).sum(0) * unit
        np.maximum(max_cap, cap, out=max_cap)
        np.maximum(max_lots, q.max(0), out=max_lots)
        value = cash + (bids[0] * q[0] + bids[1] * q[1]) * unit
        np.minimum(worst, value, out=worst)
        if guarded:
            st = active & (value - base <= -2000)
            if st.any():
                close_all(st, mids)
                stops[st] += 1
                resume[st] = i + 15 * 60 // STEP_S
        if loops:
            st = active & (wins >= loops)
            close_all(st, mids)
            stops[st] = 3
        if day_stop:
            st = active & (value <= -day_stop)
            close_all(st, mids)
            stops[st] = 3                                    # done for the day
        if i == STOP:
            close_all(active.copy(), mids)
    return {"net": cash, "charges": fees, "gap": slipcost, "wins": wins, "orders": orders,
            "max_lots": max_lots, "capital": max_cap, "low": worst, "stops": stops}


def day_types(s):
    move = np.abs(s[-1] / s[0] - 1) * 100
    rng_ = (s.max(0) - s.min(0)) / s[0] * 100
    return {"all": np.ones(s.shape[1], bool), "trending": move >= 1.0, "flat": rng_ < 0.6,
            "swinging": (rng_ >= 0.8) & (move < 0.3)}


def summary(r, m):
    x = r["net"][m]
    return {"days": int(m.sum()), "avg": x.mean(), "se": x.std() / np.sqrt(len(x)), "median": np.median(x),
            "win_days_pct": (x > 0).mean() * 100, "worst": x.min(), "p5": np.percentile(x, 5), "best": x.max(),
            "charges": r["charges"][m].mean(), "gap": r["gap"][m].mean(), "wins": r["wins"][m].mean(),
            "orders": r["orders"][m].mean(), "cap_avg": r["capital"][m].mean(), "cap_max": r["capital"][m].max(),
            "lots_max": r["max_lots"][m].max(), "stops": r["stops"][m].mean()}


def fill(bars, steps, rng, tries=400):
    """Random movement inside each candle, keeping its open, high, low and close as closely as possible.

    Straight lines between those four prices would remove the small swings this strategy trades on.
    """
    out = []
    u = np.linspace(0, 1, steps + 1)
    for o, h, l, c in bars:
        w = np.cumsum(rng.standard_normal((tries, steps)), 1) / np.sqrt(steps)
        w = np.hstack([np.zeros((tries, 1)), w])
        size = (h - l) / 1.6 * np.exp(rng.uniform(-.7, .5, (tries, 1)))
        w = o + (c - o) * u + size * (w - u * w[:, -1:])
        best = np.argmin((w.max(1) - h) ** 2 + (w.min(1) - l) ** 2)
        out.append(np.clip(w[best, :-1], l, h))
    return np.concatenate(out + [[bars[-1][3]]])


def real_paths(files, seed=5):
    """Real one- or five-minute candles with random movement filled in inside each one."""
    rng, out = np.random.default_rng(seed), []
    for f in files:
        bars = [b[1:5] for b in json.load(open(f))["bars"]][:375]
        path = fill(bars, SESSION // (375 if len(bars) > 75 else 75), rng)
        out.append(np.interp(np.linspace(0, len(path) - 1, SESSION + 1), np.arange(len(path)), path))
    return np.array(out).T


EXPIRIES = {"expiry day": 0, "weekly, 3 days left": 3, "monthly, 15 days left": 15}
VERSIONS = {"A add": ("add", False), "B no add": ("credit", False),
            "A guarded": ("add", True), "B guarded": ("credit", True)}


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--days", type=int, default=4000)
    a.add_argument("--iv", type=float, default=0.13)
    a.add_argument("--rv", type=float, default=1.0, help="actual volatility / volatility paid for")
    a.add_argument("--strike", choices=("atm", "same"), default="atm")
    a.add_argument("--no-costs", action="store_true")
    a.add_argument("--real", nargs="+")
    a.add_argument("--seed", type=int, default=7)
    a.add_argument("--out")
    a.add_argument("--rebuy", type=int, nargs="+", metavar="LOTS", help="test the buy-back version at these sizes")
    a.add_argument("--loops", type=int, help="with --rebuy: after this many +5 sells, sell the rest and stop")
    a.add_argument("--day-stop", type=float, help="with --rebuy: sell all and stop at this loss for the day")
    o = a.parse_args()
    s = real_paths(o.real) if o.real else paths(o.days, np.random.default_rng(o.seed), o.iv, o.rv)
    types = day_types(s)
    res = {}
    expiries, versions = EXPIRIES, {v: (m, g, 1) for v, (m, g) in VERSIONS.items()}
    if o.rebuy:
        expiries = {"expiry day": 0, "day before expiry": 1}
        versions = {f"{x} lots": ("rebuy", False, x) for x in o.rebuy}
    for e, left in expiries.items():
        for v, (mode, g, lots) in versions.items():
            r = run(s, left, o.iv, mode, g, o.strike, not o.no_costs, lots=lots, day_stop=o.day_stop,
                    loops=o.loops)
            res[f"{e} | {v}"] = {ty: summary(r, m) for ty, m in types.items() if m.any()}
            for ty, z in res[f"{e} | {v}"].items():
                print(f"{e:22}{v:10}{ty:9} n={z['days']:5} avg={z['avg']:8.0f}±{z['se']:.0f} med={z['median']:7.0f} "
                      f"win%={z['win_days_pct']:3.0f} p5={z['p5']:8.0f} worst={z['worst']:9.0f} chg={z['charges']:6.0f} "
                      f"gap={z['gap']:5.0f} wins={z['wins']:5.1f} ord={z['orders']:5.1f} cap={z['cap_avg']:7.0f}/"
                      f"{z['cap_max']:8.0f} lots={z['lots_max']:.0f}", flush=True)
    if o.out:
        json.dump(res, open(o.out, "w"), indent=1)


if __name__ == "__main__":
    main()
