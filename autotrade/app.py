"""Local web app: login with Kite, live prices, one-tap keys. Listens on 127.0.0.1 only."""
from __future__ import annotations

import argparse
import logging
import secrets
import threading
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse

from .broker import DryRunBroker
from .market_calendar import now_ist
from .config import Settings, load_credentials, load_settings
from .engine import Engine
from .instruments import OptionChain
from .market import KiteFeed, QuoteStore, make_sim_chain

log = logging.getLogger("autotrade")
UI = (Path(__file__).parent / "ui.html").read_text()
ALLOWED_HOSTS = {"127.0.0.1", "localhost"}


class AppState:
    def __init__(self, settings: Settings, sim: bool):
        self.s, self.sim = settings, sim
        self.token = secrets.token_urlsafe(24)  # per-run secret: only our own page can tap
        self.quotes = QuoteStore()
        self.engine: Engine | None = None
        self.kite = None
        self.feed = None
        self.user = None
        self.creds = load_credentials()

    def start_engine(self, rows: list[dict], slippage=None) -> None:
        chain = OptionChain(rows, self.s.underlying)
        broker = DryRunBroker(self.quotes, self.s.product, slippage=slippage)
        self.engine = Engine(self.s, chain, self.quotes, broker)
        threading.Thread(target=self._loop, daemon=True, name="monitor").start()

    def _loop(self) -> None:
        last_sub = 0.0
        while True:
            try:
                self.engine.monitor()
                if self.feed is not None and isinstance(self.feed, KiteFeed) and time.time() - last_sub > 5:
                    spot = self.engine.spot()
                    if spot:
                        self.feed.resubscribe(self.engine.chain.near_tokens(self.engine.expiry(), spot))
                    last_sub = time.time()
            except Exception:  # keep monitoring no matter what
                log.exception("monitor loop error")
            time.sleep(0.5)


def create_app(settings: Settings, sim: bool = False) -> FastAPI:
    st = AppState(settings, sim)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.st = st

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        host = (request.headers.get("host") or "").split(":")[0]
        client = request.client.host if request.client else ""
        if host not in ALLOWED_HOSTS or client not in ("127.0.0.1", "::1", "testclient"):
            return JSONResponse({"error": "local only"}, status_code=403)
        return await call_next(request)

    def check_token(request: Request):
        if not secrets.compare_digest(request.headers.get("x-autotrade-token", ""), st.token):
            raise HTTPException(403, "bad token")

    if sim:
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

    @app.post("/api/kill")
    def kill(request: Request):
        check_token(request)
        if st.engine is None:
            raise HTTPException(409, "Log in first")
        return st.engine.kill_switch()

    from . import chain_view
    chain_view.register(app, st, check_token)
    return app


def main() -> None:
    ap = argparse.ArgumentParser(description="One-tap Nifty options (practice mode by default)")
    ap.add_argument("--config", default=None, help="path to config.toml")
    ap.add_argument("--sim", action="store_true", help="practise with made-up prices, no Kite login")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    s = load_settings(args.config)
    if not s.dry_run:
        raise SystemExit("Live mode is not available in this build. Set dry_run = true.")
    import uvicorn
    print(f"\n  Practice mode. Open http://127.0.0.1:{s.port}\n")
    uvicorn.run(create_app(s, sim=args.sim), host=s.host, port=s.port, log_level="warning")


if __name__ == "__main__":
    main()
