"""
Owner 2026-10-22: "every SL is in support or resistance, all will hit SL".  Two questions on the live H1 rule (Bot 1):

    python -m backtest.sl_at_sr_test

  1 Is it true?  For each trade, the nearest confirmed swing level on the stop side (a 3-bar fractal low for a buy / high for a
    sell, confirmed 3 bars later, last 120 bars, between the stop zone and the entry).  Classes by where the 2 ATR stop sits:
      AT level    the level is within 0.3 ATR of the stop (the stop sits in the support / resistance zone)
      BEHIND      the level is between entry and stop, more than 0.3 ATR inside the stop (the stop is protected by it)
      NONE        no level in that range
    -> share of trades, stop-hit rate and avg R per class.
  2 Does moving the stop help?  (target stays at entry +- 4.5 ATR; the lot shrinks with a wider stop, so $ risk is the same)
      base        stop 2 ATR (live)
      shift03/05  if a level is within 0.3 ATR of the stop or up to 0.5 ATR beyond it, put the stop 0.3 / 0.5 ATR beyond
                  that level (max 3 ATR)
      swing02/05  stop = the nearest swing level - 0.2 / 0.5 ATR, kept between 1 and 3 ATR (no level: 2 ATR)
Live rules (strong-signal gold / NDX, daily EMA200 filter gold / NDX / USDJPY, NDX / USDJPY buy-only, weekend-flat crypto),
verified zip H1 data, FundedNext costs, one trade per market, from 2018.  Read-only.
"""
from __future__ import annotations

import sys
import warnings

import numpy as np
import pandas as pd

from backtest import all_pairs_verified as ap
from backtest import book_test as bt
from backtest import full_reassessment as fr
from backtest import long_history_backtest as lh
from backtest import strategy_round5 as r5
from backtest import tp_weekday_study as tw
from backtest.btc_strategies import base_atr
from tools import zip_history as zh

warnings.filterwarnings("ignore")
FROM = pd.Timestamp("2018-01-01", tz="UTC")
TP_ATR, SL_ATR, LOOK, K = 4.5, 2.0, 120, 3
VARIANTS = ["base", "shift03", "shift05", "swing02", "swing05"]


def swing_levels(h, l):
    """Fractal lows / highs, each usable only from the bar it is confirmed (K bars after it)."""
    n = len(l)
    lo_ok, hi_ok = np.zeros(n, bool), np.zeros(n, bool)
    for j in range(K, n - K):
        w_l, w_h = l[j - K:j + K + 1], h[j - K:j + K + 1]
        lo_ok[j] = l[j] == w_l.min()
        hi_ok[j] = h[j] == w_h.max()
    return np.flatnonzero(lo_ok), np.flatnonzero(hi_ok)


def nearest_level(i, d, entry, a, lows, highs, l, h):
    """Nearest confirmed swing level on the stop side of a trade signalled at bar i: between entry - 0.3 ATR and entry - 3.5 ATR
    (buy; mirrored for a sell).  None if there is none."""
    if d > 0:
        idx = lows[(lows <= i - K) & (lows >= i - LOOK)]
        lv = l[idx]
        lv = lv[(lv < entry - 0.3 * a) & (lv > entry - 3.5 * a)]
        return lv.max() if len(lv) else None
    idx = highs[(highs <= i - K) & (highs >= i - LOOK)]
    lv = h[idx]
    lv = lv[(lv > entry + 0.3 * a) & (lv < entry + 3.5 * a)]
    return lv.min() if len(lv) else None


def run(sym: str) -> pd.DataFrame:
    df = zh.resample(zh.load_m1(sym), "1h")
    reg = lh.daily_regime(df, True) if sym in lh.LIVE_FILTER else None
    cf = dict(cost_frac=ap.COST[sym], swap_long=0.0, swap_short=0.0)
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
        lows, highs = swing_levels(h, l)
        sig = np.flatnonzero(d != 0)
        lvl = np.full(len(c), np.nan)
        for i in sig:
            v = nearest_level(i, d[i], c[i], A[i], lows, highs, l, h)
            lvl[i] = np.nan if v is None else v
        base_stop = c - d * SL_ATR * A
        gap = d * (base_stop - lvl) / A                 # > 0: level beyond the stop; < 0: level inside (between entry and stop)
        cls = np.where(np.isnan(lvl), "NONE", np.where(np.abs(gap) <= 0.3, "AT level", np.where(gap < 0, "BEHIND", "NONE")))
        for v in VARIANTS:
            stop = base_stop.copy()
            if v.startswith("shift"):
                buf = 0.3 if v == "shift03" else 0.5
                move = ~np.isnan(lvl) & (gap >= -0.3) & (gap <= 0.5)
                stop = np.where(move, lvl - d * buf * A, stop)
            elif v.startswith("swing"):
                buf = 0.2 if v == "swing02" else 0.5
                stop = np.where(np.isnan(lvl), stop, lvl - d * buf * A)
            risk = np.clip(d * (c - stop), (1.0 if v.startswith("swing") else SL_ATR) * A, 3.0 * A)
            stop = c - d * risk
            s = r5._sig(len(c))
            ok = d != 0
            s["d"][ok], s["stop"][ok], s["tgt"][ok] = d[ok], stop[ok], (c + d * TP_ATR * A)[ok]
            t = r5.simulate_piece(p, dict(s, hold=96), cf)
            if len(t):
                sigbar = p.time.searchsorted(t.entry) - 1
                out.append(t.assign(variant=v, sym=sym, cls=cls[sigbar], risk_atr=(risk / A)[sigbar],
                                    at_open=t.reason.ne("stop") & t.reason.ne("target")))
    t = pd.concat(out, ignore_index=True)
    return t[t.entry >= FROM - pd.Timedelta(days=30)]


def main() -> int:
    allt = pd.concat([run(s) for s in tw.SYMS], ignore_index=True)
    b = allt[(allt.variant == "base") & (allt.entry >= FROM)]
    print("1) where does the live 2 ATR stop sit?  (live rule, 5 markets, since 2018)")
    rows = []
    for k, g in b.groupby("cls"):
        rows.append({"stop sits": k, "trades": len(g), "share %": round(100 * len(g) / len(b), 1),
                     "stop hit %": round(100 * float((g.reason == "stop").mean()), 1),
                     "target hit %": round(100 * float((g.reason == "target").mean()), 1), "avg R": round(float(g.R.mean()), 3)})
    print(pd.DataFrame(rows).to_string(index=False))
    print("\n2) moving the stop (same $ risk per trade, Bot 1 alone at 0.35 %, FundedNext challenge from every month)")
    res = []
    for v in VARIANTS:
        t = allt[allt.variant == v].sort_values(["entry", "sym"]).reset_index(drop=True)
        from backtest import next_account_sim as nas
        t = nas.capped(t, crypto=2)
        t = t.assign(R=t.R.where(~t.sym.isin(["BTCUSD", "ETHUSD"]), t.R * 0.25 / 0.35))      # crypto 0.25 % (live since 10-21)
        x = t[t.entry >= FROM]
        r = bt.evaluate(bt.book({"live": t}), 0.0035, v)
        r.update({"stop hit %": round(100 * float((x.reason == "stop").mean()), 1), "avg stop ATR": round(float(x.risk_atr.mean()), 2)})
        for s in tw.SYMS:
            r[s] = round(float(x[x.sym == s].R.mean()), 3)
        res.append(r)
    with pd.option_context("display.width", 300, "display.max_columns", 30):
        print(pd.DataFrame(res).to_string(index=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
