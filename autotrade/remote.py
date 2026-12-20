"""Opening the app from your phone or another computer without Tailscale Serve.

Off by default. In config.toml:

  host = "0.0.0.0"              # or the laptop's Tailscale IP, e.g. "100.101.102.103"
  remote_access = "tailscale"   # only devices on your tailnet (100.64.0.0/10)
  # remote_access = "lan"       # also devices on your home Wi-Fi (192.168.x.x etc.)

and a PIN in .env (never in config.toml or chat):

  AUTOTRADE_PIN=482913

Every device other than the laptop itself must enter the PIN first. Public internet
addresses are always refused, whatever the setting.
"""
from __future__ import annotations

import html
import ipaddress
import os
import secrets
import time

MODES = ("off", "tailscale", "lan")
TAILNET = [ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48")]
PRIVATE = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fe80::/10",
                                              "fc00::/7")]
COOKIE = "autotrade_pin"
SESSION_S = 12 * 3600
MAX_TRIES, LOCK_S = 5, 300


def client_allowed(ip: str, mode: str) -> bool:
    if mode == "off":
        return False
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if getattr(a, "ipv4_mapped", None):
        a = a.ipv4_mapped
    nets = TAILNET + (PRIVATE if mode == "lan" else [])
    return any(a in n for n in nets)


def pin_from_env() -> str | None:
    pin = (os.environ.get("AUTOTRADE_PIN") or "").strip()
    return pin if len(pin) >= 6 else None


class PinGate:
    def __init__(self, pin: str | None, clock=time.time):
        self.pin, self.clock = pin, clock
        self.sessions: dict[str, float] = {}
        self.fails: dict[str, list[float]] = {}

    def ok(self, cookie: str | None) -> bool:
        exp = self.sessions.get(cookie or "")
        return exp is not None and exp > self.clock()

    def locked(self, ip: str) -> bool:
        recent = [t for t in self.fails.get(ip, []) if self.clock() - t < LOCK_S]
        self.fails[ip] = recent
        return len(recent) >= MAX_TRIES

    def try_pin(self, ip: str, pin: str) -> str | None:
        """Returns a session cookie value if the PIN is right."""
        if self.pin is None or self.locked(ip):
            return None
        if secrets.compare_digest(pin.strip().encode(), self.pin.encode()):
            self.fails.pop(ip, None)
            tok = secrets.token_urlsafe(32)
            self.sessions[tok] = self.clock() + SESSION_S
            return tok
        self.fails.setdefault(ip, []).append(self.clock())
        return None


def pin_page(msg: str = "", nxt: str = "/chain") -> str:
    nxt = nxt if nxt.startswith("/") and not nxt.startswith("//") else "/chain"
    return f"""<!DOCTYPE html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Enter PIN</title>
<style>body{{font-family:system-ui,sans-serif;display:flex;justify-content:center;padding-top:15vh;background:#f6f7f9}}
form{{background:#fff;padding:24px 28px;border-radius:8px;box-shadow:0 1px 4px #0002;width:280px}}
input{{font-size:22px;width:100%;box-sizing:border-box;padding:8px;letter-spacing:4px;margin:12px 0}}
button{{font-size:18px;width:100%;padding:10px;background:#387ed1;color:#fff;border:0;border-radius:4px}}
.err{{color:#c0392b;font-size:14px}}</style></head><body>
<form method="post" action="/pin"><b>Nifty options · enter PIN</b>
<input name="pin" type="password" inputmode="numeric" autocomplete="current-password" autofocus required>
<input type="hidden" name="next" value="{html.escape(nxt)}">
<button>Open</button><div class="err">{html.escape(msg)}</div></form></body></html>"""
