"""
Fair-value-gap entry filter for the live H1 bot (execution/live_multi.py), owner 2026-10-27.

A signal is allowed only when a fair value gap sits in its direction within the last LOOKBACK completed H1 bars:
  bull FVG at bar i   low[i] > high[i-2]        (a 3-bar imbalance to the upside)   -> allows a BUY
  bear FVG at bar i   high[i] < low[i-2]                                            -> allows a SELL
Validated 2026-10-27 (backtest/structure_entry_filter + the strict gate): on BTC / ETH / USDJPY / gold it lifts per-trade
R (0.076 -> 0.094), beats 100 % of 999 random-drop runs, HAC t 3.55 and Dukascopy t 2.82 at doubled costs.  It keeps ~93 %
of signals -- it only blocks an entry with no gap for price to move into.  Off unless MULTI_FVG_SYMBOLS lists the symbol.

Same shape as strategy/calm_filter and regime_filter: a pure, unit-tested decision the live loop calls.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

LOOKBACK = 5
MIN_BARS = 3


def parse_symbols(raw: str) -> set[str]:
    return {s.strip() for s in (raw or "").split(",") if s.strip()}


def has_gap(df_completed: pd.DataFrame, direction: str, lookback: int = LOOKBACK) -> bool:
    """True if a fair value gap in `direction` ('BUY'/'SELL') exists in the last `lookback` completed bars."""
    if df_completed is None or len(df_completed) < MIN_BARS:
        return False
    h = df_completed["high"].to_numpy(float)
    l = df_completed["low"].to_numpy(float)
    gap = (l[2:] > h[:-2]) if direction == "BUY" else (h[2:] < l[:-2])   # aligned to bar index 2..n-1
    gap = np.concatenate([[False, False], gap])
    return bool(gap[-lookback:].any())


def allowed(df_completed: pd.DataFrame, direction: str, lookback: int = LOOKBACK) -> tuple[bool | None, str]:
    """(allowed, reason).  None = not enough bars yet (the caller retries next pass)."""
    if df_completed is None or len(df_completed) < MIN_BARS:
        return None, "not enough completed H1 bars for a fair value gap check"
    if has_gap(df_completed, direction, lookback):
        return True, "fair value gap present"
    return False, f"no fair value gap in the last {lookback} H1 bars"
