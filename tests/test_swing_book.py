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


def _wy_bars(sym):
    """The Wyckoff backtest's own D1 bars (weekdays, UTC days) as a time column frame."""
    from backtest import wyckoff_all as wy
    return wy.bars(sym, "D1").rename_axis("time").reset_index()


CLASSIC = [c for c in sb.COMPONENTS if c.rule != "wyckoff_test"]
WYCKOFF = [c for c in sb.COMPONENTS if c.rule == "wyckoff_test"]


@pytest.mark.skipif(not HAVE_DATA, reason="verified zip data not present")
@pytest.mark.parametrize("comp", CLASSIC, ids=lambda c: c.name)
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
@pytest.mark.parametrize("comp", CLASSIC + [c for c in WYCKOFF if c.symbol in ("NDX100", "XAUUSD", "ETHUSD")],
                         ids=lambda c: c.name)
def test_three_years_of_history_is_enough(comp):
    """The bot loads ~20,000 H1 bars (~3 years): its signals over the last year equal the full-history ones."""
    df = _wy_bars(comp.symbol) if comp.rule == "wyckoff_test" else _bars(comp.symbol, comp.tf)
    df = df[df.time < pd.Timestamp("2026-09-01", tz="UTC")].reset_index(drop=True)
    span = pd.Timedelta(days=3 * 365)
    tail = df[df.time >= df.time.iloc[-1] - span].reset_index(drop=True)
    since = df.time.iloc[-1] - pd.Timedelta(days=365)
    full, short = sb.plans(df, comp), sb.plans(tail, comp)
    full, short = full[full.time >= since].reset_index(drop=True), short[short.time >= since].reset_index(drop=True)
    assert len(full) > 0
    assert (full.time.to_numpy() == short.time.to_numpy()).all() and (full.dir.to_numpy() == short.dir.to_numpy()).all()
    np.testing.assert_allclose(short.stop, full.stop, rtol=2e-3)


@pytest.mark.skipif(not HAVE_DATA, reason="verified zip data not present")
@pytest.mark.parametrize("comp", WYCKOFF, ids=lambda c: c.name)
def test_wyckoff_matches_backtest(comp):
    """Every Wyckoff backtest entry (backtest/wyckoff_all.run, long, test entry, range-high target) is a live signal on the
    same bar with the same stop / target.  The live rule may show extra setups only while the backtest was already in a
    trade (it skips new setups then; live, the component's slot does)."""
    from backtest import wyckoff_all as wy
    d = wy.bars(comp.symbol, "D1")
    ref = wy.run(d, comp.symbol, sb.WY_N, sb.WY_H, "none", "test", "opp")
    ref = ref[ref.side > 0]
    got = sb.plans(d.rename_axis("time").reset_index(), comp).set_index("time")
    assert len(ref) >= 5
    assert set(pd.to_datetime(ref.date)) <= set(got.index)
    for r in ref.itertuples():
        g = got.loc[r.date]
        ent = d.close.loc[r.date]
        risk = (ent - g.stop)
        assert risk > 0 and g.target > ent
        assert abs(r.cost_R - wy.COST[comp.symbol] * ent / risk) < 1e-9          # same stop (cost_R = cost / risk)
    extra = got.index.difference(pd.to_datetime(ref.date))
    pos = {t: i for i, t in enumerate(d.index)}
    busy = [(pos[pd.Timestamp(a_)], pos[pd.Timestamp(b_)] + 11) for a_, b_ in zip(ref.date, ref.exit)]   # spring in a trade,
    assert all(any(s <= pos[t] <= e for s, e in busy) for t in extra)                                     # test up to 10 later


def test_wyckoff_toy_setup():
    """A hand-made range: down-move, 30-day range, spring under the low that closes back in, then a test bar."""
    n = 80
    t = pd.date_range("2025-01-06", periods=n, freq="B", tz="UTC")
    c = np.r_[np.linspace(130, 101, 30), np.full(50, 100.0)]
    o, h, l = c.copy(), c + 2, c - 2
    j = 70                                                     # spring: low under the range low (98), close back in
    l[j], c[j], o[j] = 96.5, 99.5, 99.0
    o[j + 1], c[j + 1], l[j + 1], h[j + 1] = 98.6, 99.8, 98.2, 100.5   # test: dips near the low, holds the spring, up close
    p = pd.DataFrame({"time": t, "open": o, "high": h, "low": l, "close": c})
    comp = next(x for x in sb.COMPONENTS if x.name == "W_XAUUSD")
    pl = sb.plans(p, comp)
    assert list(pl.time) == [t[j + 1]] and pl.dir.iloc[0] == 1
    assert pl.target.iloc[0] == pytest.approx(102.0) and pl.stop.iloc[0] < 96.5


def test_component_settings():
    names = [c.name for c in sb.COMPONENTS]
    assert len(set(names)) == len(names) and len({c.magic for c in sb.COMPONENTS}) == len(names)
    assert all(27_100_000 < c.magic < 27_100_100 for c in sb.COMPONENTS)          # dashboard / publisher range
    assert not any(c.name == "N_macd" for c in sb.COMPONENTS)                     # removed 2026-10-27 (failed re-validation)
    assert 27_100_007 not in {c.magic for c in sb.COMPONENTS}                     # its magic is retired, not reused
    w = next(c for c in sb.COMPONENTS if c.name == "W_NDX100")
    assert sb.hold_of(w) == 90 and w.weekdays and w.plain
    assert sb.entry_ok(1, 100.0, 99.9, 100.2, 5.0, plain=True)[0]               # Wyckoff: tiny stop is allowed
    assert not sb.entry_ok(1, 100.0, 99.9, 100.2, 5.0)[0]                        # the other rules: 0.5 ATR minimum
    assert not sb.entry_ok(1, 100.0, 100.5, 102.0, 1.0, plain=True)[0]           # gapped below the stop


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
