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

Calls are blue and puts are orange, always labelled CALL or PUT.

### Option chain

Open http://127.0.0.1:8765/chain (or **Option chain →** on the main screen).
Calls on the left, strikes in the middle, puts on the right, with the ATM
strike highlighted, in-the-money cells shaded and a line where Nifty is
trading. Columns: LTP, LTP change %, OI (lakh) with bars, OI change %,
volume, IV, bid/ask, and delta, theta, gamma, vega (toggle at the top). Pick
any listed expiry. Hover a row and press **B** or **S** on either side to buy
or sell that strike in one tap, through the same safety checks. A badge on the
strike shows lots you hold.

IV and greeks are worked out from the bid/ask mid with Black-Scholes
(6.5% rate). With a live Kite login, OI change counts from the first tick the
app sees today, because Kite's feed doesn't carry yesterday's OI. Sell only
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

The `--sim` screen uses a realistic synthetic market: Nifty-like moves with
volatility spikes, option prices that decay toward expiry, spreads that widen
in fast markets, and fills that sometimes slip a tick or two.

### Test whole days in seconds

```bash
python -m autotrade.scenarios --days 200 --out sim-out
```

Runs named scenarios (trend day, reversal, falling market and kill switch,
big day and profit lock, expiry day) plus random days through the real engine,
and writes `sim-out/results.json`. Latest results:
[docs/simulation-results.md](docs/simulation-results.md).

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
- Max 1 lot (65 units) per order. No limit on how many positions you open
  (set `max_open_positions` to add one).
- Max 2 orders a second, and a double-tap guard.
- Trading not stopped for the day by the loss limit.

## Loss limits and exits

The day's loss counts booked losses plus open positions marked at the bid.

- Warnings at ₹5,000 and ₹7,500.
- At ₹10,000 the kill switch fires: every open position is sold with limit
  orders 2 ticks under the bid, re-priced every second, and trading stops for
  the day. (`daily_loss_action = "block"` would only stop new entries.)
- ₹3,20,000 (80% of capital) stays as a last-resort backstop.
- Profit lock: once ₹20,000 profit is booked for the day and every position
  is closed, new entries are blocked for the rest of the day. Open positions
  are never closed early because of it.
- Each entry gets a stop-loss at a 10% loss, a target at a 20% gain, and a trailing
  stop that starts once the trade is up 10% and follows the best price 10% below it.
  Change them per trade in the positions panel, or for all trades with
  `stop_loss_pct`, `target_pct`, `trail_start_pct` and `trail_pct` (or the old
  `stop_loss_points` / `target_points`).
- The screen counts executed (chargeable) orders and estimates Zerodha's charges
  (₹20 per order, 0.15% STT on sells, exchange, SEBI, stamp duty, GST). Day P&L,
  the ₹10,000 loss limit and the ₹20,000 profit lock all count P&L after charges.

### Rules for new buys

These only refuse new buys. They never block a sell. Change them in `config.toml`;
0 (or `"off"`) turns one off.

| Rule | Default | Setting |
| --- | --- | --- |
| Loss per trade if the stop is hit, which caps the lots | ₹2,000 | `max_loss_per_trade` |
| Room left: a buy must fit in the daily limit if every open stop is hit | on with the rule above | |
| Break after a losing trade | 15 min | `loss_break_min` |
| Losing trades in a row that end the day | 3 | `max_losses_in_row` |
| Trades a day | 8 | `max_trades_per_day` |
| No buys while Nifty moves sideways, until it breaks out or trends | `"block"` | `sideways_rule` (`"warn"`, `"off"`) |

"Sideways" means that over the last hour Nifty's net move was under 20% of the distance
it travelled, and it is still inside that hour's range. It describes the past hour and
does not predict the next one. The rules cap losses; they don't make trades profitable.
A stop can fill below its price in a fast market, so a loss can go past the planned amount.

### Range rule (PRACTICE only)

**Range rule** on the chain page buys one option near a price, sells it at a higher
one, and repeats, for example buy near 88 and sell at 95. Start it from the form; it
is off after every restart. Each buy passes all the checks and rules above and gets the
normal stop-loss. The rule turns itself off when a trade ends any way other than at the
sell price, when a daily limit is reached, and at the expiry-day cut-off. Because the
sideways rule would stop it buying in a range, the form has a box to allow that.

### Auto breakout (PRACTICE only)

**Auto breakout** on the chain page makes one practice trade a day by itself on live prices:

1. From 9:15 to 10:15 it notes Nifty's high and low.
2. The first time Nifty goes above that high it buys 1 lot of the at-the-money CALL; below the
   low, the PUT. Nearest expiry, no new trade after 15:00.
3. The stop-loss is 28 points under the entry (₹1,820 a lot, about ₹1,920 with charges). There
   is no target.
4. It sells at 15:15 if the stop has not been hit.

It refuses to run in LIVE. Each buy passes the same checks and daily limits as a tap, except the
sideways rule. Your own practice trades share those limits, so they can block it.

Each morning: start the app before 9:15, log in with Kite, and leave the laptop awake until 15:30.
Auto breakout stays on from day to day until you turn it off. If the app starts late it loads the
morning's prices, and skips the day when the breakout was already missed.

Every day it ran is one line in `logs/auto-breakout.csv`, with entry, exit, charges and net result,
or the reason there was no trade. In past data the average was too close to zero to tell from luck
(`tools/strategy_compare.py`), so treat it as an experiment, not a proven strategy.

### LIVE follows your Kite account

In LIVE the app reads your Kite positions every 3 seconds (`watch_kite`):

- The daily loss limit counts everything traded in Kite today, not only this app's trades.
- A Nifty option you buy directly in Kite (NRML) gets the app's stop and target. MIS and
  short positions are listed but not managed.
- A position you close in Kite is dropped. Before every sell the app checks that you still
  hold it, so a stop can't sell something that is already gone.
- If you switch to LIVE when today's loss is already past the limit, new buys are blocked
  but open positions are not sold at once. Their own stops still apply.

The app can't block orders you place in Kite itself. For that, use Zerodha's Kill switch
(Profile > Segments). Stops run only while the app is on.
If you also set a GTT stop in Kite, cancel it when the position is closed.

Every tap, order, fill and refusal is written to `logs/YYYY-MM-DD.jsonl`,
including the exact `kite.place_order` parameters.

## Android app

An Android remote control for this server lives in `android/`. Because Kite
only takes orders from a registered static IP, the server runs on a Mumbai
VPS and the phone talks to it over HTTPS. See [docs/ANDROID.md](docs/ANDROID.md).

## Tests

```bash
pip install -r requirements-dev.txt
pytest
```

## Not in this build yet

- Mumbai static-IP relay and live order placement (phases 4 and 5).
- Running auto-sell on the server so it survives the laptop sleeping.
- Closed-app push alerts, margin check, unfilled-entry handling, slippage report.

[kite-scalp](https://github.com/anoopg1/scalper) was read as a reference only.
It has no license, so no code was copied from it.


## Real orders (LIVE)

The app always starts in practice. To send real orders:

1. Your Kite Connect app must list this computer's internet IP under allowed IPs
   (SEBI rule). Home IPs can change; if Kite says "No IPs configured", update it.
2. Run `python -m autotrade` (no `--sim`), log in with Kite, open the option chain.
3. Close everything, click the **PRACTICE** badge, type `LIVE` and press **Go live**.
   The badge turns red and blinks; every tap is now a real LIMIT order (1 lot).
4. Positions already open in Kite are picked up so the exits and limits apply to them.
   Kite's rejections (IP, margin, market closed, expired login) are shown in plain words.
5. **Back to practice** (only when flat) or restarting the app turns LIVE off.
   Live and practice keep separate day totals; the ₹10k kill switch and ₹20k lock apply to LIVE.

## On your phone

The chain page works on a phone: only OI and LTP per side, B and S always
visible, and tapping B or S opens a price sheet (+10 … -10 and BUY/SELL now).

The app listens on this computer only. To open it from your phone privately:

1. Install Tailscale on the laptop and the phone, signed in to the same account.
2. On the laptop: `tailscale serve --bg 8765` (Serve, not Funnel: Funnel is public).
3. In config.toml: `phone_hosts = ["<laptop-name>.<tailnet>.ts.net"]` and
   `phone_ui_users = ["<your Tailscale login e-mail>"]`, then restart the app.
4. On the phone open `https://<laptop-name>.<tailnet>.ts.net/chain`.

Log in with Kite on the laptop (Kite's redirect goes to 127.0.0.1). The laptop
must stay on and awake while you trade from the phone.

## Replay a past day (weekend practice)

Plays back a real trading day as if the market opens when the app starts. Practice orders only.

```
python -m autotrade.replay fetch 2026-12-18                # real Nifty minutes from Yahoo, no login (kept ~7 days)
python -m autotrade --replay 2026-12-18                    # opens at 09:15 of that day, real time
python -m autotrade --replay 2026-12-18 --speed 5 --start 11:00   # 5x faster, from 11:00
```

Nifty follows that day's real one-minute candles. Option prices are modelled from the real Nifty
move (IV from that day's India VIX). With `--source kite` (needs Kite's historical data add-on and
a Kite login; stop the app on port 8765 first) the real option prices are used too.
A purple REPLAY badge shows the replayed time. Replay logs go to `logs/replay/run/` and every
start is a fresh day.

## Open it from your phone on Wi-Fi or Tailscale (no Tailscale Serve)

1. Add a PIN of 6 or more characters to `.env` on the laptop: `AUTOTRADE_PIN=482913` (pick your own).
2. Start with `python -m autotrade --host 0.0.0.0 --remote lan` (add `--config ...` / `--replay ...` as usual).
   Use `--remote tailscale` to allow only your Tailscale devices (100.x addresses), not the home Wi-Fi.
3. Windows asks once whether Python may accept connections: allow **Private networks** only.
4. On the phone open `http://<laptop IP>:8765/chain` (the app prints the address), enter the PIN.

Public internet addresses are always refused. Five wrong PINs lock that device out for 5 minutes.
Log in with Kite on the laptop itself. The app still starts in practice mode.
The same settings can go in config.toml: `host = "0.0.0.0"`, `remote_access = "lan"`.
