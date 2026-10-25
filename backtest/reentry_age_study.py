"""
Owner 2026-10-25: "the rules use slow info (RSI, EMA).  Once a trade closes, a new trade is opened on past data, not on the
current market situation -> the market turns and we lose" (live example: ETH sell re-opened 18:00 on 22 Oct after a close,
stopped out 02:55).  Bot 1 live H1 rule, verified data, 2018+:

    python -m backtest.reentry_age_study

  1 each trade's class:  FRESH (no trade in that market in the last 24 h), or a same-direction RE-ENTRY within 24 h after the
    previous trade closed at its TARGET / STOP / TIME; opposite-direction within 24 h = FLIP
  2 signal age: how many H1 bars in a row the entry condition had already been true at the signal bar (1 = brand new)
  -> avg R, win %, both halves, per class
  3 rules built from it (one trade per market, as live), with Bot 2 held as live, FundedNext challenge from every month:
      skip re-entry after a STOP (24 h) / skip signals older than 6 / 12 / 24 bars / skip any re-entry (24 h)
Read-only.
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
from backtest import next_account_sim as nas
from backtest import smart_close_study as sc
from backtest import tp_weekday_study as tw
from backtest.btc_strategies import base_atr
from tools import zip_history as zh

warnings.filterwarnings("ignore")
FROM, HALF = sc.FROM, sc.HALF
GAP = pd.Timedelta(hours=24)


def trades(sym: str) -> pd.DataFrame:
    df = zh.resample(zh.load_m1(sym), "1h")
    reg = lh.daily_regime(df, True) if sym in lh.LIVE_FILTER else None
    out = []
    for p in fr.segments(df):
        if len(p) < 400:
            continue
        p = p.reset_index(drop=True)
        o, h, l, c = (p[k].to_numpy(float) for k in ("open", "high", "low", "close"))
        A = base_atr(h, l, c, 14)
        ent, _ = tw.signals(p, sym, True)                 # ent[i] = enter at bar i (signal bar i - 1)
        raw = np.sign(ent)
        age = np.zeros(len(c), np.int64)                  # bars in a row the condition has been on (at the entry bar)
        for i in range(1, len(c)):
            age[i] = age[i - 1] + 1 if raw[i] != 0 and raw[i] == raw[i - 1] else (1 if raw[i] != 0 else 0)
        d = np.zeros(len(c), np.int64)
        d[:-1] = ent[1:]
        if reg is not None:
            day = (p.time + pd.Timedelta(hours=3)).dt.tz_localize(None).dt.normalize()
            side = np.r_[reg.side.reindex(day, method="ffill").to_numpy()[1:], np.nan]
            d[(d != 0) & (d != side)] = 0
        if sym in ("NDX100", "USDJPY"):
            d[d < 0] = 0
        stop, tgt = c - d * 2.0 * A, c + d * 4.5 * A
        busy = -1
        for j in np.flatnonzero(d != 0):
            i = j + 1
            if i >= len(c) - 1 or i <= busy:
                continue
            r = sc.walk(o, h, l, c, A, i, int(d[j]), stop[j], tgt[j], 96, None)
            if r is None:
                continue
            x, xp, why = r
            ep = o[i]
            risk = d[j] * (ep - stop[j])
            out.append((p.time.iloc[i], p.time.iloc[x], int(d[j]), d[j] * (xp - ep) / risk - ap.COST[sym] * ep / risk, why,
                        int(age[i])))
            busy = x
    t = pd.DataFrame(out, columns=["entry", "exit", "dir", "R", "why", "age"])
    t["entry"], t["exit"] = pd.to_datetime(t.entry, utc=True), pd.to_datetime(t.exit, utc=True)
    t = t.sort_values("entry").reset_index(drop=True)
    prev_exit, prev_why, prev_dir = t.exit.shift(), t.why.shift(), t.dir.shift()
    near = (t.entry - prev_exit) <= GAP
    t["cls"] = np.where(~near, "FRESH", np.where(prev_dir != t.dir, "FLIP", "RE after " + prev_why.fillna("")))
    return t.assign(sym=sym, at_open=True)


def main() -> int:
    allt = pd.concat([trades(s) for s in tw.SYMS], ignore_index=True)
    x = allt[allt.entry >= FROM]
    a, b = x[x.entry < HALF], x[x.entry >= HALF]
    print("1) by what came before (24 h), Bot 1 since 2018")
    rows = []
    for k, g in x.groupby("cls"):
        rows.append({"class": k, "trades": len(g), "win %": round(100 * float((g.R > 0).mean()), 1),
                     "avg R": round(float(g.R.mean()), 3), "2018-21": round(float(a[a.cls == k].R.mean()), 3),
                     "2022-": round(float(b[b.cls == k].R.mean()), 3),
                     **{s: round(float(g[g.sym == s].R.mean()), 3) for s in tw.SYMS}})
    print(pd.DataFrame(rows).to_string(index=False))
    print("\n2) by signal age (H1 bars the entry condition had already been true)")
    bins = [0, 1, 3, 6, 12, 24, 10_000]
    labels = ["1 (new)", "2-3", "4-6", "7-12", "13-24", ">24"]
    x = x.assign(ab=pd.cut(x.age, bins, labels=labels))
    rows = []
    for k, g in x.groupby("ab"):
        if len(g):
            rows.append({"age": k, "trades": len(g), "win %": round(100 * float((g.R > 0).mean()), 1),
                         "avg R": round(float(g.R.mean()), 3), "2018-21": round(float(g[g.entry < HALF].R.mean()), 3),
                         "2022-": round(float(g[g.entry >= HALF].R.mean()), 3),
                         **{s: round(float(g[g.sym == s].R.mean()), 3) for s in tw.SYMS}})
    print(pd.DataFrame(rows).to_string(index=False))

    print("\n3) rules (Bot 1 changed, Bot 2 held as live, FundedNext challenge)")
    r2 = sc.bot2(lambda tf: [("hold", None)])["hold"]

    def live(t):
        t = t.sort_values(["entry", "sym"]).reset_index(drop=True)
        t = nas.capped(t[t.entry >= FROM - pd.Timedelta(days=30)], crypto=2)
        return t.assign(R=t.R.where(~t.sym.isin(["BTCUSD", "ETHUSD"]), t.R * 0.30 / 0.35))

    # a skip rule changes which later trades exist (the market is free earlier/later), so rebuild per rule by filtering the
    # signal stream: here a skipped trade simply does not happen (approximation: the next signal in that market is taken)
    rules = {"live (no change)": allt, "skip re-entry after STOP": allt[allt.cls != "RE after stop"],
             "skip any re-entry (24 h)": allt[~allt.cls.str.startswith("RE")],
             "skip signal age > 24": allt[allt.age <= 24], "skip signal age > 12": allt[allt.age <= 12],
             "skip signal age > 6": allt[allt.age <= 6]}
    res = []
    for k, t in rules.items():
        e = bt.evaluate(bt.book({"live": live(t), **r2}, max_open=8), 0.0035, k)
        y = live(t)
        y = y[y.entry >= FROM]
        e["2018-21 $"] = round(float((y[y.entry < HALF].R * 0.0035 * 15000).sum()))
        e["2022- $"] = round(float((y[y.entry >= HALF].R * 0.0035 * 15000).sum()))
        res.append(e)
    with pd.option_context("display.width", 300, "display.max_columns", 30):
        print(pd.DataFrame(res).to_string(index=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
