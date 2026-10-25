"""research/mnq: indicator causality, signal timing, contract sizing, stop / target handling and drawdown logic."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from research.mnq import data as D
from research.mnq import prop as PR
from research.mnq import simulator as SM
from research.mnq import strategies as ST

ROOT = Path(__file__).resolve().parents[1]
HAVE = (ROOT / "data" / "zips" / "m1_NDX100.pkl").exists() and (ROOT / "data" / "alpaca" / "QQQ_m1.pkl").exists()
CFG = D.load_config()


def _minutes(o, h, l, c):
    n = len(o)
    t = pd.date_range("2026-01-05 09:30", periods=n, freq="1min", tz=D.ET)
    return pd.DataFrame({"t": t, "o": o, "h": h, "l": l, "c": c, "gi": np.arange(n), "mos": np.arange(n),
                         "session": pd.Timestamp("2026-01-05")})


def _order(entry_gi, flat_gi, d, stop, target=np.nan, rmult=1.5):
    return pd.DataFrame({"session": [pd.Timestamp("2026-01-05")], "k": [0], "dir": [d], "stop": [stop],
                         "target": [target], "rmult": [rmult], "note": [""], "entry_gi": [entry_gi],
                         "flat_gi": [flat_gi], "entry_mos": [entry_gi]})


def test_stop_first_when_both_hit_in_one_minute():
    m = _minutes([100, 100, 100, 100], [100.5, 104, 100.5, 100.5], [99.5, 97, 99.5, 99.5], [100, 100, 100, 100])
    r = SM.simulate(_order(0, 3, 1, 98.0), m, CFG, fixed_contracts=1)
    assert r.status.iat[0] == "traded" and r.reason.iat[0] == "stop"
    assert r["exit"].iat[0] == pytest.approx(98.0 - 0.25)                      # stop - 1 tick slippage


def test_target_from_fill_and_limit_fill():
    m = _minutes([100, 100.5, 101, 104], [100.5, 101, 104, 104], [99.9, 100.2, 100.8, 103], [100.4, 100.9, 103.9, 104])
    r = SM.simulate(_order(0, 3, 1, 98.0, rmult=1.5), m, CFG, fixed_contracts=1)
    fill = 100.0 + 0.25
    assert r.entry.iat[0] == pytest.approx(fill) and r.target_px.iat[0] == pytest.approx(fill + 1.5 * (fill - 98.0))
    assert r.reason.iat[0] == "target" and r["exit"].iat[0] == pytest.approx(r.target_px.iat[0])


def test_gap_through_stop_fills_at_open_and_flatten():
    m = _minutes([100, 100, 96, 96], [100.5, 100.4, 96.5, 96.5], [99.8, 99.9, 95.5, 95.5], [100, 100, 96, 96])
    r = SM.simulate(_order(0, 3, 1, 98.0), m, CFG, fixed_contracts=1)
    assert r.reason.iat[0] == "stop_gap" and r["exit"].iat[0] == pytest.approx(96 - 0.25)
    m2 = _minutes([100, 100.2, 100.1, 100.3], [100.4] * 4, [99.9] * 4, [100.1] * 4)
    r2 = SM.simulate(_order(0, 3, 1, 98.0), m2, CFG, fixed_contracts=1)
    assert r2.reason.iat[0] == "flatten" and r2["exit"].iat[0] == pytest.approx(100.3 - 0.25)


def test_invalid_entries_and_fixed_target_already_passed():
    m = _minutes([97, 97, 97], [97.5] * 3, [96.5] * 3, [97] * 3)
    assert SM.simulate(_order(0, 2, 1, 98.0), m, CFG, fixed_contracts=1).status.iat[0] == "invalid"   # gap below stop
    m2 = _minutes([101, 101, 101], [101.5] * 3, [100.5] * 3, [101] * 3)
    assert SM.simulate(_order(0, 2, 1, 99.0, target=100.0), m2, CFG, fixed_contracts=1).status.iat[0] == "invalid"


def test_contract_sizing_whole_micros_and_rejection():
    m = _minutes([100, 100, 100, 100], [100.5] * 4, [99.5] * 4, [100] * 4)
    # risk per contract = (100.25 - 90 + 0.25) * $2 + 2 * 0.95 = 22.9 -> $200 budget = 8 contracts
    r = SM.simulate(_order(0, 3, 1, 90.0), m, CFG, risk_usd=200)
    assert r.contracts.iat[0] == 8 and r.planned_risk_usd.iat[0] <= 200
    r2 = SM.simulate(_order(0, 3, 1, 0.0), m, CFG, risk_usd=100)            # one contract risks > $100
    assert r2.status.iat[0] == "rejected"
    r3 = SM.simulate(_order(0, 3, 1, 99.0), m, CFG, risk_usd=10_000)
    assert r3.contracts.iat[0] == CFG["risk"]["max_contracts"]


def test_trailing_eod_floor_lock_and_intraday_breach():
    cfg = CFG
    # day 1 +1,500 (EOD high 51,500 -> floor 49,500), day 2 +700 (52,200 -> floor 50,200 capped at lock 50,100),
    # day 3 a trade whose open loss reaches 52,200 - 2,150 = 50,050 <= floor 50,100 -> intraday breach
    net = np.array([1500.0, 700.0, -10.0])
    mae = np.array([10.0, 10.0, 2150.0])
    off = np.array([0, 1, 2, 3], np.int64)
    r = PR.run_paths(off, net, mae, [np.arange(3)], cfg).iloc[0]
    assert r.challenge == 2 and r.days_to_pass == 3
    r2 = PR.run_paths(off, net, np.array([10.0, 10.0, 2050.0]), [np.arange(3)], cfg).iloc[0]
    assert r2.challenge == 0                                                    # 50,150 > floor: survives


def test_challenge_pass_and_funded_payout_rules():
    # pass on day 1 (+3,000); funded: after 3 days of +300 the cycle is 900 >= 500 with the best day 33 % <= 40 %
    # -> payout 900 at that day's end (trader 810); day 4 starts a new cycle that is not yet eligible
    net = np.array([3000.0, 300.0, 300.0, 300.0, 300.0])
    off = np.arange(6, dtype=np.int64)
    r = PR.run_paths(off, net, np.zeros(5), [np.arange(5)], CFG).iloc[0]
    assert r.challenge == 1 and r.days_to_pass == 1 and r.payouts == 1 and r.paid == pytest.approx(810.0)
    # one big day: best day > 40 % of the cycle -> no payout yet
    net2 = np.array([3000.0, 900.0, 50.0, 50.0])
    r2 = PR.run_paths(np.arange(5, dtype=np.int64), net2, np.zeros(4), [np.arange(4)], CFG).iloc[0]
    assert r2.payouts == 0


@pytest.mark.skipif(not HAVE, reason="NDX / QQQ minute data not present")
def test_vwap_is_causal_and_entries_follow_the_signal_bar():
    m = D.build(CFG)
    day = m.minutes[m.minutes.session == m.minutes.session.iloc[50_000]]
    tp = (day.h + day.l + day.c) / 3
    i = 120
    v = day.v.iloc[:i + 1]
    assert day.vwap.iat[i] == pytest.approx(float((v * tp.iloc[:i + 1]).sum() / v.sum()))
    sig = ST.signals("A", ST.BASE["A"], m.bars5[m.bars5.session.isin(m.sessions.index[:200])], m.sessions)
    o = SM.orders(sig, m.bars5, m.minutes, m.sessions)
    sig_end = (o.k + 1) * 5
    assert (o.entry_mos == sig_end).all() and (o.k >= 3).all()                 # next bar's open, after the OR
    mins = m.minutes.set_index("gi")
    ok = o[o.entry_gi >= 0]
    assert (mins.loc[ok.entry_gi, "mos"].to_numpy() == ok.entry_mos.to_numpy()).all()
