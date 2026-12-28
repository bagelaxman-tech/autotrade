import json
import time
from datetime import date, datetime

from fastapi.testclient import TestClient

from autotrade.app import create_app
from autotrade.config import Settings
from autotrade.market_calendar import IST
from autotrade.replay import (ReplayClock, _clean_bars, fetch_kite, fetch_yahoo, load_day, partial_bar,
                              price_at, replay_path, save_day)

DAY = date(2026, 12, 18)


def ts(h, m):
    return datetime(2026, 12, 18, h, m, tzinfo=IST).timestamp()


def fake_day(n=375, start=25700.0):
    """A day that climbs 1 point a minute with 4-point ranges."""
    bars, p = [], start
    for i in range(n):
        t = ts(9, 15) + 60 * i
        bars.append((t, p, p + 3, p - 1, p + 1))
        p += 1
    return bars


def test_clean_bars_fills_gaps_and_drops_other_times():
    rows = [(ts(9, 15), 1, 2, 0.5, 1.5), (ts(9, 18), 2, 3, 1.5, 2.5), (ts(9, 10), 9, 9, 9, 9),
            (ts(9, 16), None, None, None, None), (ts(15, 30), 7, 7, 7, 7)]
    b = _clean_bars(rows, DAY)
    assert [x[0] for x in b] == [ts(9, 15) + 60 * i for i in range(4)]
    assert b[1][1:] == [1.5, 1.5, 1.5, 1.5] and b[3][4] == 2.5


def test_path_inside_a_minute():
    up = [0, 100, 110, 95, 105]           # up bar: open, low, high, close
    assert price_at(up, 0) == 100 and price_at(up, 0.3) == 95 and price_at(up, 0.7) == 110
    assert price_at(up, 1.0) == 105
    half = partial_bar(up, 0.5)
    assert half[1] == 100 and half[3] == 95 and half[2] == price_at(up, 0.5) and half[4] == price_at(up, 0.5)
    down = [0, 100, 110, 95, 98]
    assert price_at(down, 0.3) == 110 and price_at(down, 0.7) == 95


def test_replay_clock_runs_from_start_at_speed():
    wall = [1000.0]
    c = ReplayClock(datetime(2026, 12, 18, 9, 15, tzinfo=IST), speed=5, wall=lambda: wall[0])
    wall[0] += 60
    assert c() == datetime(2026, 12, 18, 9, 20, tzinfo=IST)


def test_fetch_yahoo_parses_chart_json():
    def chart(rows):
        return {"chart": {"result": [{"timestamp": [r[0] for r in rows], "indicators": {"quote": [{
            "open": [r[1] for r in rows], "high": [r[2] for r in rows],
            "low": [r[3] for r in rows], "close": [r[4] for r in rows]}]}}]}}

    def get(url, params):
        if "INDIAVIX" in url:
            return chart([(ts(9, 15), 11.5, 12, 11, 11.8)])
        if params["interval"] == "1d":
            return chart([(ts(9, 15) - 86400, 25600, 25750, 25550, 25690)])
        return chart(fake_day(10))
    got = fetch_yahoo(DAY, get=get)
    assert len(got["bars"]) == 10 and got["prev_day"] == {"h": 25750, "l": 25550, "c": 25690}
    assert got["vix"] == 11.5


class FakeKite:
    def __init__(self):
        self.calls = []

    def historical_data(self, token, start, end, interval, oi=False):
        self.calls.append(token)
        if interval == "day":
            if token == 264969:
                return [{"date": datetime(2026, 12, 18, tzinfo=IST), "open": 12.0}]
            return [{"date": datetime(2026, 12, 17, tzinfo=IST), "high": 25800, "low": 25600, "close": 25700},
                    {"date": datetime(2026, 12, 18, tzinfo=IST), "high": 1, "low": 1, "close": 1}]
        if token == 256265:
            return [{"date": datetime.fromtimestamp(t, IST), "open": o, "high": h, "low": l, "close": c}
                    for t, o, h, l, c in fake_day(30)]
        return [{"date": datetime.fromtimestamp(ts(9, 15), IST), "open": 80, "high": 90, "low": 75, "close": 85,
                 "oi": 650, "volume": 130}]


def test_fetch_kite_gets_real_option_minutes_near_the_day_range():
    nfo = [{"name": "NIFTY", "segment": "NFO-OPT", "expiry": date(2026, 12, 22), "strike": float(k),
            "instrument_type": t, "instrument_token": k * 10 + (t == "PE")}
           for k in range(25000, 26500, 50) for t in ("CE", "PE")]
    k = FakeKite()
    got = fetch_kite(k, DAY, nfo, strikes_each_side=2, sleep=lambda s: None)
    assert got["prev_day"] == {"h": 25800, "l": 25600, "c": 25700} and got["vix"] == 12.0
    strikes = sorted({int(key.split("|")[1]) for key in got["options"]})
    assert strikes[0] == 25600 and strikes[-1] == 25800         # day range 25699..25732, +-2 strikes
    assert got["options"]["2026-12-22|25700|CE"][0][4] == 85


def saved(tmp_path, options=None):
    s = Settings(sideways_rule="off", log_dir=str(tmp_path))
    p = replay_path(s.log_dir, DAY)
    save_day(p, DAY, fake_day(), {"h": 25750, "l": 25550, "c": 25690}, 11.5, "test", options)
    return s, load_day(p)


def test_replay_app_opens_at_start_time_with_real_bars(tmp_path):
    s, data = saved(tmp_path)
    app = create_app(s, replay=data, speed=1, start="10:00")
    time.sleep(1.2)
    c = TestClient(app, base_url="http://127.0.0.1")
    st = app.state.st
    assert st.engine.clock().date() == DAY and st.engine.clock().strftime("%H:%M") == "10:00"
    d = c.get("/api/nifty?interval=1").json()
    assert d["replay"]["date"] == "2026-12-18" and not d["replay"]["done"] and not d["replay"]["real_options"]
    assert len(d["bars"]) == 46 and d["bars"][0]["o"] == 25700.0      # 09:15 .. 10:00 (current minute partial)
    assert abs(d["spot"] - (25700 + 45)) < 4 and d["prev_close"] == 25690
    assert d["prev_day"]["c"] == 25690 and 9 < d["atm_iv"] < 15
    state = c.get("/api/state").json()
    assert state["mode"] == "PRACTICE" and "Replay" in state["user"]
    # strikes centre on the real Nifty, and a tap trades in practice
    ch = c.get("/api/chain?strikes=5").json()
    assert abs(ch["atm"] - 25750) <= 50
    tok = st.token
    r = c.post("/api/tap/buy/ce", headers={"x-autotrade-token": tok}).json()
    assert r.get("ok"), r
    assert c.post("/api/mode/live?confirm=LIVE", headers={"x-autotrade-token": tok}).json()["ok"] is False
    # practice files go to their own folder, not the real day's
    assert st.engine.day_path.parent == tmp_path / "replay" / "run"


def test_replay_uses_real_option_prices_when_saved(tmp_path):
    opt = {"2026-12-22|25750|CE": [[ts(9, 15) + 60 * i, 120, 121, 119, 120, 0, 0] for i in range(375)]}
    s, data = saved(tmp_path, opt)
    app = create_app(s, replay=data, speed=1, start="10:00")
    time.sleep(1.2)
    st = app.state.st
    c = next(x for x in st.engine.chain.contracts
             if x.strike == 25750 and x.option_type == "CE" and x.expiry == date(2026, 12, 22))
    q = st.quotes.get(c.token)
    assert 119 <= q.ltp <= 121 and q.bid <= q.ltp <= q.ask


def test_replay_file_round_trip(tmp_path):
    s, data = saved(tmp_path)
    raw = json.loads(replay_path(s.log_dir, DAY).read_text())
    assert raw["source"] == "test" and len(raw["bars"]) == 375 and data["date"] == DAY


def test_quiet_market_after_a_wild_first_minute_does_not_crush_option_prices():
    """Laxman's Friday replay: a 110-point first minute, then flat. Premiums must not slide on their own."""
    import random as _r
    from autotrade.config import Settings as _S
    from autotrade.instruments import OptionChain
    from autotrade.market import QuoteStore, make_sim_chain
    from autotrade.market_calendar import MarketCalendar
    from autotrade.replay import ReplayMarket
    rows = [(ts(9, 15), 25700, 25712, 25590, 25600)]
    rows += [(ts(9, 15) + 60 * i, 25600, 25603, 25597, 25600) for i in range(1, 60)]
    data = {"bars": _clean_bars(rows, DAY), "prev_day": {"h": 25750, "l": 25600, "c": 25660}, "vix": 11.0,
            "options": {}}
    s = _S()
    s.special_sessions[DAY.isoformat()] = ["09:15", "15:30"]
    chain_rows = make_sim_chain(DAY, spot=25700)
    ch, q = OptionChain(chain_rows, "NIFTY"), QuoteStore()
    m = ReplayMarket(ch, ch.current_expiry(DAY), q, 256265, data, _r.Random(1), MarketCalendar(s).is_trading_day)
    ce = next(c for c in ch.contracts if c.strike == 25600 and c.option_type == "CE" and c.expiry == m.expiry)
    m.step(datetime.fromtimestamp(ts(9, 15), IST), 0, 0)
    assert m.vol_mult == 1.0                       # no peeking at the first minute's range
    seen = []
    for sec in range(60, 45 * 60, 5):              # replay ticks every 5 s of market time
        m.step(datetime.fromtimestamp(ts(9, 15) + sec, IST), 0.5, 0)
        seen.append(q.get(ce.token).bid)
    assert max(seen) / min(seen) < 1.12            # only time decay and a mild IV lift, no 15% slide
    jumps = [abs(b / a - 1) for a, b in zip(seen, seen[1:])]
    assert max(jumps) < 0.01                       # never a gap that jumps over a stop
