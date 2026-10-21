"""strategy/swing_book.py (Bot 2): the live rule copy must give the backtest's signals, and ~3 years of history (what the bot
loads from MT5) must give the same recent signals as the full history.  Uses the verified zip data; skipped where it is absent
(the VPS)."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from strategy import swing_book as sb

ROOT = Path(__file__).resolve().parents[1]
HAVE_DATA = (ROOT / "data" / "zips" / "m1_XAUUSD.pkl").exists()


def _bars(sym, tf):
    from backtest import all_pairs_verified as ap
    from backtest import bot2_golive_check as gc
    return (gc.data(sym, tf) if sym in ("SPX500", "ETHUSD") else ap.data(sym, tf)).reset_index(drop=True)


@pytest.mark.skipif(not HAVE_DATA, reason="verified zip data not present")
@pytest.mark.parametrize("comp", sb.COMPONENTS, ids=lambda c: c.name)
def test_rules_match_backtest(comp):
    from backtest import bot2_validation as b2
    from backtest import full_reassessment as fr
    df = _bars(comp.symbol, comp.tf)
    p = df if comp.tf == "D1" else max(fr.segments(df), key=len).reset_index(drop=True)
    d, stop, tgt = b2.signals(p, comp.tf, comp.rule, comp.sl_atr, comp.tp)
    ref = pd.DataFrame({"time": p.time, "dir": d, "stop": stop, "target": tgt})[d != 0].reset_index(drop=True)
    got = sb.plans(p, comp)
    assert len(got) == len(ref) > 20
    assert (got.time.to_numpy() == ref.time.to_numpy()).all()
    assert (got.dir.to_numpy() == ref.dir.to_numpy()).all()
    np.testing.assert_allclose(got.stop, ref.stop, rtol=1e-9)
    np.testing.assert_allclose(got.target, ref.target, rtol=1e-9)


@pytest.mark.skipif(not HAVE_DATA, reason="verified zip data not present")
@pytest.mark.parametrize("comp", sb.COMPONENTS, ids=lambda c: c.name)
def test_three_years_of_history_is_enough(comp):
    """The bot loads ~20,000 H1 bars (~3 years): its signals over the last year equal the full-history ones."""
    df = _bars(comp.symbol, comp.tf)
    df = df[df.time < pd.Timestamp("2026-09-01", tz="UTC")].reset_index(drop=True)
    span = pd.Timedelta(days=3 * 365)
    tail = df[df.time >= df.time.iloc[-1] - span].reset_index(drop=True)
    since = df.time.iloc[-1] - pd.Timedelta(days=365)
    full, short = sb.plans(df, comp), sb.plans(tail, comp)
    full, short = full[full.time >= since].reset_index(drop=True), short[short.time >= since].reset_index(drop=True)
    assert len(full) > 0
    assert (full.time.to_numpy() == short.time.to_numpy()).all() and (full.dir.to_numpy() == short.dir.to_numpy()).all()
    np.testing.assert_allclose(short.stop, full.stop, rtol=2e-3)


def test_build_bars_and_forming_split():
    t = pd.date_range("2026-10-19 00:00", periods=30, freq="1h", tz="UTC")
    h1 = pd.DataFrame({"time": t, "open": np.arange(30.0), "high": np.arange(30.0) + 1, "low": np.arange(30.0) - 1,
                       "close": np.arange(30.0) + 0.5})
    b = sb.build_bars(h1, "H4")
    assert len(b) == 8 and b.open.iloc[1] == 4 and b.high.iloc[1] == 8 and b.close.iloc[1] == 7.5
    done, forming = sb.split_forming(b, pd.Timestamp("2026-10-20 05:10", tz="UTC"), "H4")
    assert done.time.iloc[-1] == pd.Timestamp("2026-10-20 00:00", tz="UTC")
    assert forming.time == pd.Timestamp("2026-10-20 04:00", tz="UTC")
    d = sb.build_bars(h1, "D1")
    done, forming = sb.split_forming(d, pd.Timestamp("2026-10-20 05:10", tz="UTC"), "D1")
    assert len(done) == 1 and forming.time == pd.Timestamp("2026-10-20", tz="UTC")


def test_entry_filter_and_hold_count():
    assert sb.entry_ok(1, 100.0, 98.0, 108.0, 1.0)[0]
    assert not sb.entry_ok(1, 100.0, 99.7, 108.0, 1.0)[0]           # gap up: stop now 0.3 ATR away
    assert not sb.entry_ok(1, 100.0, 93.0, 108.0, 1.0)[0]           # gap down far below: 7 ATR
    assert not sb.entry_ok(1, 107.5, 98.0, 108.0, 1.0)[0]           # target nearly reached at the open
    assert not sb.entry_ok(-1, 100.0, 102.0, 101.0, 1.0)[0]         # target on the wrong side
    bars = pd.DataFrame({"time": pd.date_range("2026-10-01", periods=25, freq="1D", tz="UTC")})
    assert sb.bars_since(bars, pd.Timestamp("2026-10-01 00:05", tz="UTC"), "D1") == 24
    assert sb.bars_since(bars, pd.Timestamp("2026-10-05 13:00", tz="UTC"), "D1") == 20
