"""
Account-wide open-risk cap shared by Bot 1 (execution/live_multi.py) and Bot 2 (execution/swing_bot.py) (added 2026-10-23).

FundedNext allows at most 3 % risk open at any time, measured against the INITIAL balance: per trade, the money lost if
it hits its stop loss, or its floating loss if that is bigger (a gap past the stop); swap and commission are left out.
1st violation = the profit of those trades is removed, 2nd = the account is cut to 1 % for good.  Each bot used to cap
only its own trades (Bot 1 3 %, Bot 2 1.5 %), so together they could pass 3 %.  Before every entry both bots now add up
EVERY open position on the account -- Bot 1, Bot 2 and hand trades -- and skip the trade if the total would pass
ACCOUNT_MAX_OPEN_RISK (default 2.5 %, leaving room for slippage and the two bots sending at the same moment).

ACCOUNT_RISK_BASE   the firm's initial balance (e.g. 15000); empty = the account balance
ACCOUNT_MAX_OPEN_RISK   share of that base all open trades may risk together (0 = off)
ACCOUNT_MAX_SYMBOL_SIDE_RISK   optional: share one symbol may risk in one direction across both bots (FundedNext's
                               "one-sided betting"); 0 / empty = off
An open position without a stop loss blocks new entries: its risk is unknown and the firm flags it anyway.
"""
from __future__ import annotations

import os
from typing import Callable, Optional

ValueFn = Callable[[str, str, float], Optional[float]]      # (symbol, "BUY"/"SELL", price) -> loss per lot per 1.0 move


def _env_f(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "") or default)
    except ValueError:
        return default


def settings() -> dict:
    return {"base": _env_f("ACCOUNT_RISK_BASE", 0.0), "max_frac": _env_f("ACCOUNT_MAX_OPEN_RISK", 0.025),
            "symbol_side_frac": _env_f("ACCOUNT_MAX_SYMBOL_SIDE_RISK", 0.0)}


def position_risk(p: dict, value_per_unit: Optional[float]) -> Optional[float]:
    """Money at risk in one open position: loss to its stop, or the floating loss if bigger (swap left out).
    0 once the stop is at or past the entry.  None when the risk cannot be told (no stop, or no price value)."""
    floating = max(0.0, -float(p.get("profit") or 0.0))
    sl = float(p.get("sl") or 0.0)
    if sl <= 0 or not value_per_unit:
        return None
    dist = p["price_open"] - sl if p["type"] == "BUY" else sl - p["price_open"]
    return max(max(dist, 0.0) * p["volume"] * value_per_unit, floating)


def check(positions: list[dict], value_fn: ValueFn, *, new_risk: float, symbol: str, side: str, base: float,
          max_frac: float, symbol_side_frac: float = 0.0) -> tuple[bool, str, bool]:
    """(ok, reason, retry).  ok=False with retry=True means try again on the next pass (a position could not be
    valued); retry=False means this entry is blocked."""
    if max_frac <= 0 or base <= 0:
        return True, "off", False
    total = same = 0.0
    for p in positions:
        r = position_risk(p, value_fn(p["symbol"], p["type"], p["price_open"]) if float(p.get("sl") or 0) > 0 else None)
        if r is None:
            if float(p.get("sl") or 0) <= 0:
                return False, f"open {p['symbol']} #{p.get('ticket')} has no stop loss", False
            return False, f"cannot value open {p['symbol']} #{p.get('ticket')}", True
        total += r
        if p["symbol"] == symbol and p["type"] == side:
            same += r
    if total + new_risk > max_frac * base:
        return (False, f"account open risk ${total:,.0f} + ${new_risk:,.0f} > {max_frac:.1%} of ${base:,.0f}"
                       " (all bots + hand trades)", False)
    if symbol_side_frac > 0 and same + new_risk > symbol_side_frac * base:
        return (False, f"{symbol} {side} risk ${same:,.0f} + ${new_risk:,.0f} > {symbol_side_frac:.1%} of ${base:,.0f}"
                       " (one-sided cap)", False)
    return True, f"account open risk ${total + new_risk:,.0f} of ${max_frac * base:,.0f}", False


def check_gw(gw, *, new_risk: float, symbol: str, side: str) -> tuple[bool, str, bool]:
    """check() on the live account through an mt5 gateway (positions + order_calc_profit)."""
    s = settings()
    base = s["base"] or float((gw.account_info() or {}).get("balance") or 0.0)
    return check(gw.positions(), gw.calc_value_per_unit, new_risk=new_risk, symbol=symbol, side=side, base=base,
                 max_frac=s["max_frac"], symbol_side_frac=s["symbol_side_frac"])
