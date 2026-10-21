"""
The FundedNext stocks, indices and commodities outside the live set (owner 2026-10-22: "stocks, indices, commodities we need to
check") -- the same swing tests the five live markets got in all_pairs_verified, on long history.

    python -m tools.fetch_yahoo_fn_d1                 (data/fn_d1, once)
    python -m backtest.fn_other_markets               (resumable: reports/fn_other_markets/<sym>_<tf>.csv)
    python -m backtest.fn_other_markets --report

Data   D1  Yahoo daily (indices from 1962-2007, stocks from listing, commodities futures from 2000)
       H4  Dukascopy H1 -> H4 for the indices / oil / silver Dukascopy has (2011-2013 on)
Costs  FundedNext median M5 spread (VPS MT5, 2026-10-22) x 1.5 as a fraction of price, plus an assumed commission
       (stocks 0.02 %, commodities 0.01 %, indices 0); the 2x-cost column covers the guess.
Tests  grid    strategy_round7.rules (~42 rules) x stops 1 / 1.5 / 2 / 3 x targets 1-8 ATR
       setups  pullback_strict, range_mid_bb, range_mid_dc
Judge  ROBUST = first 60 % > 0, unseen 40 % > 0 with t >= 2, unseen > 0 at 2x costs (same as all_pairs_verified)
       CLUSTER = a rule ROBUST on >= 1/3 of its exits (one lucky exit is not enough)
       drift   = "buy every 10th bar, stop 2 / target 4 ATR" on the unseen part: a buy rule has to beat this, because indices
                 and (survivor-picked) stocks went up -- a buy rule there can look good with no skill at all
Read-only.
"""
from __future__ import annotations

import sys
import warnings
from pathlib import Path

import numpy as np
import pandas as pd

from backtest import all_pairs_verified as ap
from backtest import bot2_validation as b2
from backtest import grand_sweep as gs
from backtest import strategy_round5 as r5
from backtest.btc_strategies import base_atr

warnings.filterwarnings("ignore")
ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "reports" / "fn_other_markets"
# FundedNext median spread / price (2026-10-22)
SPREAD = {"XAGUSD": (0.06, 57.9), "XPTUSD": (8.35, 1626.6), "USOUSD": (0.07, 98.5), "UKOUSD": (0.073, 110.8),
          "SPX500": (0.58, 7761), "US30": (2.4, 52834), "US2000": (0.8, 2796), "GER30": (2.0, 25600), "UK100": (1.83, 10731),
          "FRA40": (2.0, 7895), "EUSTX50": (3.3, 6192), "JP225": (18.0, 64889), "HK50": (7.63, 23599), "AUS200": (3.03, 8821),
          "SWI20": (5.8, 14517), "NTH25": (0.955, 1138.7),
          "AAPL": (0.03, 344.2), "ADS": (0.07, 160.7), "AMD": (0.04, 552.6), "AMZN": (0.03, 263.0), "BABA": (0.03, 104.4),
          "BAYN": (0.03, 44.6), "BMW": (0.04, 57.0), "GOOG": (0.03, 331.5), "INTC": (0.02, 93.0), "KO": (0.03, 92.8),
          "MBG": (0.03, 41.1), "MC": (0.07, 388.6), "META": (0.06, 699.0), "MSFT": (0.03, 533.0), "NFLX": (0.03, 65.1),
          "NKE": (0.03, 37.6), "NVDA": (0.02, 222.1), "TSLA": (0.04, 385.2), "VOW3": (0.04, 69.3)}
KIND = {s: ("commodity" if s in ("XAGUSD", "XPTUSD", "USOUSD", "UKOUSD") else
            "index" if s in ("SPX500", "US30", "US2000", "GER30", "UK100", "FRA40", "EUSTX50", "JP225", "HK50", "AUS200",
                             "SWI20", "NTH25") else "stock") for s in SPREAD}
COMM = {"commodity": 0.0001, "index": 0.0, "stock": 0.0002}
COST = {s: 1.5 * sp / px + COMM[KIND[s]] for s, (sp, px) in SPREAD.items()}
DUKA = {"SPX500": "SP500", "US30": "US30", "GER30": "DAX40", "UK100": "UK100", "FRA40": "FRA40", "EUSTX50": "EU50",
        "JP225": "JPN225", "HK50": "HK50", "AUS200": "AUS200", "XAGUSD": "XAGUSD", "USOUSD": "XTIUSD", "UKOUSD": "XBRUSD"}


def data(sym: str, tf: str) -> pd.DataFrame:
    if tf == "D1":
        d = pd.read_csv(ROOT / "data" / "fn_d1" / f"{sym}.csv", parse_dates=["time"])
    else:
        d = b2.h4_from_h1(f"{DUKA[sym]}.vx")
    d = d.sort_values("time").drop_duplicates("time").reset_index(drop=True)
    d["spr"] = COST[sym] * d.close / 1.5
    d["tick_volume"] = 1.0
    return d


def drift(df: pd.DataFrame, tf: str, cut, cf: float) -> float:
    p = df if tf == "D1" else max(ap.fr.segments(df), key=len)
    p = p.reset_index(drop=True)
    h, l, c = (p[k].to_numpy(float) for k in ("high", "low", "close"))
    A = base_atr(h, l, c, 14)
    buy = np.zeros(len(c), bool)
    buy[60::10] = True
    s = r5._put(r5._sig(len(c)), buy, np.zeros(len(c), bool), c - 2 * A, c + 2 * A, c + 4 * A, c - 4 * A)
    t = r5.simulate_piece(p, dict(s, hold=ap.HOLD[tf]), dict(cost_frac=cf, swap_long=0.0, swap_short=0.0))
    t = t[t.entry >= cut]
    return round(float(t.R.mean()), 4) if len(t) else np.nan


def run_one(sym: str, tf: str) -> Path:
    path = OUT / f"{sym}_{tf}.csv"
    if path.exists():
        return path
    df = data(sym, tf)
    cf = COST[sym]
    cut, yrs = gs.split_at(df), (df.time.iloc[-1] - df.time.iloc[0]).days / 365.25
    res = {**ap.fam_grid(df, tf, cf), **ap.fam_setups(df, tf, cf)}
    base = drift(df, tf, cut, cf)
    rows = []
    for name, t in res.items():
        s = ap.summarise(t, cut, yrs)
        if not s:
            continue
        b = t[t.entry >= cut]
        s["unseen buy R"] = round(float(b[b.dir > 0].R.mean()), 4) if (b.dir > 0).sum() >= 5 else np.nan
        s["unseen sell R"] = round(float(b[b.dir < 0].R.mean()), 4) if (b.dir < 0).sum() >= 5 else np.nan
        rows.append({"sym": sym, "kind": KIND[sym], "tf": tf, "method": name, **s, "drift R": base,
                     "from": f"{df.time.iloc[0]:%Y}", "unseen from": f"{cut:%Y-%m}"})
    OUT.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).to_csv(path, index=False)
    return path


def report() -> int:
    P = pd.concat([pd.read_csv(f) for f in sorted(OUT.glob("*.csv"))], ignore_index=True)
    P["rule"] = P.method.str.split(" ").str[0]
    P["ROBUST"] = (P["first60 R"] > 0) & (P["unseen R"] > 0) & (P["unseen t"] >= 2) & (P["2x cost unseen R"] > 0)
    # a rule's edge over plain drift: on the unseen part, buys must beat "buy anything" and sells must make money
    P["beats drift"] = P.ROBUST & ((P["unseen buy R"].fillna(-9) > P["drift R"] + 0.05) | (P["unseen sell R"].fillna(-9) > 0.05))
    g = P.groupby(["sym", "kind", "tf", "rule"])
    C = g.agg(exits=("ROBUST", "size"), robust=("ROBUST", "sum"), beats=("beats drift", "sum"),
              med_unseen=("unseen R", "median"), med_buy=("unseen buy R", "median"), med_sell=("unseen sell R", "median"),
              drift=("drift R", "first"), tr_yr=("trades/yr", "median")).reset_index()
    C["CLUSTER"] = (C.robust >= C.exits / 3) & (C.med_unseen > 0)
    C["REAL"] = C.CLUSTER & (C.beats >= C.exits / 3)
    M = P.groupby(["sym", "kind", "tf"]).agg(variants=("ROBUST", "size"), robust=("ROBUST", "sum"),
                                             unseen_pos=("unseen R", lambda x: round(100 * float((x > 0).mean()))),
                                             drift=("drift R", "first"), since=("from", "first")).reset_index()
    M = M.merge(C.groupby(["sym", "tf"]).agg(clusters=("CLUSTER", "sum"), real=("REAL", "sum")).reset_index(), on=["sym", "tf"])
    M["robust %"] = (100 * M.robust / M.variants).round(1)
    with pd.option_context("display.width", 250, "display.max_columns", 30, "display.max_rows", 500):
        print("per market (chance alone gives ~2-3 % robust variants):")
        print(M.sort_values(["kind", "tf", "sym"]).to_string(index=False))
        print("\nclusters that also beat drift (REAL):")
        R = C[C.REAL].sort_values(["kind", "sym", "tf", "med_unseen"], ascending=[True, True, True, False])
        print(R.to_string(index=False) if len(R) else "none")
        print("\nclusters that only match drift (buy rules riding the up-trend):")
        D = C[C.CLUSTER & ~C.REAL]
        print(D.groupby(["kind", "tf"]).size().to_string() if len(D) else "none")
    P.to_csv(ROOT / "reports" / "fn_other_markets_all.csv", index=False)
    C.to_csv(ROOT / "reports" / "fn_other_markets_clusters.csv", index=False)
    return 0


def main() -> int:
    if "--report" in sys.argv:
        return report()
    jobs = [(s, "D1") for s in SPREAD] + [(s, "H4") for s in DUKA]
    only = [a for a in sys.argv[1:] if not a.startswith("-")]
    for s, tf in jobs:
        if only and s not in only:
            continue
        run_one(s, tf)
        print(f"{s} {tf} done", flush=True)
    return report()


if __name__ == "__main__":
    sys.exit(main())
