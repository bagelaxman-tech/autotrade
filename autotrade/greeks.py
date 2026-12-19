"""Black-Scholes pricing, implied volatility and greeks for Nifty options."""
from __future__ import annotations

import math
from datetime import date, datetime, time, timedelta

R = 0.065                     # risk-free rate (approx. Indian T-bill yield)
SESSION_MIN = 375             # 9:15 to 15:30
YEAR_MIN = 252 * SESSION_MIN


def _ncdf(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def _npdf(x: float) -> float:
    return math.exp(-x * x / 2) / math.sqrt(2 * math.pi)


def _d1d2(spot, strike, t, iv):
    sq = iv * math.sqrt(t)
    d1 = (math.log(spot / strike) + (R + iv * iv / 2) * t) / sq
    return d1, d1 - sq


def bs_price(spot: float, strike: float, t_years: float, iv: float, opt: str) -> float:
    if t_years <= 0 or iv <= 0:
        return max(0.0, spot - strike) if opt == "CE" else max(0.0, strike - spot)
    d1, d2 = _d1d2(spot, strike, t_years, iv)
    if opt == "CE":
        return spot * _ncdf(d1) - strike * math.exp(-R * t_years) * _ncdf(d2)
    return strike * math.exp(-R * t_years) * _ncdf(-d2) - spot * _ncdf(-d1)


def implied_vol(price: float, spot: float, strike: float, t_years: float, opt: str) -> float | None:
    """Volatility that makes Black-Scholes match the market price (bisection). None if no solution."""
    if not price or price <= 0 or t_years <= 0:
        return None
    intrinsic = max(0.0, spot - strike * math.exp(-R * t_years)) if opt == "CE" else \
        max(0.0, strike * math.exp(-R * t_years) - spot)
    if price <= intrinsic + 1e-6:
        return None
    lo, hi = 0.005, 3.0
    if bs_price(spot, strike, t_years, hi, opt) < price:
        return None
    for _ in range(60):
        mid = (lo + hi) / 2
        if bs_price(spot, strike, t_years, mid, opt) > price:
            hi = mid
        else:
            lo = mid
    return (lo + hi) / 2


def greeks(spot: float, strike: float, t_years: float, iv: float, opt: str) -> dict:
    """Delta, gamma, theta (₹ per calendar day, per unit) and vega (₹ per 1% IV)."""
    if not iv or t_years <= 0:
        return {"delta": None, "gamma": None, "theta": None, "vega": None}
    d1, d2 = _d1d2(spot, strike, t_years, iv)
    sqt = math.sqrt(t_years)
    gamma = _npdf(d1) / (spot * iv * sqt)
    vega = spot * _npdf(d1) * sqt / 100
    common = -spot * _npdf(d1) * iv / (2 * sqt)
    if opt == "CE":
        delta = _ncdf(d1)
        theta = common - R * strike * math.exp(-R * t_years) * _ncdf(d2)
    else:
        delta = _ncdf(d1) - 1
        theta = common + R * strike * math.exp(-R * t_years) * _ncdf(-d2)
    return {"delta": delta, "gamma": gamma, "theta": theta / 365, "vega": vega}


def trading_minutes_to_expiry(now: datetime, expiry: date, is_trading_day) -> float:
    """Trading minutes left until 15:30 on expiry day, plus a small overnight carry."""
    close = time(15, 30)
    mins = 0.0
    d = now.date()
    if d == expiry or is_trading_day(d):
        end = datetime.combine(d, close, tzinfo=now.tzinfo)
        start = max(now, datetime.combine(d, time(9, 15), tzinfo=now.tzinfo))
        mins += max(0.0, (end - start).total_seconds() / 60)
    d += timedelta(days=1)
    while d <= expiry:
        if is_trading_day(d):
            mins += SESSION_MIN
        d += timedelta(days=1)
    return mins + max(0, (expiry - now.date()).days) * 30


def years_to_expiry(now: datetime, expiry: date, is_trading_day) -> float:
    return max(1.0, trading_minutes_to_expiry(now, expiry, is_trading_day)) / YEAR_MIN
