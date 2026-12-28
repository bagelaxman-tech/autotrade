"""Local web app: login with Kite, live prices, one-tap keys. Listens on 127.0.0.1 only."""
from __future__ import annotations

import argparse
import dataclasses
import logging
import secrets
import threading
import time
from datetime import date, timedelta
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from . import phone_api

from .broker import DryRunBroker
from .candles import Candles, sim_backfill, sim_prev_day
from .market_calendar import now_ist
from .config import Settings, load_credentials, load_settings
from .engine import Engine
from .instruments import OptionChain
from .market import KiteFeed, QuoteStore, make_sim_chain

log = logging.getLogger("autotrade")
UI = (Path(__file__).parent / "ui.html").read_text(encoding="utf-8")
ALLOWED_HOSTS = {"127.0.0.1", "localhost"}
PROXY_HEADERS = ("x-forwarded-for", "x-forwarded-host", "forwarded", "tailscale-user-login")


def page_token(settings: Settings) -> str:
    """Kept in the log folder so an open page keeps working after the app restarts."""
    path = Path(settings.log_dir) / ".page_token"
    try:
        tok = path.read_text(encoding="utf-8").strip()
        if len(tok) >= 32:
            return tok
    except OSError:
        pass
    tok = secrets.token_urlsafe(24)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(tok, encoding="utf-8")
    except OSError:
        pass
    return tok


class AppState:
    def __init__(self, settings: Settings, sim: bool):
        self.s, self.sim = settings, sim
        self.token = page_token(settings)  # secret only our own page knows: other sites can't tap
        self.quotes = QuoteStore()
        self.engine: Engine | None = None
        self.practice_engine: Engine | None = None   # kept while LIVE is on, to switch back
        self.kite = None
        self.feed = None
        self.user = None
        self.creds = load_credentials()
        self.candles = Candles()          # Nifty 50 chart on the option chain page
        self.prev_day: dict | None = None  # previous session's high / low / close, for pivots
        self.replay = None                 # ReplayMarket when playing back a past day
        self.replay_info: dict | None = None

    def start_engine(self, rows: list[dict], slippage=None, clock=None) -> None:
        chain = OptionChain(rows, self.s.underlying)
        broker = DryRunBroker(self.quotes, self.s.product, slippage=slippage)
        self.engine = (Engine(self.s, chain, self.quotes, broker) if clock is None
                       else Engine(self.s, chain, self.quotes, broker, clock=clock))
        self.engine.candles = self.candles
        if self.sim and self.replay is None:
            self.engine.auto.use_files("-sim")      # made-up prices never mix with the real record
        threading.Thread(target=self._loop, daemon=True, name="monitor").start()

    def _loop(self) -> None:
        last_sub = 0.0
        while True:
            try:
                self.engine.monitor()
                idx = self.quotes.get(self.s.index_token)
                if self.replay is not None:
                    self.candles.set_bars(self.replay.bars_so_far())   # that day's real bars so far
                elif idx is not None:
                    self.candles.add(idx.ts, idx.ltp)
                if self.feed is not None and isinstance(self.feed, KiteFeed) and time.time() - last_sub > 5:
                    spot = self.engine.spot()
                    if spot:
                        self.feed.resubscribe(self.engine.chain.near_tokens(self.engine.expiry(), spot))
                    last_sub = time.time()
            except Exception:  # keep monitoring no matter what
                log.exception("monitor loop error")
            time.sleep(0.5)


def _load_history(st: AppState) -> None:
    """Today's earlier Nifty minutes and the previous day's high/low/close for the chart and the
    CALL/PUT suggestion. Kite's historical data needs its paid add-on; without it, Yahoo is used."""
    now = now_ist()
    got_bars = got_prev = False
    try:
        rows = st.kite.historical_data(st.s.index_token, now.replace(hour=9, minute=15, second=0, microsecond=0),
                                       now, "minute")
        st.candles.backfill([(r["date"].timestamp(), r["open"], r["high"], r["low"], r["close"]) for r in rows])
        got_bars = bool(rows)
    except Exception as e:
        log.info("Kite history not available (%s); trying Yahoo", e)
    try:
        days = st.kite.historical_data(st.s.index_token, now - timedelta(days=10), now, "day")
        prev = [d for d in days if d["date"].date() < now.date()]
        if prev:
            d = prev[-1]
            st.prev_day = {"h": d["high"], "l": d["low"], "c": d["close"]}
            got_prev = True
    except Exception as e:
        log.info("Kite previous day not available (%s); trying Yahoo", e)
    if got_bars and got_prev:
        return
    try:
        from .replay import fetch_yahoo
        y = fetch_yahoo(now.date())
        if not got_bars:
            done = [b for b in y["bars"] if b[0] + 60 <= now.timestamp()]   # completed minutes only
            st.candles.backfill([tuple(b) for b in done])
            log.info("Loaded %d Nifty minutes from Yahoo for the chart", len(done))
        if not got_prev and y.get("prev_day"):
            st.prev_day = y["prev_day"]
    except BaseException as e:   # fetch_yahoo raises SystemExit when there is nothing; never stop the app
        log.info("Nifty history not loaded from Yahoo either (%s); the chart starts from now", e)


def create_app(settings: Settings, sim: bool = False, replay: dict | None = None,
               speed: float = 1.0, start: str = "09:15") -> FastAPI:
    """replay: a day saved by `python -m autotrade.replay fetch` (see replay.load_day)."""
    if replay is not None:
        sim = True                                   # practice only, never Kite orders
        settings = dataclasses.replace(settings, log_dir=str(Path(settings.log_dir) / "replay" / "run"))
        run_dir = Path(settings.log_dir)
        run_dir.mkdir(parents=True, exist_ok=True)
        for old in [*run_dir.glob("day-state-*.json"), *run_dir.glob("practice-positions.json")]:
            old.unlink()                             # every replay starts a fresh day
    st = AppState(settings, sim)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.st = st

    phone_token = phone_api.phone_token()
    phone_hosts = {h.lower() for h in settings.phone_hosts}
    ui_users = {u.strip().lower() for u in settings.phone_ui_users if u.strip()}

    from . import remote
    gate = remote.PinGate(remote.pin_from_env() if settings.remote_access != "off" else None)
    app.state.pin_gate = gate

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        host = (request.headers.get("host") or "").split(":")[0].lower()
        client = request.client.host if request.client else ""
        if client not in ("127.0.0.1", "::1", "testclient"):
            # Another device (phone, tablet, other PC): only your tailnet / home network, only with the PIN.
            if not remote.client_allowed(client, settings.remote_access):
                return JSONResponse({"error": "local only"}, status_code=403)
            if gate.pin is None:
                return JSONResponse({"error": "Set AUTOTRADE_PIN (6+ characters) in .env on the laptop and "
                                              "restart the app to open it from other devices."}, status_code=403)
            path = request.url.path
            if path == "/pin":
                if request.method == "POST":
                    from urllib.parse import parse_qs
                    form = parse_qs((await request.body()).decode("utf-8", "replace"))
                    nxt = (form.get("next") or ["/chain"])[0]
                    if gate.locked(client):
                        return HTMLResponse(remote.pin_page("Too many wrong tries. Wait 5 minutes.", nxt), 429)
                    tok = gate.try_pin(client, (form.get("pin") or [""])[0])
                    if tok is None:
                        return HTMLResponse(remote.pin_page("Wrong PIN.", nxt), 403)
                    nxt = nxt if nxt.startswith("/") and not nxt.startswith("//") else "/chain"
                    r = RedirectResponse(nxt, status_code=303)
                    r.set_cookie(remote.COOKIE, tok, max_age=remote.SESSION_S, httponly=True, samesite="strict")
                    return r
                return HTMLResponse(remote.pin_page(nxt=request.query_params.get("next", "/chain")))
            if not gate.ok(request.cookies.get(remote.COOKIE)):
                if request.method == "GET" and not path.startswith("/api/"):
                    return RedirectResponse(f"/pin?next={path}", status_code=303)
                return JSONResponse({"error": "Enter the PIN first (reload the page)."}, status_code=401)
            if path in ("/login", "/kite/callback"):
                return JSONResponse({"error": "Log in with Kite on the laptop itself; Kite sends you back to "
                                              "127.0.0.1 there."}, status_code=403)
            return await call_next(request)
        # The phone reaches us through a reverse proxy on this machine.
        proxied = host in phone_hosts or any(h in request.headers for h in PROXY_HEADERS)
        ts_user = (request.headers.get("tailscale-user-login") or "").strip().lower()
        if proxied and ts_user and ts_user in ui_users:
            # Your own phone over Tailscale Serve (only your tailnet can reach it, and Tailscale
            # vouches for who you are): the full screens, same as on the laptop.
            return await call_next(request)
        if proxied:
            path = request.url.path
            if phone_token is None or not phone_api.phone_path_allowed(path):
                return JSONResponse({"error": "not available from the phone"}, status_code=403)
            if path == "/":
                return phone_api.done_page()  # where Kite's login lands; never the desktop page
            if path == "/login" and not app.state.phone_links.use(request.query_params.get("once")):
                return JSONResponse({"error": "login link expired; tap Log in again in the app"},
                                    status_code=403)
        elif host not in ALLOWED_HOSTS:
            return JSONResponse({"error": "local only"}, status_code=403)
        return await call_next(request)

    def check_token(request: Request):
        if not secrets.compare_digest(request.headers.get("x-autotrade-token", ""), st.token):
            raise HTTPException(403, "This page is out of date (the app was restarted). "
                                     "Reload the page and tap again.")

    if replay is not None:
        import random
        from .market_calendar import MarketCalendar
        from .replay import ReplayClock, ReplayFeed, ReplayMarket
        from .sim import sim_start, slippage_model
        day = replay["date"]
        settings.special_sessions.setdefault(day.isoformat(), ["09:15", "15:30"])
        clock = ReplayClock(sim_start(day, start), speed)
        rows = make_sim_chain(day, spot=replay["bars"][0][1], lot_size=settings.expected_lot_size)
        chain = OptionChain(rows, settings.underlying)
        mkt = ReplayMarket(chain, chain.current_expiry(day), st.quotes, settings.index_token, replay,
                           random.Random(7), MarketCalendar(settings).is_trading_day)
        st.feed = ReplayFeed(mkt, clock)
        st.feed.start()
        st.replay, st.prev_day = mkt, replay.get("prev_day")
        st.candles.set_bars(mkt.bars_so_far())
        st.replay_info = {"date": day.isoformat(), "speed": clock.speed,
                          "real_options": bool(replay.get("options")), "clock": clock}
        st.start_engine(rows, slippage=slippage_model(random.Random(), mkt), clock=clock)
        st.user = f"Replay of {day:%a %d %b %Y} (practice)"
    elif sim:
        today = now_ist().date()
        # Practice with made-up prices: treat today as open all day.
        settings.special_sessions.setdefault(today.isoformat(), ["00:00", "23:59"])
        import random
        from .market_calendar import MarketCalendar
        from .sim import LiveSim, MarketParams, RealisticMarket, slippage_model
        rows = make_sim_chain(today, lot_size=settings.expected_lot_size)
        chain = OptionChain(rows, settings.underlying)
        rng = random.Random()
        mkt = RealisticMarket(chain, chain.current_expiry(today), st.quotes, settings.index_token,
                              MarketParams(), rng, MarketCalendar(settings).is_trading_day)
        st.feed = LiveSim(mkt)
        st.feed.start()
        q = st.quotes.get(settings.index_token)
        prev_close = getattr(mkt, "prev_spot", None) or q.close or q.ltp
        st.candles.backfill(sim_backfill(now_ist(), q.ltp, prev_close, minutes=375))  # made-up earlier bars
        st.prev_day = sim_prev_day(prev_close)
        st.start_engine(rows, slippage=slippage_model(random.Random(), mkt))
        st.user = "Simulated prices (no Kite login)"

    @app.get("/", response_class=HTMLResponse)
    def index():
        return UI.replace("__TOKEN__", st.token)

    @app.get("/login")
    def login():
        from kiteconnect import KiteConnect
        if not st.creds["api_key"] or not st.creds["api_secret"]:
            raise HTTPException(400, "Set KITE_API_KEY and KITE_API_SECRET in the .env file first")
        st.kite = KiteConnect(api_key=st.creds["api_key"])
        return RedirectResponse(st.kite.login_url())

    @app.get("/kite/callback")
    def callback(request_token: str | None = None, status: str | None = None):
        if status != "success" or not request_token or st.kite is None:
            raise HTTPException(400, "Kite login did not complete")
        sess = st.kite.generate_session(request_token, api_secret=st.creds["api_secret"])
        st.kite.set_access_token(sess["access_token"])
        prof = st.kite.profile()
        funds = st.kite.margins("equity").get("available", {}).get("live_balance")
        st.user = f"{prof.get('user_name')} · funds ₹{funds:,.0f}" if funds is not None else prof.get("user_name")
        rows = st.kite.instruments("NFO")  # today's list: expiries, strikes, lot size, CE/PE
        st.start_engine(rows)
        idx = st.kite.ltp("NSE:NIFTY 50")["NSE:NIFTY 50"]["last_price"]
        tokens = [settings.index_token] + st.engine.chain.near_tokens(st.engine.expiry(), idx)
        st.feed = KiteFeed(st.creds["api_key"], sess["access_token"], st.quotes)
        st.feed.start(tokens)
        threading.Thread(target=_load_history, args=(st,), daemon=True, name="history").start()
        return RedirectResponse("/")

    @app.get("/api/state")
    def state():
        if st.engine is None:
            return {"logged_in": False, "mode": "PRACTICE" if settings.dry_run else "LIVE"}
        return {"logged_in": True, "user": st.user, "sim": sim, **st.engine.state()}

    @app.post("/api/tap/{action}/{opt}")
    def tap(action: str, opt: str, request: Request):
        check_token(request)
        if st.engine is None:
            raise HTTPException(409, "Log in first")
        res = st.engine.tap(action.upper(), opt.upper())
        res.pop("order", None)
        return res

    @app.post("/api/mode/{mode}")
    def set_mode(mode: str, request: Request, confirm: str = ""):
        """Switch between practice and LIVE (real Kite orders). Only with nothing open."""
        check_token(request)
        if st.engine is None:
            raise HTTPException(409, "Log in first")
        mode = mode.lower()
        eng = st.engine
        if eng.positions or eng.broker.open_orders:
            return {"ok": False, "error": "Close all positions and cancel open orders before switching mode."}
        if mode == "practice":
            if st.practice_engine is None:
                return {"ok": True, "mode": "PRACTICE"}
            st.engine, st.practice_engine = st.practice_engine, None
            st.engine._event("info", "Switched back to PRACTICE. No real orders will be sent.")
            return {"ok": True, "mode": "PRACTICE"}
        if mode != "live":
            raise HTTPException(404, "Use live or practice")
        if not eng.s.dry_run:
            return {"ok": True, "mode": "LIVE"}
        if sim or st.kite is None or getattr(st.kite, "access_token", None) is None:
            return {"ok": False, "error": "LIVE needs a real Kite login (not --sim). Log in with Kite first."}
        if confirm != "LIVE":
            return {"ok": False, "error": 'Type LIVE (capitals) to confirm real orders.'}
        import dataclasses
        from .broker import KiteBroker
        live_s = dataclasses.replace(settings, dry_run=False)
        live = Engine(live_s, eng.chain, st.quotes, KiteBroker(st.kite, settings.product))
        try:
            live.candles = st.candles
            live.go_live(st.kite.positions().get("net", []))
            others = [o for o in st.kite.orders() if o.get("status") in ("OPEN", "TRIGGER PENDING")]
            if others:
                live._event("warn", f"{len(others)} order(s) already open in Kite that this app didn't place. "
                                    f"They are not managed here.")
        except Exception as e:
            return {"ok": False, "error": f"Couldn't read your Kite positions, so LIVE stays off: {e}"}
        st.practice_engine, st.engine = eng, live
        live._event("danger", "LIVE: taps now send REAL orders to Kite. Loss limit, profit lock and exits apply.")
        return {"ok": True, "mode": "LIVE"}

    @app.post("/api/range/start")
    def range_start(request: Request, strike: int, opt: str, buy: float, sell: float, qty: int,
                    sideways: bool = False):
        check_token(request)
        if st.engine is None:
            raise HTTPException(409, "Log in first")
        return st.engine.range.start(strike, opt.upper(), buy, sell, qty, sideways)

    @app.post("/api/range/stop")
    def range_stop(request: Request):
        check_token(request)
        if st.engine is None:
            raise HTTPException(409, "Log in first")
        return st.engine.range.stop()

    @app.post("/api/auto/{what}")
    def auto(what: str, request: Request):
        """Automatic breakout trades, PRACTICE only: start refuses in LIVE."""
        check_token(request)
        if st.engine is None:
            raise HTTPException(409, "Log in first")
        if what not in ("start", "stop"):
            raise HTTPException(404, "Use start or stop")
        return st.engine.auto.start() if what == "start" else st.engine.auto.stop()

    @app.post("/api/kill")
    def kill(request: Request):
        check_token(request)
        if st.engine is None:
            raise HTTPException(409, "Log in first")
        return st.engine.kill_switch()

    from . import chain_view
    chain_view.register(app, st, check_token)
    phone_api.register(app, st, phone_token)
    return app


def main() -> None:
    ap = argparse.ArgumentParser(description="One-tap Nifty options (practice mode by default)")
    ap.add_argument("--config", default=None, help="path to config.toml")
    ap.add_argument("--sim", action="store_true", help="practise with made-up prices, no Kite login")
    ap.add_argument("--replay", metavar="YYYY-MM-DD", default=None,
                    help="replay a saved day; the market opens when the app starts (practice only)")
    ap.add_argument("--speed", type=float, default=1.0, help="replay speed, e.g. 5 = five times faster")
    ap.add_argument("--start", default="09:15", help="replay start time HH:MM (default 09:15)")
    ap.add_argument("--port", type=int, default=None, help="port (default from config, 8765)")
    ap.add_argument("--host", default=None, help='listen address, e.g. 0.0.0.0 (needs --remote and AUTOTRADE_PIN)')
    ap.add_argument("--remote", choices=("off", "tailscale", "lan"), default=None,
                    help="let other devices open the app with the PIN: tailscale = your tailnet, lan = also home Wi-Fi")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    s = load_settings(args.config)
    if args.port:
        s = dataclasses.replace(s, port=args.port)
    if args.host or args.remote:
        s = dataclasses.replace(s, host=args.host or s.host, remote_access=args.remote or s.remote_access)
        if s.host not in ("127.0.0.1", "localhost", "::1") and s.remote_access == "off":
            raise SystemExit("--host other than 127.0.0.1 needs --remote tailscale or --remote lan "
                             "(and AUTOTRADE_PIN in .env).")
    if not s.dry_run:
        raise SystemExit("Keep dry_run = true. Real orders are switched on from the screen after "
                         "logging in with Kite (LIVE button), and the app always starts in practice.")
    import uvicorn
    print(f"\n  Practice mode. Open http://127.0.0.1:{s.port}\n")
    if s.remote_access != "off":
        from . import remote
        if remote.pin_from_env() is None:
            print("  remote_access is on but AUTOTRADE_PIN (6+ characters) is missing from .env: "
                  "other devices will be refused.\n")
        who = "devices on your Tailscale network" if s.remote_access == "tailscale" else \
            "devices on your Tailscale network AND anyone on your home Wi-Fi"
        import socket
        try:
            ips = sorted({a[4][0] for a in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
                          if remote.client_allowed(a[4][0], s.remote_access)})
        except OSError:
            ips = []
        for ip in ips:
            print(f"  On your phone: http://{ip}:{s.port}/chain")
        print(f"  Other devices: {who} can open http://<this laptop's IP>:{s.port}/chain after entering "
              "the PIN.\n  Public internet addresses are always refused. Kite login only on this laptop.\n")
    load_credentials()  # loads .env so the phone token check below sees it
    if phone_api.phone_token():
        print("  Phone API on (/api/v1). Reach it only through your HTTPS proxy.\n")
    replay = None
    if args.replay:
        from .replay import load_day, replay_path
        replay = load_day(replay_path(s.log_dir, date.fromisoformat(args.replay)))
        print(f"  Replaying {replay['date']:%a %d %b %Y} from {args.start} at {args.speed:g}x speed. "
              "Practice orders only.")
    uvicorn.run(create_app(s, sim=args.sim, replay=replay, speed=args.speed, start=args.start),
                host=s.host, port=s.port, log_level="warning")


if __name__ == "__main__":
    main()
