import random
from datetime import datetime

from autotrade.candles import Candles, sim_backfill
from autotrade.market_calendar import IST

from tests.test_chain import client


def ts(h, m, s=0):
    return datetime(2026, 12, 21, h, m, s, tzinfo=IST).timestamp()


def test_ticks_make_minute_bars_and_merge():
    c = Candles()
    for t, p in [(ts(9, 15, 1), 100), (ts(9, 15, 20), 104), (ts(9, 15, 50), 99), (ts(9, 15, 59), 101),
                 (ts(9, 16, 5), 102), (ts(9, 17, 5), 98)]:
        c.add(t, p)
    b = c.bars(1)
    assert [(x["o"], x["h"], x["l"], x["c"]) for x in b] == [(100, 104, 99, 101), (102, 102, 102, 102), (98, 98, 98, 98)]
    three = c.bars(3)
    assert len(three) == 1 and (three[0]["o"], three[0]["h"], three[0]["l"], three[0]["c"]) == (100, 104, 98, 98)


def test_backfill_never_overwrites_live_bars_and_new_day_resets():
    c = Candles()
    c.add(ts(9, 20, 3), 200)
    c.backfill([(ts(9, 19), 190, 195, 189, 194), (ts(9, 20), 1, 1, 1, 1)])
    b = c.bars(1)
    assert [x["c"] for x in b] == [194, 200]
    c.add(datetime(2026, 12, 22, 9, 15, tzinfo=IST).timestamp(), 300)
    assert [x["c"] for x in c.bars(1)] == [300]


def test_sim_backfill_ends_at_spot():
    now = datetime(2026, 12, 21, 11, 0, tzinfo=IST)
    bars = sim_backfill(now, 24050.0, 23900.0, minutes=100, rng=random.Random(3))
    assert len(bars) == 100 and abs(bars[-1][4] - 24050.0) < 1e-6
    assert all(h >= max(o, cl) and l <= min(o, cl) for _, o, h, l, cl in bars)
    assert bars[-1][0] < now.timestamp()


def test_nifty_api_in_practice_mode(tmp_path):
    app, c = client(tmp_path)
    d = c.get("/api/nifty?interval=5").json()
    assert d["sim"] and d["spot"] and d["prev_close"] and len(d["bars"]) >= 25
    ch = c.get("/api/chain").json()
    assert ch["support"] and ch["resistance"]


def test_pivots_and_expected_ranges():
    from autotrade.candles import expected_ranges, pivots
    assert pivots(24100, 23900, 24000) == {"P": 24000.0, "R1": 24100.0, "S1": 23900.0, "R2": 24200.0, "S2": 23800.0}
    r = expected_ranges(24000, 0.13)
    assert 190 < r["day_move"] < 200 and r["open_low"] < 24000 < r["open_high"]
    assert abs((r["open_high"] - r["open_low"]) - r["day_move"]) < 0.2   # gap zone is half the day move each side


def test_nifty_api_levels(tmp_path):
    app, c = client(tmp_path)
    d = c.get("/api/nifty").json()
    assert d["interval"] == 15 and d["pivots"]["S1"] < d["pivots"]["P"] < d["pivots"]["R1"]
    assert d["prev_day"]["l"] <= d["prev_day"]["c"] <= d["prev_day"]["h"]
    assert abs(d["prev_day"]["c"] - d["prev_close"]) < 0.01
    assert 5 < d["atm_iv"] < 40 and d["ranges"]["day_low"] < d["spot"] < d["ranges"]["day_high"]
