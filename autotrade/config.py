"""Settings for the one-tap Nifty options tool.

Every number here is a setting. Values come from config.toml (if present),
falling back to the defaults below. Kite credentials are never stored here:
they come from environment variables (or a local .env file), see README.
"""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, fields
from datetime import date, time
from pathlib import Path


@dataclass
class Settings:
    # --- Mode -------------------------------------------------------------
    # Practice (dry-run) mode is ON by default. Orders are logged, never sent.
    # Going live needs dry_run = false in config.toml AND a typed confirmation
    # in the app every time it starts.
    dry_run: bool = True

    # --- Instrument -------------------------------------------------------
    underlying: str = "NIFTY"            # Kite instrument "name" for Nifty 50 options
    index_token: int = 256265            # NSE:NIFTY 50 index instrument token
    strike_step: int = 50                # Nifty strikes are 50 points apart
    expected_lot_size: int = 65          # cross-checked against Kite's instrument list
    lots_per_tap: int = 1
    product: str = "NRML"                # normal / carry-forward (MIS = intraday)

    # --- Pricing ----------------------------------------------------------
    tick_size: float = 0.05
    limit_offset_ticks: int = 1          # buy at offer + 1 tick, sell at bid - 1 tick
    price_band_pct: float = 3.0          # refuse a limit > 3% away from last price
    price_band_min_ticks: int = 3        # ...but always allow 3 ticks (₹0.15), for cheap options
    stale_price_seconds: float = 2.0     # refuse taps on prices older than this

    # --- Capital and loss limits (rupees) -----------------------------------
    capital: float = 400_000
    daily_loss_limit: float = 10_000     # 2.5% of capital
    daily_loss_action: str = "kill"      # "kill": exit everything + stop for the day; "block": only stop new entries
    warn_levels: list[float] = field(default_factory=lambda: [5_000, 7_500])
    auto_squareoff_loss: float = 320_000  # last-resort backstop (80% of capital)
    # Profit lock: once reached and positions are closed, no new entries today.
    profit_lock: float | None = 20_000
    profit_lock_mode: str = "day"        # "day": today's booked profit; "trade": one closed trade's profit

    # --- Per-order guards ---------------------------------------------------
    max_lots_per_order: int = 10          # biggest lots choice on the screen (NSE freeze is far above)
    max_open_positions: int | None = None   # None: no limit on open positions
    max_orders_per_second: int = 2
    double_tap_ms: int = 700
    entry_order_timeout_s: float = 5.0   # cancel a buy that hasn't filled after this long

    # --- Rules that limit losses (see autotrade/rules.py). They only refuse new buys, never a sell. ---
    # 0 turns a rule off.
    max_loss_per_trade: float = 2_000    # rupees lost if the stop-loss is hit (Laxman's choice)
    max_trades_per_day: int = 8          # positions opened in a day
    loss_break_min: float = 15           # minutes without new buys after a losing trade
    max_losses_in_row: int = 3           # this many losing trades in a row ends the day
    sideways_rule: str = "block"         # Nifty going back and forth: "block" new buys, "warn", or "off"
    sideways_window_min: int = 60        # judged over this many minutes
    sideways_threshold: float = 0.2      # net move / distance travelled; lower = stricter about what is sideways
    # Range rule (PRACTICE only, started on the chain page): buy near one price, sell at another, repeat.
    # These only pre-fill its form. See autotrade/range_rule.py.
    range_strike: int = 25300
    range_type: str = "CE"
    range_buy: float = 88.0
    range_sell: float = 95.0
    range_qty: int = 4615
    range_zone: float = 1.0              # buys when the offer is within this many points under range_buy
    # Auto breakout (PRACTICE only, turned on from the chain page). See autotrade/auto_breakout.py.
    auto_lots: int = 1
    auto_stop_points: float = 28.0       # ₹1,820 a lot; about ₹1,920 with charges
    # LIVE: keep reading your Kite positions, so trades made directly in Kite count towards the
    # loss limit and get the app's exits.
    watch_kite: bool = True

    # --- Exits (None means "not set", no automatic exit) --------------------
    # Percent of your entry price: stop_loss_pct = 10 sells if the premium falls 10% below
    # what you paid. Points (stop_loss_points / target_points) win if you set them.
    stop_loss_points: float | None = None
    target_points: float | None = None
    stop_loss_pct: float | None = 10.0      # sell at a 10% loss
    target_pct: float | None = 20.0         # sell at a 20% gain
    # Trailing stop-loss: once a position is up trail_start_pct, the stop follows the
    # best price seen, trail_pct below it, and never moves down. None turns it off.
    trail_start_pct: float = 10.0
    trail_pct: float | None = 10.0

    # --- Charges (Zerodha, NSE index options), used for the estimate on screen ----
    brokerage_per_order: float = 20.0      # flat per executed order
    stt_sell_pct: float = 0.15             # on the sell-side premium
    exchange_txn_pct: float = 0.03553      # NSE, on premium
    sebi_per_crore: float = 10.0
    stamp_buy_pct: float = 0.003           # on the buy-side premium
    gst_pct: float = 18.0                  # on brokerage + exchange + SEBI

    # --- Calendar -----------------------------------------------------------
    market_open: time = time(9, 15)
    market_close: time = time(15, 30)
    expiry_day_cutoff: time = time(15, 0)  # no new entries after this on expiry day
    # NRML positions can be held overnight. On expiry day, sell anything expiring today at
    # this time, so nothing is left to exercise (STT on intrinsic value) or expire worthless.
    expiry_exit_time: time | None = time(15, 15)
    holidays: list[date] = field(default_factory=list)
    special_sessions: dict[str, list[str]] = field(default_factory=dict)  # "2026-11-08" -> ["18:00","19:00"]

    # --- Server -------------------------------------------------------------
    host: str = "127.0.0.1"
    port: int = 8765
    log_dir: str = "logs"
    # Host names the Android app uses to reach this server through a reverse
    # proxy on the same machine, e.g. ["autotrade.tail1234.ts.net"]. The phone
    # API also needs AUTOTRADE_PHONE_TOKEN in .env. See docs/ANDROID.md.
    phone_hosts: list[str] = field(default_factory=list)
    # Tailscale logins (e-mail) that may open the full screens from the phone through
    # Tailscale Serve. Empty = the phone gets only the Android app's API.
    phone_ui_users: list[str] = field(default_factory=list)
    # Open the screens from other devices directly (no Tailscale Serve): "off", "tailscale"
    # (your tailnet only) or "lan" (also your home Wi-Fi). Needs AUTOTRADE_PIN in .env and
    # host = "0.0.0.0" or the laptop's Tailscale IP. See autotrade/remote.py.
    remote_access: str = "off"

    def lot_qty(self, lot_size: int) -> int:
        return self.lots_per_tap * lot_size


def _coerce(name: str, value, default):
    if name in ("market_open", "market_close", "expiry_day_cutoff", "expiry_exit_time") and isinstance(value, str):
        h, m = value.split(":")
        return time(int(h), int(m))
    if name == "holidays":
        return [v if isinstance(v, date) else date.fromisoformat(str(v)) for v in value]
    return value


def load_settings(path: str | os.PathLike | None = None) -> Settings:
    s = Settings()
    p = Path(path or os.environ.get("AUTOTRADE_CONFIG", "config.toml"))
    if p.exists():
        data = tomllib.loads(p.read_text(encoding="utf-8"))
        known = {f.name for f in fields(Settings)}
        unknown = set(data) - known
        if unknown:
            raise ValueError(f"Unknown settings in {p}: {', '.join(sorted(unknown))}")
        for k, v in data.items():
            setattr(s, k, _coerce(k, v, getattr(s, k)))
    validate(s)
    return s


def validate(s: Settings) -> None:
    if s.lots_per_tap < 1:
        raise ValueError("lots_per_tap must be at least 1")
    if s.lots_per_tap > s.max_lots_per_order:
        raise ValueError(
            f"lots_per_tap ({s.lots_per_tap}) is above max_lots_per_order ({s.max_lots_per_order})")
    if not (0 < s.daily_loss_limit <= s.auto_squareoff_loss <= s.capital):
        raise ValueError("Need 0 < daily_loss_limit <= auto_squareoff_loss <= capital")
    if s.daily_loss_action not in ("kill", "block"):
        raise ValueError('daily_loss_action must be "kill" or "block"')
    if s.sideways_rule not in ("block", "warn", "off"):
        raise ValueError('sideways_rule must be "block", "warn" or "off"')
    for name in ("max_loss_per_trade", "max_trades_per_day", "loss_break_min", "max_losses_in_row"):
        if getattr(s, name) < 0:
            raise ValueError(f"{name} can't be negative (0 turns it off)")
    if s.auto_lots < 1 or s.auto_stop_points <= 0:
        raise ValueError("auto_lots must be at least 1 and auto_stop_points above 0")
    if s.sideways_window_min < 20:
        raise ValueError("sideways_window_min must be at least 20")
    if s.profit_lock_mode not in ("day", "trade"):
        raise ValueError('profit_lock_mode must be "day" or "trade"')
    for name in ("stop_loss_pct", "target_pct", "trail_pct"):
        v = getattr(s, name)
        if v is not None and not (0 < v < 100):
            raise ValueError(f"{name} must be between 0 and 100 (or left out)")
    if s.remote_access not in ("off", "tailscale", "lan"):
        raise ValueError('remote_access must be "off", "tailscale" or "lan"')
    if s.host not in ("127.0.0.1", "localhost", "::1") and s.remote_access == "off":
        raise ValueError('host is not 127.0.0.1, so other devices could reach the app. Set remote_access = '
                         '"tailscale" (or "lan") and AUTOTRADE_PIN in .env, or keep host = "127.0.0.1".')


def load_credentials() -> dict[str, str | None]:
    """Read Kite API key and secret from the environment or a local .env file.

    Never paste these into chat or commit them to git.
    """
    env_file = Path(".env")
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    return {
        "api_key": os.environ.get("KITE_API_KEY"),
        "api_secret": os.environ.get("KITE_API_SECRET"),
    }
