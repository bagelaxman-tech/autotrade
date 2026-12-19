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
                tick: float, offset_ticks: int, band_pct: float) -> float:
    """Buy at the offer plus a few ticks; sell at the bid minus a few ticks.

    Refuses if there is no quote on the needed side, or if the price would be
    more than band_pct away from the last traded price.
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
    if gap > band_pct:
        raise PriceRejected(
            f"Limit ₹{price:.2f} is {gap:.1f}% from last price ₹{ltp:.2f} "
            f"(guard is {band_pct:g}%). The market may be too thin.")
    return price
