"""Option chain screen: calls on the left, strikes in the middle, puts on the right."""
from __future__ import annotations

from datetime import date
from pathlib import Path

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse

from .candles import expected_ranges, pivots
from .greeks import greeks, implied_vol, years_to_expiry

PAGE = (Path(__file__).parent / "chain.html").read_text(encoding="utf-8")


def _side(engine, c, spot: float, t: float) -> dict:
    q = engine.quotes.get(c.token)
    pos = engine.positions.get(c.token)
    out = {"token": c.token, "symbol": c.tradingsymbol, "held_lots": pos.qty // c.lot_size if pos else 0}
    if not q:
        return out
    mid = (q.bid + q.ask) / 2 if q.bid and q.ask else q.ltp
    iv = implied_vol(mid, spot, c.strike, t, c.option_type)
    g = greeks(spot, c.strike, t, iv, c.option_type) if iv else {}
    chg = q.ltp - q.close if q.close else None
    oi_chg = q.oi - q.oi_open if q.oi is not None and q.oi_open is not None else None
    out.update({
        "ltp": q.ltp, "bid": q.bid, "ask": q.ask,
        "chg": round(chg, 2) if chg is not None else None,
        "chg_pct": round(chg / q.close * 100, 2) if chg is not None and q.close else None,
        "oi": q.oi, "oi_chg": oi_chg,
        "oi_chg_pct": round(oi_chg / q.oi_open * 100, 2) if oi_chg is not None and q.oi_open else None,
        "volume": q.volume,
        "iv": round(iv * 100, 2) if iv else None,
        **{k: (round(v, 4) if v is not None else None) for k, v in g.items()},
    })
    return out


def atm_iv(engine) -> float | None:
    """Average implied volatility of the at-the-money call and put of the nearest expiry."""
    spot = engine.spot()
    if spot is None:
        return None
    exp = engine.expiry()
    t = years_to_expiry(engine.clock(), exp, engine.cal.is_trading_day)
    ivs = []
    for opt in ("CE", "PE"):
        try:
            c = engine.chain.atm(exp, spot, opt)
        except ValueError:
            continue
        q = engine.quotes.get(c.token)
        if q:
            mid = (q.bid + q.ask) / 2 if q.bid and q.ask else q.ltp
            v = implied_vol(mid, spot, c.strike, t, opt)
            if v:
                ivs.append(v)
    return sum(ivs) / len(ivs) if ivs else None


def build_chain(engine, expiry: date | None = None, strikes_each_side: int = 15) -> dict:
    spot = engine.spot()
    expiries = [e for e in engine.chain.expiries() if e >= engine.clock().date()]
    if expiry is None or expiry not in expiries:
        expiry = engine.expiry()
    base = {"expiries": [e.isoformat() for e in expiries], "expiry": expiry.isoformat(),
            "expiry_label": f"{expiry:%a %d %b}", "spot": spot,
            "lot_size": engine.chain.lot_size(expiry), "lots_per_tap": engine.s.lots_per_tap, "max_lots": engine.s.max_lots_per_order,
            "mode": "PRACTICE" if engine.s.dry_run else "LIVE", "rows": []}
    if spot is None:
        return base
    idx = engine.quotes.get(engine.s.index_token)
    if idx and idx.close:
        base["spot_chg"] = round(spot - idx.close, 2)
    t = years_to_expiry(engine.clock(), expiry, engine.cal.is_trading_day)
    strikes = engine.chain.strikes(expiry)
    atm = engine.chain.atm_strike(expiry, spot)
    i = strikes.index(atm)
    chosen = strikes[max(0, i - strikes_each_side): i + strikes_each_side + 1]
    rows, ce_oi, pe_oi, tokens = [], 0, 0, []
    for k in chosen:
        row = {"strike": k, "atm": k == atm}
        for opt in ("CE", "PE"):
            try:
                c = engine.chain._by_key[(expiry, k, opt)]
            except KeyError:
                row[opt] = None
                continue
            tokens.append(c.token)
            row[opt] = _side(engine, c, spot, t)
        ce_oi += (row["CE"] or {}).get("oi") or 0
        pe_oi += (row["PE"] or {}).get("oi") or 0
        rows.append(row)
    # Biggest call OI is where call writers expect a ceiling; biggest put OI where put writers expect a floor.
    def top(opt):
        best = max(rows, key=lambda r: ((r[opt] or {}).get("oi") or 0), default=None)
        return best["strike"] if best and (best[opt] or {}).get("oi") else None
    base.update({"resistance": top("CE"), "support": top("PE"),"rows": rows, "atm": atm, "days_left": engine.cal.trading_days_left(engine.clock().date(), expiry),
                 "pcr": round(pe_oi / ce_oi, 2) if ce_oi else None, "tokens": tokens})
    return base


def register(app, st, check_token) -> None:
    @app.get("/chain", response_class=HTMLResponse)
    def chain_page():
        return PAGE.replace("__TOKEN__", st.token)

    @app.get("/api/chain")
    def chain(expiry: str | None = None, strikes: int = 15):
        if st.engine is None:
            return {"logged_in": False}
        exp = date.fromisoformat(expiry) if expiry else None
        data = build_chain(st.engine, exp, max(3, min(strikes, 40)))
        tokens = data.pop("tokens", [])
        feed = getattr(st, "feed", None)
        if tokens and hasattr(feed, "resubscribe"):
            feed.resubscribe(tokens)       # live Kite feed: stream the strikes on screen
        return {"logged_in": True, **data}

    @app.get("/api/nifty")
    def nifty(interval: int = 15):
        idx = st.quotes.get(st.s.index_token)
        m = max(1, min(interval, 15))
        out = {"interval": m, "bars": st.candles.bars(m),
               "spot": idx.ltp if idx else None, "prev_close": idx.close if idx else None,
               "sim": bool(getattr(st, "sim", False)), "prev_day": st.prev_day}
        ri = getattr(st, "replay_info", None)
        if ri:
            out["replay"] = {"date": ri["date"], "time": ri["clock"]().strftime("%H:%M:%S"),
                             "speed": ri["speed"], "real_options": ri["real_options"],
                             "done": st.replay.finished()}
        if st.prev_day:
            out["pivots"] = pivots(st.prev_day["h"], st.prev_day["l"], st.prev_day["c"])
        iv = atm_iv(st.engine) if st.engine is not None else None
        if iv and idx:
            out["atm_iv"] = round(iv * 100, 2)
            out["ranges"] = expected_ranges(idx.ltp, iv)
        return out

    @app.post("/api/close/{which}")
    def close_all(which: str, request: Request):
        check_token(request)
        if st.engine is None:
            raise HTTPException(409, "Log in first")
        opt = {"ce": "CE", "pe": "PE", "all": None}.get(which.lower(), "bad")
        if opt == "bad":
            raise HTTPException(404, "Use ce, pe or all")
        return st.engine.close_all(opt)

    @app.post("/api/exits/{token}")
    def set_exits(token: int, request: Request, stop: float | None = None, target: float | None = None,
                  trail: float | None = None):
        check_token(request)
        if st.engine is None:
            raise HTTPException(409, "Log in first")
        return st.engine.set_exits(token, stop, target, trail)

    @app.post("/api/cancel/{order_id}")
    def cancel(order_id: str, request: Request):
        check_token(request)
        if st.engine is None:
            raise HTTPException(409, "Log in first")
        return st.engine.cancel_order(order_id)

    @app.post("/api/chain/tap/{action}/{token}/{opt}")
    def chain_tap(action: str, token: int, opt: str, request: Request, offset: float | None = None,
                  lots: int | None = None):
        check_token(request)
        if st.engine is None:
            raise HTTPException(409, "Log in first")
        res = st.engine.tap_contract(action.upper(), token, opt.upper(), offset, lots)
        res.pop("order", None)
        return res
