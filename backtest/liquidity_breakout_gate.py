"""
Candidate gate for the gold H4 liquidity breakout (owner 2026-10-25, after liquidity_breakout_test).  Same gate the
NDX-MACD / Wyckoff add-ons passed: frozen middle-of-cluster spec, independent source, random-entry benchmark, and the
FundedNext sim WITH both bots -- does it add profit beyond the live gold rules?

    python -m backtest.liquidity_breakout_gate

FROZEN SPEC (a middle cell, not the best): XAUUSD H4, swing 20, structure stop (opposite swing, 0.5-3 ATR), daily EMA200
trend filter, target 3R, buffer 0.  Read-only.
"""
from __future__ import annotations

import sys
import warnings

import numpy as np
import pandas as pd

from backtest import addon_cap_sim as acs
from backtest import all_pairs_verified as ap
from backtest import bot2_validation as b2
from backtest import book_test as bt
from backtest import liquidity_breakout_test as lb
from backtest import long_history_backtest as lh

warnings.filterwarnings("ignore")
FROM, RECENT = pd.Timestamp("2018-01-01", tz="UTC"), pd.Timestamp("2022-01-01", tz="UTC")
N, BUF, STOP, TP, TF = 20, 0.0, "structure", 3.0, "H4"


def rule(df, reg):
    return lb.trades(df, TF, N, BUF, STOP, TP, ap.COST["XAUUSD"], reg)


def st(t, since=None):
    t = t if since is None else t[t.entry >= since]
    if len(t) < 8:
        return f"n={len(t)}"
    return f"{t.R.mean():+.3f}R t{t.R.mean() / t.R.std() * np.sqrt(len(t)):+.1f} n{len(t)}"


def main() -> int:
    df = ap.data("XAUUSD", "H4")
    reg = lh.daily_regime(df, True)
    t = rule(df, reg)
    print("1) FROZEN gold H4 liquidity breakout, verified data")
    print("   all:", st(t), "| 2018+:", st(t, FROM), "| 2022+:", st(t, RECENT),
          "| years+:", f"{int((t.groupby(t.entry.dt.year).R.sum() > 0).sum())}/{t.entry.dt.year.nunique()}")

    print("2) independent source: Dukascopy gold H1 -> H4")
    duk = b2.h4_from_h1("XAUUSD.vx")
    duk["spr"], duk["tick_volume"] = ap.COST["XAUUSD"] * duk.close / 1.5, 1.0
    reg_d = lh.daily_regime(duk, True)
    td = rule(duk, reg_d)
    print("   Dukascopy 2018+:", st(td, FROM), "| all:", st(td))

    print("3) random-entry benchmark (200 runs: same count, random bars, same stop/target in ATR, daily-trend side)")
    from backtest.btc_strategies import base_atr
    from backtest import full_reassessment as fr
    from backtest import strategy_round5 as r5
    rng = np.random.default_rng(7)
    real = t[t.entry >= FROM]
    realR, nreal = real.R.mean(), len(real)
    pieces = [p for p in fr.segments(df) if len(p) > 300]
    better = 0
    for _ in range(200):
        rr = []
        for p in pieces:
            p = p.reset_index(drop=True)
            o, h, l, c = (p[k].to_numpy(float) for k in ("open", "high", "low", "close"))
            A = base_atr(h, l, c, 14)
            day = (p.time + pd.Timedelta(hours=3)).dt.tz_localize(None).dt.normalize()
            side = reg.side.reindex(day, method="ffill").to_numpy()
            cand = np.flatnonzero((p.time >= FROM).to_numpy() & np.isfinite(A) & np.isfinite(side) & (A > 0))
            if len(cand) < 10:
                continue
            k = max(1, int(round(nreal * len(cand) / len(real))))
            idx = rng.choice(cand, size=min(k, len(cand)), replace=False)
            d = np.zeros(len(c), np.int64)
            d[idx] = side[idx].astype(int)
            risk = 2.0 * A
            s = r5._sig(len(c))
            ok = d != 0
            s["d"][ok], s["stop"][ok], s["tgt"][ok] = d[ok], (c - d * risk)[ok], (c + d * TP * risk)[ok]
            tt = r5.simulate_piece(p, dict(s, hold=lb.HOLD[TF]), dict(cost_frac=ap.COST["XAUUSD"], swap_long=0, swap_short=0))
            if len(tt):
                rr.append(tt)
        if rr:
            better += int(pd.concat(rr).R.mean() >= realR)
    print(f"   random runs that match/beat the real {realR:+.3f}R: {better}/200 = {better / 2:.1f} % (want <= 5 %)")

    print("4) FundedNext 15K sim, both bots live, does gold H4 liquidity breakout ADD?")
    acs.gc.COMP["G_dc"] = ("XAUUSD", "D1", "donchian55_breakout", 1.0, 3.0)
    b1, b2x, nm, wl = acs.bot1(), acs.bot2_now(), acs.n_macd(), acs.wyckoff_live()
    lt = t.copy()
    lt["risk_frac_px"] = ap.COST["XAUUSD"] / lt.cost_R          # cost_R = cost_frac * entry / risk -> risk/entry
    lt["usd"] = acs.real_risk(lt, "XAUUSD")
    lt = lt.assign(dir=lt.dir, comp="L_gold", slot="L_gold", bot=2, sym="XAUUSD")
    # overlap with the live gold Donchian (G_dc)
    gdc = b2x[b2x.comp == "G_dc"]
    ov = 0
    for r in lt[lt.entry >= FROM].itertuples():
        if ((gdc.entry < r.exit) & (gdc.exit > r.entry) & (np.sign(gdc.dir) == r.dir)).any():
            ov += 1
    nlt = int((lt.entry >= FROM).sum())
    print(f"   gold liquidity-breakout trades overlapping a live G_dc trade (same dir, same time): {ov}/{nlt}")
    runs = [("both bots now", [b1, b2x, nm, wl]), ("+ gold H4 liquidity breakout", [b1, b2x, nm, wl, lt])]
    rows = []
    for label, parts in runs:
        kept = acs.simulate(pd.concat(parts, ignore_index=True))
        e = acs.evaluate(kept, label)
        rows.append({k: e[k] for k in ("setup", "trades/yr", "$/yr", "last 12 m $", "max drop $", "pass %", "fail %")})
    with pd.option_context("display.width", 200, "display.max_columns", 15):
        print(pd.DataFrame(rows).to_string(index=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
