"""Nifty option contracts from Kite's daily instrument list.

Expiries, strikes, lot size and the CE/PE type all come from Kite's list
(kite.instruments("NFO")), never hard-coded. When a holiday moves an expiry,
the list already carries the new date.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class Contract:
    token: int
    tradingsymbol: str
    expiry: date
    strike: float
    option_type: str  # "CE" or "PE"
    lot_size: int
    tick_size: float

    @property
    def label(self) -> str:
        kind = "CALL" if self.option_type == "CE" else "PUT"
        return f"NIFTY {self.strike:g} {kind}, expiry {self.expiry:%d %b}"


class ContractTypeMismatch(Exception):
    pass


class OptionChain:
    def __init__(self, rows: list[dict], underlying: str = "NIFTY"):
        self.contracts: list[Contract] = []
        for r in rows:
            if r.get("name") != underlying or r.get("segment") != "NFO-OPT":
                continue
            if r.get("instrument_type") not in ("CE", "PE"):
                continue
            exp = r["expiry"]
            if isinstance(exp, str):
                exp = date.fromisoformat(exp)
            self.contracts.append(Contract(
                token=int(r["instrument_token"]),
                tradingsymbol=r["tradingsymbol"],
                expiry=exp,
                strike=float(r["strike"]),
                option_type=r["instrument_type"],
                lot_size=int(r["lot_size"]),
                tick_size=float(r.get("tick_size") or 0.05),
            ))
        if not self.contracts:
            raise ValueError(f"No {underlying} options in the instrument list")
        self._by_key = {(c.expiry, c.strike, c.option_type): c for c in self.contracts}
        self._by_token = {c.token: c for c in self.contracts}

    def expiries(self) -> list[date]:
        return sorted({c.expiry for c in self.contracts})

    def current_expiry(self, today: date) -> date:
        """Nearest expiry on or after today. Moves on by itself once one passes."""
        future = [e for e in self.expiries() if e >= today]
        if not future:
            raise ValueError("No upcoming Nifty expiry in the instrument list")
        return future[0]

    def lot_size(self, expiry: date) -> int:
        sizes = {c.lot_size for c in self.contracts if c.expiry == expiry}
        if len(sizes) != 1:
            raise ValueError(f"Inconsistent lot sizes for {expiry}: {sizes}")
        return sizes.pop()

    def strikes(self, expiry: date) -> list[float]:
        return sorted({c.strike for c in self.contracts if c.expiry == expiry})

    def atm_strike(self, expiry: date, spot: float) -> float:
        strikes = self.strikes(expiry)
        # Nearest strike; ties go to the lower strike.
        return min(strikes, key=lambda k: (abs(k - spot), k))

    def atm(self, expiry: date, spot: float, option_type: str) -> Contract:
        if option_type not in ("CE", "PE"):
            raise ValueError("option_type must be CE or PE")
        k = self.atm_strike(expiry, spot)
        c = self._by_key.get((expiry, k, option_type))
        if c is None:
            raise ValueError(f"No {option_type} at strike {k:g} for {expiry}")
        return c

    def near_tokens(self, expiry: date, spot: float, width: int = 5) -> list[int]:
        """Tokens for strikes around the money, to subscribe on the live feed."""
        strikes = self.strikes(expiry)
        k = self.atm_strike(expiry, spot)
        i = strikes.index(k)
        chosen = strikes[max(0, i - width): i + width + 1]
        return [c.token for c in self.contracts if c.expiry == expiry and c.strike in chosen]

    def by_token(self, token: int) -> Contract:
        return self._by_token[token]


def verify_type(contract: Contract, pressed: str) -> None:
    """Refuse if the contract's type in Kite's list doesn't match the key pressed."""
    if contract.option_type != pressed:
        raise ContractTypeMismatch(
            f"Key was for {pressed} but contract {contract.tradingsymbol} is {contract.option_type}")
    suffix = contract.tradingsymbol[-2:]
    if suffix != pressed:
        raise ContractTypeMismatch(
            f"Trading symbol {contract.tradingsymbol} does not end in {pressed}")
