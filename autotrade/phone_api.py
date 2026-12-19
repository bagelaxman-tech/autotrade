"""JSON API for the Android app.

The phone never talks to Kite. It talks to this server, which runs on a
Mumbai VPS whose static IP is registered with Zerodha. The server still
listens on 127.0.0.1 only; a reverse proxy on the same machine (Tailscale
Serve or Caddy) terminates HTTPS and forwards the phone's requests here.

Off unless AUTOTRADE_PHONE_TOKEN is set (in .env on the server). Every
/api/v1 call must carry it as "Authorization: Bearer <token>". Requests that
arrive under one of the `phone_hosts` names may reach only /api/v1, the
one-time Kite login link and Kite's callback; never the desktop page.
"""
from __future__ import annotations

import os
import secrets
import time

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse

API_PREFIX = "/api/v1/"
LOGIN_LINK_SECONDS = 120
MIN_TOKEN_LEN = 24

DONE_PAGE = """<!DOCTYPE html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Kite login</title></head>
<body style="font:18px system-ui;text-align:center;padding:60px 16px">
<p><b>Kite login finished.</b></p><p>Go back to the One-tap Nifty app.</p></body></html>"""


def phone_token() -> str | None:
    """The phone's bearer token, read from the environment (.env is loaded first)."""
    tok = (os.environ.get("AUTOTRADE_PHONE_TOKEN") or "").strip()
    if not tok:
        return None
    if len(tok) < MIN_TOKEN_LEN:
        raise SystemExit(f"AUTOTRADE_PHONE_TOKEN must be at least {MIN_TOKEN_LEN} characters")
    return tok


def phone_path_allowed(path: str) -> bool:
    """Paths a request under a phone host name may reach."""
    return path.startswith(API_PREFIX) or path in ("/", "/login", "/kite/callback")


class LoginLinks:
    """Single-use, short-lived codes so a phone browser can start the Kite login."""

    def __init__(self) -> None:
        self._codes: dict[str, float] = {}

    def new(self) -> str:
        now = time.monotonic()
        self._codes = {c: t for c, t in self._codes.items() if t > now}
        code = secrets.token_urlsafe(16)
        self._codes[code] = now + LOGIN_LINK_SECONDS
        return code

    def use(self, code: str | None) -> bool:
        if not code:
            return False
        exp = self._codes.pop(code, None)
        return exp is not None and exp > time.monotonic()


def register(app: FastAPI, st, token: str | None) -> None:
    """Add the /api/v1 routes. Without a token they all answer 404."""
    links = LoginLinks()
    app.state.phone_links = links

    def auth(request: Request) -> None:
        if token is None:
            raise HTTPException(404, "Phone API is off. Set AUTOTRADE_PHONE_TOKEN on the server.")
        got = request.headers.get("authorization", "")
        if not got.startswith("Bearer ") or not secrets.compare_digest(got[7:].strip(), token):
            raise HTTPException(401, "bad phone token")

    def engine():
        if st.engine is None:
            raise HTTPException(409, "Log in to Kite first")
        return st.engine

    @app.get(API_PREFIX + "ping")
    def ping(request: Request):
        auth(request)
        return {"ok": True, "app": "autotrade", "api": 1}

    @app.get(API_PREFIX + "state")
    def state(request: Request):
        auth(request)
        if st.engine is None:
            return {"logged_in": False, "mode": "PRACTICE" if st.s.dry_run else "LIVE"}
        return {"logged_in": True, "user": st.user, "sim": st.sim, **st.engine.state()}

    @app.post(API_PREFIX + "tap/{action}/{opt}")
    def tap(action: str, opt: str, request: Request):
        auth(request)
        action, opt = action.upper(), opt.upper()
        if action not in ("BUY", "SELL") or opt not in ("CE", "PE"):
            raise HTTPException(400, "action must be buy/sell and option ce/pe")
        res = engine().tap(action, opt)
        res.pop("order", None)
        return res

    @app.post(API_PREFIX + "kill")
    def kill(request: Request):
        auth(request)
        return engine().kill_switch()

    @app.post(API_PREFIX + "login-link")
    def login_link(request: Request):
        auth(request)
        if st.sim:
            raise HTTPException(409, "Simulated prices: no Kite login needed")
        return {"path": f"/login?once={links.new()}", "expires_in": LOGIN_LINK_SECONDS}


def done_page() -> HTMLResponse:
    return HTMLResponse(DONE_PAGE)
