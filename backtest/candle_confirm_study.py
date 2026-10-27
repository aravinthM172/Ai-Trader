"""
Candle confirmation on the live bots' own entries (owner 2026-10-27: "to find chart patterns and candle confirmation do
you need AI?" -> no, rules -> "yes" test it).

Base trades 2018+:  Bot 1 H1 (BTC ETH gold NDX; USDJPY m1 is blocked by the clock audit), with the live FVG filter on
BTC / ETH / gold;  Bot 2 components (bot2_golive_check.COMP) on their own H4 / D1 bars.
Signal candle = the last completed bar before the entry bar.  Features (in the trade's direction d):
  close_dir   d * (close - open) > 0
  strong      close in the outer 30 % of the bar's range, in direction
  engulf      close_dir and body engulfs the previous body
  pin         rejection wick against the trade >= 2x body, close in the outer third
  inside      bar inside the previous bar
  doji        body < 10 % of range
  big         body > 1 ATR (climax / chase)
  three       3 closes in a row in direction
FILTER  skip when the feature is absent (or present, for inside / doji / big).  PASS = the skipped trades lose in the
        first 60 % AND the last 40 % (t <= -2), and the kept mean beats >= 95 % of random drops of the same size.
WAIT1   enter one bar later at its open, only if the entry bar closes in direction; same stop / target prices,
        same $ risk; no confirmation (or already stopped) = 0 R.  Compare R per signal with the market fill.
    python -m backtest.candle_confirm_study    -> reports/candle_confirm_{filter,wait}.csv
"""
from __future__ import annotations

import warnings

import numpy as np
import pandas as pd

from backtest import all_pairs_verified as ap
from backtest import bot2_golive_check as gc
from backtest import fn_other_markets as fom
from backtest import tool_filters_study as tf
from backtest.session_open_ict_all import COST
from tools import zip_history as zh

warnings.filterwarnings("ignore")
FROM = tf.FROM
FVG_SYMS = ("BTCUSD", "ETHUSD", "XAUUSD")
FEATS = ("close_dir", "strong", "engulf", "pin", "inside", "doji", "big", "three")


def candles(h: pd.DataFrame) -> dict:
    o, hi, lo, c = (h[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    tr = np.maximum(hi - lo, np.maximum(abs(hi - np.r_[np.nan, c[:-1]]), abs(lo - np.r_[np.nan, c[:-1]])))
    atr = pd.Series(tr).rolling(14).mean().to_numpy()
    rng = np.where(hi - lo > 0, hi - lo, np.nan)
    body = c - o
    po, pc, ph, pl = (np.r_[np.nan, x[:-1]] for x in (o, c, hi, lo))
    up3 = (body > 0) & (np.r_[np.nan, body[:-1]] > 0) & (np.r_[np.nan, np.nan, body[:-2]] > 0)
    dn3 = (body < 0) & (np.r_[np.nan, body[:-1]] < 0) & (np.r_[np.nan, np.nan, body[:-2]] < 0)
    bull_fvg = lo > np.r_[np.nan, np.nan, hi[:-2]]
    bear_fvg = hi < np.r_[np.nan, np.nan, lo[:-2]]
    win = lambda x: pd.Series(x.astype(float)).rolling(5, min_periods=1).max().to_numpy() > 0
    return dict(o=o, h=hi, l=lo, c=c, atr=atr, rng=rng, body=body, po=po, pc=pc, ph=ph, pl=pl, up3=up3, dn3=dn3,
                fvg_b=win(bull_fvg), fvg_s=win(bear_fvg), time=h["time"].values)


def feat(C: dict, s: int, d: float) -> dict:
    o, hi, lo, c, body, rng = C["o"][s], C["h"][s], C["l"][s], C["c"][s], C["body"][s], C["rng"][s]
    pos = (c - lo) / rng if rng == rng else np.nan
    upper, lower = hi - max(o, c), min(o, c) - lo
    ab = abs(body)
    pbody = C["pc"][s] - C["po"][s]
    return {
        "close_dir": d * body > 0,
        "strong": (pos >= 0.7) if d > 0 else (pos <= 0.3),
        "engulf": d * body > 0 and ab > abs(pbody) and max(o, c) >= max(C["po"][s], C["pc"][s]) and min(o, c) <= min(C["po"][s], C["pc"][s]),
        "pin": (lower >= 2 * ab and pos >= 0.67) if d > 0 else (upper >= 2 * ab and pos <= 0.33),
        "inside": hi <= C["ph"][s] and lo >= C["pl"][s],
        "doji": rng == rng and ab < 0.1 * rng,
        "big": ab > C["atr"][s] if C["atr"][s] == C["atr"][s] else False,
        "three": bool(C["up3"][s]) if d > 0 else bool(C["dn3"][s]),
    }


def bot1():
    tf.tw.SYMS = ("BTCUSD", "ETHUSD", "XAUUSD", "NDX100")
    B = tf.bot1()
    B = B[B.entry >= FROM - pd.Timedelta(days=5)]
    out = []
    for s, g in B.groupby("sym"):
        h = zh.resample(zh.load_m1(s), "1h").reset_index(drop=True)
        C = candles(h)
        idx = pd.Index(pd.to_datetime(h.time, utc=True))
        k = idx.get_indexer(g.entry)
        g = g[k > 2].assign(k=k[k > 2])
        if s in FVG_SYMS:
            ok = np.where(g.dir > 0, C["fvg_b"][g.k - 1], C["fvg_s"][g.k - 1])
            g = g[ok]
        out.append((s, "H1", g.assign(bars=s + "_H1"), C))
    return out


def bot2():
    out = []
    for nm, (sym, tfr, rule, sl, tp) in gc.COMP.items():
        d = gc.data(sym, tfr).reset_index(drop=True)
        t = gc.trades(d, tfr, rule, sl, tp, ap.COST.get(sym, fom.COST.get(sym)))
        C = candles(d)
        idx = pd.Index(pd.to_datetime(d.time, utc=True))
        k = idx.get_indexer(t.entry)
        t = t[(k > 2)].assign(k=k[k > 2])
        t["ep"] = C["o"][t.k]
        t["risk"] = t.risk_frac_px * t.ep
        t["xp"] = t.ep + t.dir * (t.R + t.cost_R) * t.risk
        out.append((sym, tfr, t.assign(sym=sym, comp=nm), C))
    return out


def tstat(x):
    x = np.asarray(x, float)
    return x.mean() / x.std(ddof=1) * np.sqrt(len(x)) if len(x) > 2 and x.std() > 0 else np.nan


def main():
    parts = [("Bot1", x) for x in bot1()] + [("Bot2", x) for x in bot2()]
    rows, waits = [], []
    for book, (sym, tfr, g, C) in parts:
        g = g[g.entry >= FROM]
        cf = COST[sym]
        for r in g.itertuples():
            s, d = r.k - 1, r.dir
            R = d * (r.xp - r.ep) / r.risk - cf * r.ep / r.risk
            rows.append({"book": book, "sym": sym, "tf": tfr, "entry": r.entry, "R": R, **feat(C, s, d)})
            # WAIT1: entry bar must close in direction and the trade must still be open at the next bar's open
            k = r.k
            nxt = pd.Timestamp(C["time"][k + 1], tz="UTC") if k + 1 < len(C["time"]) else None
            stop = r.ep - d * r.risk
            conf = d * (C["c"][k] - C["o"][k]) > 0
            alive = nxt is not None and pd.Timestamp(r.exit) > nxt
            w = 0.0
            if conf and alive:
                e1 = C["o"][k + 1]
                nr = d * (e1 - stop)
                if nr >= 0.2 * r.risk:
                    w = d * (r.xp - e1) / nr - cf * e1 / nr
            waits.append({"book": book, "sym": sym, "entry": r.entry, "base": R, "wait1": w, "filled": conf and alive})
    A = pd.DataFrame(rows).sort_values("entry").reset_index(drop=True)
    W = pd.DataFrame(waits).sort_values("entry").reset_index(drop=True)
    yrs = (A.entry.max() - FROM).days / 365.25
    rng = np.random.default_rng(7)
    res = []
    for book in ("Bot1", "Bot2", "ALL"):
        B = A if book == "ALL" else A[A.book == book]
        B = B.reset_index(drop=True)
        cut = B.entry.iloc[int(len(B) * 0.6)]
        for f in FEATS:
            for keep_when in (True, False):
                kept, skip = B[B[f] == keep_when], B[B[f] != keep_when]
                if len(skip) < 30 or len(kept) < 30:
                    continue
                a, b = skip[skip.entry < cut].R, skip[skip.entry >= cut].R
                rnd = np.array([B.R.values[rng.choice(len(B), len(kept), replace=False)].mean() for _ in range(999)])
                res.append({"book": book, "rule": f"take only if {f}" if keep_when else f"skip if {f}", "kept": len(kept),
                            "kept %": round(100 * len(kept) / len(B), 1), "all R": round(B.R.mean(), 3),
                            "kept R": round(kept.R.mean(), 3), "skipped R": round(skip.R.mean(), 3),
                            "skipped first60": round(a.mean(), 3), "skipped last40": round(b.mean(), 3), "skipped t40": round(tstat(b), 2),
                            "beats random %": round(100 * (kept.R.mean() > rnd).mean(), 1),
                            "$R/yr change": round(-skip.R.sum() / yrs, 1),
                            "PASS": bool(a.mean() < 0 and b.mean() < 0 and tstat(b) <= -2 and (kept.R.mean() > rnd).mean() >= 0.95)})
    R = pd.DataFrame(res)
    R.to_csv("reports/candle_confirm_filter.csv", index=False)
    W["half"] = np.where(W.entry < W.entry.iloc[int(len(W) * 0.6)], "first60", "last40")
    wg = W.groupby(["book", "sym"]).agg(n=("base", "size"), fill=("filled", "mean"), base=("base", "mean"), wait1=("wait1", "mean"))
    for h in ("first60", "last40"):
        sub = W[W.half == h].groupby(["book", "sym"])
        wg[f"base {h}"], wg[f"wait1 {h}"] = sub.base.mean(), sub.wait1.mean()
    wg = wg.round(3)
    wg.reset_index().to_csv("reports/candle_confirm_wait.csv", index=False)
    with pd.option_context("display.width", 250, "display.max_columns", 30, "display.max_rows", 200):
        print(A.groupby(["book", "sym"]).R.agg(["count", "mean"]).round(3).to_string())
        print("\nFILTER  (PASS:", int(R.PASS.sum()), "of", len(R), ")")
        print(R.to_string(index=False))
        print("\nWAIT ONE CANDLE")
        print(wg.to_string())
        print(W.groupby("book")[["base", "wait1"]].mean().round(3).to_string())


if __name__ == "__main__":
    main()
