# Android app

The Android app is a remote control for the autotrade server. It has big
BUY/SELL CALL and PUT buttons, positions, today's P&L against the loss
limit, an activity feed, phone alerts and the kill switch.

## Why the phone doesn't talk to Kite

Zerodha only accepts API orders from the static IP registered on your Kite
Connect app. A phone's IP changes all the time, so the phone can never place
orders itself. Instead:

```
Android app ──HTTPS (Tailscale)──▶ Mumbai VPS: proxy ─▶ autotrade (127.0.0.1:8765) ──▶ Kite
```

- The server runs on a small VPS in Mumbai whose static IP you register with
  Zerodha. All checks (market hours, price freshness, price band, lot and
  position limits, ₹10k daily kill switch, ₹20k profit lock, 15/30 point
  stop-loss and target) run there, exactly as on the desktop.
- Stop-loss, target and the loss limit keep working when your phone is
  locked, out of signal or switched off, because they run on the server.
- The phone holds only the server address and a phone token. It never sees
  your Kite API key, secret, password or TOTP.

**This build is still practice mode only.** Orders are logged and fills are
simulated. Live order placement is phase 4/5 of the build plan.

## Why a native Kotlin app

Built with Kotlin and Jetpack Compose, with no third-party libraries beyond
AndroidX:

- Reliable vibration and high-priority notifications for stop-loss, target,
  loss warnings and the kill switch.
- The phone token is encrypted with a key held in the Android Keystore.
- Single taps with haptic feedback, no browser chrome, works in one hand.
- The server stays the single source of truth; the app is a thin client, so
  there is no second copy of the trading rules to keep in sync.

A PWA of the existing page or Flutter would also work, but alerts and secure
storage are weaker on a PWA, and Flutter adds a toolchain for no gain here.

## Server setup (Mumbai VPS)

1. Rent a small Linux VPS in Mumbai (for example AWS Lightsail or EC2 in
   ap-south-1, or Vultr Mumbai) with a static IP.
2. Register that IP on your Kite Connect app at developers.kite.trade.
3. Install the app as in the main README (`pip install -r requirements.txt`).
4. Put your Kite key and secret in `.env` on the server (never in chat or git).
5. Make the phone token on the server and add it to `.env`:

   ```bash
   python -c "import secrets; print('AUTOTRADE_PHONE_TOKEN=' + secrets.token_urlsafe(32))" >> .env
   ```

6. Install Tailscale on the VPS and on your phone, signed in to the same
   account. Then, on the VPS:

   ```bash
   sudo tailscale up
   sudo tailscale serve --bg 8765
   tailscale serve status      # shows https://<vps-name>.<tailnet>.ts.net
   ```

   This gives the server an HTTPS address that only your own devices can
   reach. Nothing is opened to the public internet.

7. In `config.toml` on the server:

   ```toml
   phone_hosts = ["<vps-name>.<tailnet>.ts.net"]
   ```

8. Set the Kite app's redirect URL to
   `https://<vps-name>.<tailnet>.ts.net/kite/callback`.
9. Start it: `python -m autotrade` (or `python -m autotrade --sim` for made-up
   prices). Use a systemd service or `tmux` to keep it running.

### What the phone can and cannot reach

Requests that come through the proxy can reach only `/api/v1/*` (bearer token
required), `/login` (with a single-use link the app requests, valid 2
minutes) and Kite's `/kite/callback`. The desktop page and its routes are
refused. The server still listens on 127.0.0.1 only.

## Install the app

Each push builds a debug APK in GitHub Actions ("Android app" workflow). Open
the latest run, download `one-tap-nifty-debug-apk`, unzip it and install
`app-debug.apk` on the phone (allow "install unknown apps" for your browser or
file manager).

Or build it yourself with Android Studio: open the `android/` folder and run.

## First run

1. Open the app, enter `https://<vps-name>.<tailnet>.ts.net` and the phone
   token, tap **Test and save**.
2. Each trading morning tap **Log in to Kite**. Kite's own login page opens in
   your browser; when it says "Kite login finished", go back to the app.
3. Allow notifications so you get stop-loss, target and loss-limit alerts.

## Buttons

| Button | Same as desktop key |
| --- | --- |
| BUY CALL | `1` |
| SELL CALL | `3` |
| BUY PUT | `7` |
| SELL PUT | `9` |
| KILL SWITCH | `Shift+K` |

Each button sends one request and is disabled until the server answers. The
server's double-tap guard and order-rate limit apply as on the desktop.

## Try it without a VPS

On your laptop run `AUTOTRADE_PHONE_TOKEN=<token> python -m autotrade --sim`,
plug the phone in by USB with USB debugging on, and run
`adb reverse tcp:8765 tcp:8765`. In the app use `http://127.0.0.1:8765` and
the same token.

## Limits of this version

- The app refreshes once a second while it is on screen. Alerts arrive while
  the app is open or recently backgrounded; closed-app push alerts (Firebase
  or ntfy) are a possible next step. Protective exits don't depend on it.
- Live order placement is not in this build (practice mode only).
