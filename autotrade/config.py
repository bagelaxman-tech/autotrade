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
    product: str = "MIS"                 # intraday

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
    max_lots_per_order: int = 1
    max_open_positions: int | None = None   # None: no limit on open positions
    max_orders_per_second: int = 2
    double_tap_ms: int = 700
    entry_order_timeout_s: float = 5.0   # cancel a buy that hasn't filled after this long

    # --- Exits (None means "not set", no automatic exit) --------------------
    # Option premium points: stop_loss_points = 15 sells if the premium falls
    # 15 points below your entry. Use either points or percent, not both.
    stop_loss_points: float | None = 15.0   # ₹975 per lot
    target_points: float | None = 30.0      # ₹1,950 per lot (2 : 1)
    stop_loss_pct: float | None = None
    target_pct: float | None = None

    # --- Calendar -----------------------------------------------------------
    market_open: time = time(9, 15)
    market_close: time = time(15, 30)
    expiry_day_cutoff: time = time(15, 0)  # no new entries after this on expiry day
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

    def lot_qty(self, lot_size: int) -> int:
        return self.lots_per_tap * lot_size


def _coerce(name: str, value, default):
    if name in ("market_open", "market_close", "expiry_day_cutoff") and isinstance(value, str):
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
    if s.profit_lock_mode not in ("day", "trade"):
        raise ValueError('profit_lock_mode must be "day" or "trade"')
    if s.stop_loss_points is not None and s.stop_loss_pct is not None:
        raise ValueError("Set stop_loss_points or stop_loss_pct, not both")
    if s.target_points is not None and s.target_pct is not None:
        raise ValueError("Set target_points or target_pct, not both")
    if s.host not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("The app only listens on this computer (host must be 127.0.0.1)")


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
