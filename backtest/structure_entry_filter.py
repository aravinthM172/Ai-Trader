"""
Owner 2026-10-26: "orders taken blindly once RSI hits 40 without seeing support/resistance or FVG".  Test structure-aware
ENTRY filters on Bot 1's live rule: only take the signal when the market structure agrees.

    python -m backtest.structure_entry_filter

Filters (each judged on its own, verified H1 data, FN costs, from 2018, one trade per market):
  fvg       require a fair value gap in the trade direction in the last 5 bars (bull FVG for a buy = low[i] > high[i-2],
            the middle bar's imbalance not yet filled at entry; mirror for a sell)
  room      skip a SELL whose nearest support (lowest low of the last 50 bars) is within R_MIN ATR below the entry
            (selling straight into support); mirror: skip a BUY whose nearest resistance is within R_MIN ATR above.
            R_MIN = 1.0 / 1.5 ATR
  both      fvg AND room
Baseline = live (no filter).  Reports pooled avg R and the FundedNext sim with both bots (Bot 2 held as live).  Read-only.
"""
from __future__ import annotations

import sys
import warnings

import numpy as np
import pandas as pd

from backtest import addon_cap_sim as acs
from backtest import all_pairs_verified as ap
from backtest import full_reassessment as fr
from backtest import long_history_backtest as lh
from backtest import next_account_sim as nas
from backtest import strategy_round5 as r5
from backtest import strategy_round7 as r7
from backtest import tp_weekday_study as tw
from backtest.btc_strategies import base_atr
from tools import zip_history as zh

warnings.filterwarnings("ignore")
FROM = pd.Timestamp("2018-01-01", tz="UTC")


def trades(sym, which, rmin=1.0):
    df = zh.resample(zh.load_m1(sym), "1h")
    reg = lh.daily_regime(df, True) if sym in lh.LIVE_FILTER else None
    out = []
    for p in fr.segments(df):
        if len(p) < 400:
            continue
        p = p.reset_index(drop=True)
        o, h, l, c = (p[k].to_numpy(float) for k in ("open", "high", "low", "close"))
        A = base_atr(h, l, c, 14)
        ent, _ = tw.signals(p, sym, True)
        d = np.zeros(len(c), np.int64)
        d[:-1] = ent[1:]
        if reg is not None:
            day = (p.time + pd.Timedelta(hours=3)).dt.tz_localize(None).dt.normalize()
            side = np.r_[reg.side.reindex(day, method="ffill").to_numpy()[1:], np.nan]
            d[(d != 0) & (d != side)] = 0
        if sym in ("NDX100", "USDJPY"):
            d[d < 0] = 0
        res50, sup50 = r7.hi(h, 50), r7.lo(l, 50)
        bull_gap = np.r_[False, False, l[2:] > h[:-2]]
        bear_gap = np.r_[False, False, h[2:] < l[:-2]]
        n = len(c)
        keep = np.ones(n, bool)
        if which in ("fvg", "both"):
            bw = pd.Series(bull_gap).rolling(5).max().fillna(0).to_numpy() > 0      # a bull gap in the last 5 bars
            sw = pd.Series(bear_gap).rolling(5).max().fillna(0).to_numpy() > 0
            keep &= np.where(d > 0, bw, np.where(d < 0, sw, True))
        if which in ("room", "both"):
            room_sell = (o - sup50) > rmin * A
            room_buy = (res50 - o) > rmin * A
            keep &= np.where(d < 0, room_sell, np.where(d > 0, room_buy, True))
        d = np.where(keep, d, 0)
        ok = d != 0
        if not ok.any():
            continue
        sgl = r5._sig(n)
        sgl["d"][ok] = d[ok]
        sgl["stop"] = np.where(ok, o - d * 2 * A, np.nan)
        sgl["tgt"] = np.where(ok, o + d * 4.5 * A, np.nan)
        tt = r5.simulate_piece(p, dict(sgl, hold=96), dict(cost_frac=ap.COST[sym], swap_long=0, swap_short=0))
        if len(tt):
            out.append(tt)
        t = pd.concat(out, ignore_index=True) if out else pd.DataFrame(columns=["entry", "exit", "dir", "R", "cost_R"])
    return t[t.entry >= FROM - pd.Timedelta(days=30)].assign(sym=sym)


def sim(per_sym):
    acs.gc.COMP["G_dc"] = ("XAUUSD", "D1", "donchian55_breakout", 1.0, 3.0)
    b2, nm, wl = acs.bot2_now(), acs.n_macd(), acs.wyckoff_live()
    live = pd.concat(per_sym, ignore_index=True).sort_values(["entry", "sym"]).reset_index(drop=True)
    live = nas.capped(live.assign(at_open=live.reason.ne("stop")), crypto=2)
    live = live.assign(R=live.R.where(~live.sym.isin(["BTCUSD", "ETHUSD"]), live.R * 0.30 / 0.35))
    b1 = live.assign(usd=np.where(live.sym.isin(["BTCUSD", "ETHUSD"]), 0.0030, 0.0035) * acs.EQ,
                     comp="B1_" + live.sym, slot="B1_" + live.sym, bot=1)[
        ["entry", "exit", "dir", "R", "usd", "sym", "comp", "slot", "bot"]]
    kept = acs.simulate(pd.concat([b1, b2, nm, wl], ignore_index=True))
    return acs.evaluate(kept, "x")


def main() -> int:
    import backtest.structure_entry_filter as self
    rows = []
    variants = [("live (no filter)", "none", 0), ("FVG required", "fvg", 0), ("not into support/res 1 ATR", "room", 1.0),
                ("not into support/res 1.5 ATR", "room", 1.5), ("FVG + room 1 ATR", "both", 1.0)]
    for label, which, rmin in variants:
        per = [trades(s, which if which != "none" else "none", rmin or 1.0) for s in tw.SYMS]
        pooled = pd.concat(per, ignore_index=True)
        x = pooled[pooled.entry >= FROM]
        e = sim(per)
        rows.append({"filter": label, "trades/yr": round(len(x) / ((x.entry.max() - FROM).days / 365.25)),
                     "avg R": round(x.R.mean(), 3), "$/yr": e["$/yr"], "last 12 m $": e["last 12 m $"],
                     "max drop $": e["max drop $"], "pass %": e["pass %"], "fail %": e["fail %"]})
        print(label, "done", flush=True)
    with pd.option_context("display.width", 230, "display.max_columns", 20):
        print(pd.DataFrame(rows).to_string(index=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
