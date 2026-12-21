"""One real Kite order meant to be REJECTED, to prove the Kite connection works end to end.

What it sends (and nothing else):
  BUY 1 lot of the at-the-money NIFTY CALL, nearest expiry, NFO
  variety=regular (never AMO), product=MIS, order_type=LIMIT, price=₹0.05, validity=DAY, tag=conntest

Why it can't hurt:
  * It refuses to run while the market is open (weekdays 09:00-15:30 IST) unless you pass
    --allow-market-hours, so on a closed day Kite rejects it.
  * The limit is ₹0.05 on an at-the-money option that trades far above that, so even if Kite
    ever accepted it, it would not fill. If it is still open after 2 seconds, it is cancelled.
  * Afterwards it lists today's conntest orders and fails loudly if any is still pending.

Login: a browser window opens Zerodha's own login page. Type your password there, never in chat.
The API key and secret come from the .env file. Nothing secret is printed or saved.

Usage (from the autotrade folder):
  python tools/kite_order_test.py              # listens on 127.0.0.1:8765 for Kite's redirect
"""
from __future__ import annotations

import argparse
import sys
import threading
import time
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from autotrade.config import load_credentials  # noqa: E402
from autotrade.market_calendar import IST  # noqa: E402

PENDING = {"OPEN", "TRIGGER PENDING", "AMO REQ RECEIVED", "OPEN PENDING", "VALIDATION PENDING",
           "PUT ORDER REQ RECEIVED", "MODIFY PENDING", "MODIFY VALIDATION PENDING"}


def wait_for_token(port: int, timeout: float = 300) -> str:
    got: dict[str, str] = {}

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            q = parse_qs(urlparse(self.path).query)
            if "request_token" in q:
                got["t"] = q["request_token"][0]
                body = "Kite login done. You can close this tab and go back to the terminal."
            else:
                body = "Waiting for the Kite login..."
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(body.encode("utf-8"))

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    t0 = time.time()
    try:
        while "t" not in got and time.time() - t0 < timeout:
            time.sleep(0.2)
    finally:
        srv.shutdown()
    if "t" not in got:
        raise SystemExit("No Kite login within 5 minutes. Nothing was sent.")
    return got["t"]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765, help="port in your Kite app's redirect URL")
    ap.add_argument("--allow-market-hours", action="store_true")
    args = ap.parse_args()

    now = datetime.now(IST)
    open_now = now.weekday() < 5 and (9, 0) <= (now.hour, now.minute) < (15, 30)
    if open_now and not args.allow_market_hours:
        raise SystemExit("The market may be open now, so this order might not be rejected. Not sending.")

    creds = load_credentials()
    if not creds["api_key"] or not creds["api_secret"]:
        raise SystemExit("KITE_API_KEY / KITE_API_SECRET missing from .env. Nothing was sent.")

    from kiteconnect import KiteConnect
    kite = KiteConnect(api_key=creds["api_key"])
    print("Opening Zerodha's login page. Log in there; the script waits up to 5 minutes.")
    webbrowser.open(kite.login_url())
    token = wait_for_token(args.port)
    sess = kite.generate_session(token, api_secret=creds["api_secret"])
    kite.set_access_token(sess["access_token"])
    print(f"Logged in as {kite.profile().get('user_name')}.")

    spot = kite.ltp("NSE:NIFTY 50")["NSE:NIFTY 50"]["last_price"]
    rows = [r for r in kite.instruments("NFO")
            if r["name"] == "NIFTY" and r["instrument_type"] == "CE" and r["segment"] == "NFO-OPT"
            and r["expiry"] >= now.date()]
    expiry = min(r["expiry"] for r in rows)
    c = min((r for r in rows if r["expiry"] == expiry), key=lambda r: abs(r["strike"] - spot))
    order = dict(variety="regular", exchange="NFO", tradingsymbol=c["tradingsymbol"],
                 transaction_type="BUY", quantity=int(c["lot_size"]), product="MIS",
                 order_type="LIMIT", price=0.05, validity="DAY", tag="conntest")
    print(f"Nifty {spot}. Sending: BUY {order['quantity']} x {order['tradingsymbol']} "
          f"LIMIT ₹0.05, regular, MIS, DAY")

    order_id = None
    try:
        order_id = kite.place_order(**order)
        print(f"Kite accepted the request, order id {order_id}. Checking its status...")
    except Exception as e:  # the expected path on a closed day
        print(f"REJECTED by Kite before an order id: {type(e).__name__}: {e}")

    if order_id:
        time.sleep(2)
        hist = kite.order_history(order_id)
        last = hist[-1] if hist else {}
        print(f"Status: {last.get('status')} | message: {last.get('status_message')}")
        if last.get("status") in PENDING:
            kite.cancel_order(variety="regular", order_id=order_id)
            print("It was still pending, so it has been CANCELLED.")

    time.sleep(1)
    mine = [o for o in kite.orders() if o.get("tag") == "conntest"]
    for o in mine:
        print(f"  {o['order_id']}  {o['tradingsymbol']}  {o['status']}  {o.get('status_message') or ''}")
    still = [o for o in mine if o["status"] in PENDING]
    if still:
        raise SystemExit(f"WARNING: {len(still)} test order(s) still pending. Cancel them in Kite now.")
    print("Done. No test order is pending.")


if __name__ == "__main__":
    main()
