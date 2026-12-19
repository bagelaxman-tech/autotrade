"""Market calendar: is NSE open now, and what is the next trading day."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from .config import Settings

IST = ZoneInfo("Asia/Kolkata")


def now_ist() -> datetime:
    return datetime.now(IST)


class MarketCalendar:
    def __init__(self, settings: Settings):
        self.s = settings
        self.holidays = set(settings.holidays)

    def is_trading_day(self, d: date) -> bool:
        if d.isoformat() in self.s.special_sessions:
            return True
        return d.weekday() < 5 and d not in self.holidays

    def session(self, d: date) -> tuple[time, time] | None:
        special = self.s.special_sessions.get(d.isoformat())
        if special:
            a, b = (time.fromisoformat(x) for x in special)
            return a, b
        if self.is_trading_day(d):
            return self.s.market_open, self.s.market_close
        return None

    def is_open(self, at: datetime) -> bool:
        sess = self.session(at.date())
        return bool(sess) and sess[0] <= at.time() < sess[1]

    def next_trading_day(self, after: date) -> date:
        d = after + timedelta(days=1)
        while not (d.weekday() < 5 and d not in self.holidays):
            d += timedelta(days=1)
        return d

    def holiday_list_warning(self, today: date) -> str | None:
        """In December, warn if next year's NSE holiday list hasn't been added."""
        if today.month == 12 and not any(h.year == today.year + 1 for h in self.holidays):
            return (f"Add NSE's {today.year + 1} trading holidays to config.toml "
                    "(holidays = [...]) before January.")
        if not any(h.year == today.year for h in self.holidays):
            return f"No {today.year} NSE holidays in config.toml. Holidays will look like trading days."
        return None

    def trading_days_left(self, today: date, expiry: date) -> int:
        """Trading days after today up to and including expiry."""
        n, d = 0, today
        while d < expiry:
            d += timedelta(days=1)
            if self.is_trading_day(d):
                n += 1
        return n
