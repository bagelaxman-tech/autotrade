# Simulation results (practice mode, synthetic data)

Run with `python -m autotrade.scenarios --days 200` on 19 Dec 2026. Every run
goes through the real engine and guards, with made-up but realistic prices.
A simple test bot presses the keys. **The bot is not a strategy and the
profit numbers are not a forecast.** The point is to check that the guards do
their job.

## What the synthetic market does

- Nifty moves like a real index (about 13% yearly volatility), with calm and
  busy stretches, sudden volatility spikes and rare 0.3–0.6% jumps.
- Option premiums come from Black-Scholes with a volatility smile, and lose
  value as expiry gets closer (fastest on expiry day).
- Bid/offer spreads widen when the market is fast.
- Fills slip: about 45% of orders fill 1–2 ticks worse than the price at the
  moment of the tap, and more in fast markets.

## Named scenarios (1 lot = 65 units, 15-point stop, 30-point target)

| Scenario | Nifty | Trades | Result | What it showed |
| --- | --- | --- | --- | --- |
| Trend day | 24,000 → 24,579 | 18 (8 targets, 9 stops) | +₹7,914 | Targets and stops both fire; most stop exits landed within 0.5 points of the stop |
| Rally then reversal | 24,000 → 23,863 | 20 (5 targets, 14 stops) | −₹2,405 | Stop-losses cap each loss near ₹1,000; ₹5,000 warning appeared |
| Falling market, dip buying | 24,000 → 22,012 | 32 (7 targets, 24 stops) | −₹10,069 | ₹5k and ₹7.5k warnings, then the kill switch sold everything at ₹10,069 and refused 200 more taps |
| Big trend day | 24,000 → 24,818 | 16 (11 targets) | +₹21,102 | Profit lock fired at ₹21,102 once flat; later taps were refused |
| Expiry day, flat market | 24,000 → 24,054 | 1 | −₹1,229 | An ATM option lost a third of its value in one hour with Nifty flat; entries after 3:00 PM were refused 24 times |

On expiry day the ATM put went from about ₹42 at 1 PM to ₹2.40 at the close.

## 200 random days

| Measure | Result |
| --- | --- |
| Kill switch fired | 18 days; the final loss was ₹10,000 to ₹10,166 every time |
| Profit lock fired | 7 days, between ₹20,176 and ₹21,850 |
| Worst day without the kill switch | −₹8,489 |
| Trades per day | about 20 |
| Exits | 61% stop-loss, 35% target, 4% time exit / kill switch |
| Entry and exit slippage (taps) | about ₹0.02 per unit on average |
| Stop-loss exit vs stop price | 0.9 points worse on average, 2.2 points at the 95th percentile, **40.8 points worst** (a sudden jump went straight through the stop) |

## Takeaways

1. The ₹10,000 kill switch holds. It overshot by at most ₹166 because it sells
   at the bid after the limit is crossed.
2. A stop-loss is not a guaranteed price. In a sudden jump, one stop filled
   40 points (about ₹2,650 on 1 lot) below its level. A stop-loss order
   placed at the exchange (on the "improvements" list) would not fix gaps
   either, but it keeps working if the laptop or app stops.
3. With 1 lot, reaching ₹20,000 needs roughly ten more 30-point winners than
   losers, which only happened on strong one-way days (7 of 200).
4. Holding an option on expiry afternoon in a flat market loses money fast.
