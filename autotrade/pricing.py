"""Limit prices from live bid/offer, with a price-band guard."""
from __future__ import annotations

from decimal import ROUND_DOWN, ROUND_UP, Decimal


class PriceRejected(Exception):
    pass


def round_to_tick(price: float, tick: float, up: bool) -> float:
    p, t = Decimal(str(price)), Decimal(str(tick))
    steps = (p / t).quantize(Decimal(1), rounding=ROUND_UP if up else ROUND_DOWN)
    return float(steps * t)


def limit_price(side: str, bid: float | None, ask: float | None, ltp: float,
                tick: float, offset_ticks: int, band_pct: float, min_band_ticks: int = 0) -> float:
    """Buy at the offer plus a few ticks; sell at the bid minus a few ticks.

    Refuses if there is no quote on the needed side, or if the price would be
    more than band_pct away from the last traded price. On very cheap options a
    couple of ticks is already several percent, so the band is never narrower
    than min_band_ticks ticks.
    """
    if ltp is None or ltp <= 0:
        raise PriceRejected("No last price for this contract")
    if side == "BUY":
        if not ask:
            raise PriceRejected("No sellers in the order book (no offer price)")
        price = round_to_tick(ask + offset_ticks * tick, tick, up=True)
    elif side == "SELL":
        if not bid:
            raise PriceRejected("No buyers in the order book (no bid price)")
        price = round_to_tick(max(bid - offset_ticks * tick, tick), tick, up=False)
    else:
        raise ValueError("side must be BUY or SELL")

    gap = abs(price - ltp) / ltp * 100
    allowed = max(band_pct / 100 * ltp, min_band_ticks * tick)
    if abs(price - ltp) > allowed + 1e-9:
        raise PriceRejected(
            f"Limit ₹{price:.2f} is {gap:.1f}% from last price ₹{ltp:.2f} "
            f"(guard is {band_pct:g}%). The market may be too thin.")
    return price


def offset_limit(side: str, bid: float | None, ask: float | None, ltp: float, tick: float,
                 offset: float, band_pct: float, min_band_ticks: int = 0) -> float:
    """Limit price at last price + offset points (the chain's -10..+10 buttons).

    Toward the market (buy +, sell -) the order fills at the best price, so the
    guard checks that best price against the last price, as for a normal tap.
    Away from the market (buy -, sell +) the order waits; no guard is needed.
    """
    if ltp is None or ltp <= 0:
        raise PriceRejected("No last price for this contract")
    if side not in ("BUY", "SELL"):
        raise ValueError("side must be BUY or SELL")
    price = round_to_tick(max(ltp + offset, tick), tick, up=offset > 0)
    aggressive = (side == "BUY") == (offset > 0)
    if aggressive:
        touch = ask if side == "BUY" else bid
        if not touch:
            raise PriceRejected("No sellers in the order book (no offer price)" if side == "BUY"
                                else "No buyers in the order book (no bid price)")
        allowed = max(band_pct / 100 * ltp, min_band_ticks * tick)
        if abs(touch - ltp) > allowed + 1e-9:
            raise PriceRejected(f"Best {'offer' if side == 'BUY' else 'bid'} ₹{touch:.2f} is "
                                f"{abs(touch - ltp) / ltp * 100:.1f}% from last price ₹{ltp:.2f} "
                                f"(guard is {band_pct:g}%). The market may be too thin.")
    return price
