"""strategy/fvg_filter.py: fair-value-gap detection and the live-loop decision."""
import numpy as np
import pandas as pd

from strategy import fvg_filter as fv


def _bars(rows):
    # rows: list of (high, low); open/close filled so the frame is valid
    h = [r[0] for r in rows]
    l = [r[1] for r in rows]
    t = pd.date_range("2026-10-01", periods=len(rows), freq="1h", tz="UTC")
    return pd.DataFrame({"time": t, "open": l, "high": h, "low": l, "close": h})


def test_bull_and_bear_gap_detection():
    # bull FVG at index 2: low[2]=11 > high[0]=10
    up = _bars([(10, 9), (10.5, 9.5), (12, 11), (12, 11.2), (12, 11.3)])
    assert fv.has_gap(up, "BUY") and not fv.has_gap(up, "SELL")
    # bear FVG at index 2: high[2]=9 < low[0]=10
    dn = _bars([(11, 10), (10.5, 9.8), (9, 8), (9, 8.2), (9, 8.1)])
    assert fv.has_gap(dn, "SELL") and not fv.has_gap(dn, "BUY")


def test_gap_outside_lookback_is_ignored():
    # bull gap at index 2, then 6 plain bars -> outside a 5-bar window
    rows = [(10, 9), (10.5, 9.5), (12, 11)] + [(12, 11.5)] * 6
    assert not fv.has_gap(_bars(rows), "BUY", lookback=5)
    assert fv.has_gap(_bars(rows[:5]), "BUY", lookback=5)


def test_no_gap_when_bars_overlap():
    flat = _bars([(10, 9)] * 6)                      # every bar overlaps the one 2 back
    assert not fv.has_gap(flat, "BUY") and not fv.has_gap(flat, "SELL")


def test_allowed_contract():
    up = _bars([(10, 9), (10.5, 9.5), (12, 11), (12, 11.2), (12, 11.3)])
    assert fv.allowed(up, "BUY")[0] is True
    assert fv.allowed(up, "SELL")[0] is False
    assert fv.allowed(_bars([(10, 9)]), "BUY")[0] is None           # too few bars -> retry
    assert fv.parse_symbols("BTCUSD, ETHUSD ,XAUUSD") == {"BTCUSD", "ETHUSD", "XAUUSD"}
