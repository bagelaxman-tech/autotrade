import random
from datetime import date, datetime, time
from pathlib import Path

from autotrade.market_calendar import IST
from autotrade.scenarios import named_scenarios, run_day
from autotrade.sim import bs_price, trading_minutes_to_expiry


def test_black_scholes_put_call_parity_and_decay():
    s, k, t, iv = 24000, 24000, 2 / 252, 0.13
    ce, pe = bs_price(s, k, t, iv, "CE"), bs_price(s, k, t, iv, "PE")
    assert 80 < ce < 140 and abs((ce - pe) - (s - k * 2.718281828 ** (-0.065 * t))) < 0.5
    assert bs_price(s, k, t / 10, iv, "CE") < ce / 2   # time decay


def test_minutes_to_expiry():
    tue = date(2026, 12, 22)
    m = trading_minutes_to_expiry(datetime(2026, 12, 22, 15, 0, tzinfo=IST), tue, lambda d: d.weekday() < 5)
    assert m == 30


def test_kill_switch_and_profit_lock_scenarios(tmp_path):
    by = {sc.name: sc for sc in named_scenarios()}
    kill = run_day(by["Falling market, ₹10k kill switch"], tmp_path)
    assert kill["kill_switch"] and -10_500 < kill["net"] <= -10_000   # the limit counts charges too
    lock = run_day(by["Big trend day, ₹20k profit lock"], tmp_path)
    assert lock["profit_locked"] and lock["net"] >= 20_000
    exp = run_day(by["Expiry day, decay and 3 PM cut-off"], tmp_path)
    assert any("Expiry day" in k for k in exp["refusals"])
