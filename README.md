# One-tap Nifty options (Zerodha Kite Connect)

A small app that runs on your own computer and buys or sells the at-the-money
Nifty 50 call or put with one key press, always as a limit order priced from
the live bid and offer.

**This build is practice mode only.** It logs the exact order it would send to
Kite and simulates the fill from live prices. Nothing is sent to Zerodha. Live
trading needs the Mumbai static-IP relay (build plan phases 4 and 5) and is
refused by this version.

## Keys

| Key | Action |
| --- | --- |
| `1` | Buy at-the-money CALL (CE) |
| `3` | Sell your open CALL |
| `7` | Buy at-the-money PUT (PE) |
| `9` | Sell your open PUT |
| `Shift+K` | Kill switch: cancel open buys and exit everything |

Calls are blue and puts are orange, always labelled CALL or PUT. Sell only
closes a position you hold; the tool never sells options short.

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp config.example.toml config.toml # edit settings
```

### Practise on made-up prices (no Kite account needed)

```bash
python -m autotrade --sim
```

Open http://127.0.0.1:8765.

### Practise on real live prices

1. Create a Kite Connect app at https://developers.kite.trade (Connect plan,
   for live prices). Set its redirect URL to
   `http://127.0.0.1:8765/kite/callback`.
2. `cp .env.example .env` and put your API key and secret in `.env`. Keep this
   file private: don't commit it or share it.
3. `python -m autotrade`, open http://127.0.0.1:8765 and click **Log in with
   Kite**. Log in again each trading morning (Kite tokens expire at 6 AM).

## What every tap checks

- Market open (weekends, `holidays` in config.toml, special sessions).
- Contract comes from Kite's instrument list for the nearest expiry; the
  CE/PE type is checked against the key pressed before sending.
- Expiry-day cut-off (default 3:00 PM) for new entries.
- Live prices less than 2 seconds old.
- Limit price = offer + 1 tick (buy) or bid − 1 tick (sell), refused if more
  than 3% from the last price.
- Max 1 lot (65 units) per order, max 2 open positions.
- Max 2 orders a second, and a double-tap guard.
- Daily loss limit (₹40,000) blocks new entries for the day.

The day's loss counts booked losses plus open positions marked at the bid.
Warnings appear at ₹1,20,000 and ₹2,00,000. At ₹3,20,000 the tool sells every
open position with limit orders 2 ticks under the bid, re-priced every second,
and blocks new entries for the day.

Stop-loss and target are settings (`stop_loss_points`, `target_points` or the
`_pct` versions) and are **not set** by default.

Every tap, order, fill and refusal is written to `logs/YYYY-MM-DD.jsonl`,
including the exact `kite.place_order` parameters.

## Tests

```bash
pip install -r requirements-dev.txt
pytest
```

## Not in this build yet

- Mumbai static-IP relay and live order placement (phases 4 and 5).
- Running auto-sell on the server so it survives the laptop sleeping.
- Phone alerts, margin check, unfilled-entry handling, slippage report.

[kite-scalp](https://github.com/anoopg1/scalper) was read as a reference only.
It has no license, so no code was copied from it.
