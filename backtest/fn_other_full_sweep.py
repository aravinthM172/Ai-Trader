"""
Full sweep on the FundedNext indices / commodities outside the live set (owner 2026-10-22: "complete sweep, all strategies A to Z,
all indicators, don't leave anything" for UK100 FRA40 EU50 JP225 HK50 US30 US2000 silver oil platinum, + GER40 and SPX500).

fn_other_markets ran only grid + setups on D1 / H4.  This adds H1 and every family all_pairs_verified ran on the five live
markets, plus the indicator pack from the web scrape (backtest/web_indicator_pack.py, family "webpack").

    python -m backtest.fn_other_full_sweep            (resumable: reports/fn_other_full_sweep/<sym>_<tf>_<fam>.csv)
    python -m backtest.fn_other_full_sweep --report

Data   H1 / H4  Dukascopy H1 (2011-2013 on); D1 Yahoo long history (data/fn_d1).  No minute data -> no scalping.
Costs  fn_other_markets.COST (FundedNext M5 spread x 1.5 + assumed commission).  No swap.
Judge  same as all_pairs_verified: ROBUST = first 60 % > 0, unseen 40 % > 0 with t >= 2, unseen > 0 at 2x costs;
       CLUSTER = rule ROBUST on >= 1/3 of its exits; buy rules must beat the drift baseline (fn_other_markets.drift).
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
from backtest import fn_other_markets as fom
from backtest import full_reassessment as fr
from backtest import grand_sweep as gs

warnings.filterwarnings("ignore")
ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "reports" / "fn_other_full_sweep"
SYMS = ["UK100", "FRA40", "EUSTX50", "JP225", "HK50", "US30", "US2000", "XAGUSD", "USOUSD", "UKOUSD", "XPTUSD",
        "GER30", "SPX500"]
LIVE = ["BTCUSD", "ETHUSD", "XAUUSD", "USDJPY", "NDX100"]          # already had every old family in all_pairs_verified
PLAN = {"M5": ["grid", "setups", "cheatsheet", "smc", "raremain", "internet", "litefinance", "webpack", "paper", "smt"],
        "M15": ["grid", "setups", "cheatsheet", "smc", "raremain", "internet", "webpack", "paper", "smt"],
        "H1": ["grid", "setups", "cheatsheet", "raremain", "internet", "litefinance", "webpack", "paper", "smt", "hourdrift"],
        "H4": ["grid", "setups", "cheatsheet", "raremain", "litefinance", "webpack", "paper", "smt"],
        "D1": ["grid", "setups", "litefinance", "webpack", "paper", "smt"]}
NEW_ONLY = ["webpack", "paper", "smt"]                              # what the live markets still need


def cost(sym: str) -> float:
    return ap.COST.get(sym, fom.COST.get(sym))


def data(sym: str, tf: str) -> pd.DataFrame | None:
    if sym in LIVE:
        return ap.data(sym, tf)
    if tf in ("M5", "M15"):
        from tools import zip_history as zh
        try:
            m1 = zh.load_m1(sym)
        except Exception:
            return None
        if m1 is None or len(m1) < 10000 or m1.time.iloc[-1] < pd.Timestamp.now("UTC") - pd.Timedelta(days=60):
            return None                                   # e.g. HistData EU50 stops in 2019
        m1 = m1[m1.time >= m1.time.iloc[-1] - pd.Timedelta(days=365 * ap.SCALP_YEARS[tf])]
        d = zh.resample(m1, ap.RULE[tf])
        d["spr"] = cost(sym) * d.close / 1.5
        d["tick_volume"] = 1.0
        return d.reset_index(drop=True)
    if tf == "D1":
        return fom.data(sym, "D1")
    if sym not in fom.DUKA:
        return None
    if tf == "H4":
        return fom.data(sym, "H4")
    d = fr._dense_from(fr._read(ROOT / "data" / "dukascopy_H1" / f"{fom.DUKA[sym]}.vx.csv"))
    d = d.sort_values("time").drop_duplicates("time").reset_index(drop=True)
    d["spr"] = fom.COST[sym] * d.close / 1.5
    d["tick_volume"] = 1.0
    return d


def partner(sym: str, tf: str) -> pd.DataFrame | None:
    from backtest import paper_pack as pp
    if sym not in pp.PARTNER:
        return None
    if tf == "D1" and sym == "SPX500":                     # long daily history on both sides (Nasdaq 100 from 1985)
        return b2.yahoo("_NDX")
    return data(pp.PARTNER[sym], tf)


def families(sym: str) -> dict:
    from backtest import paper_pack as pp
    from backtest import web_indicator_pack as wp
    fams = dict(ap.FAMS)
    fams["webpack"] = wp.fam_webpack
    fams["paper"] = lambda df, tf, cf: pp.fam_paper(df, tf, cf, sym)
    fams["smt"] = lambda df, tf, cf: pp.fam_smt(df, tf, cf, sym, partner(sym, tf))
    return fams


def run_one(sym: str, tf: str, fam: str) -> None:
    path = OUT / f"{sym}_{tf}_{fam}.csv"
    if path.exists():
        return
    fams = families(sym)
    df = data(sym, tf)
    if df is None or len(df) < 500:
        return
    cf = cost(sym)
    if fam == "hourdrift":
        rows = ap.hourdrift(df, cf)
    else:
        cut, years = gs.split_at(df), (df.time.iloc[-1] - df.time.iloc[0]).days / 365.25
        base = fom.drift(df, tf, cut, cf) if tf in ("H4", "D1") else np.nan
        rows = []
        try:
            res = fams[fam](df, tf, cf)
        except Exception as e:                                    # one family failing must not stop the sweep
            print(f"{sym} {tf} {fam}: FAILED {type(e).__name__}: {e}", flush=True)
            return
        for name, t in res.items():
            s = ap.summarise(t, cut, years)
            if not s:
                continue
            b = t[t.entry >= cut]
            s["unseen buy R"] = round(float(b[b.dir > 0].R.mean()), 4) if (b.dir > 0).sum() >= 5 else np.nan
            s["unseen sell R"] = round(float(b[b.dir < 0].R.mean()), 4) if (b.dir < 0).sum() >= 5 else np.nan
            rows.append({"method": name, **s, "drift R": base, "from": f"{df.time.iloc[0]:%Y}", "unseen from": f"{cut:%Y-%m}"})
    OUT.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows).assign(symbol=sym, tf=tf, family=fam).to_csv(path, index=False)
    print(f"{sym} {tf} {fam}: {len(rows)} variants", flush=True)


def report() -> None:
    C = pd.concat([pd.read_csv(p) for p in sorted(OUT.glob("*.csv")) if p.stat().st_size > 50], ignore_index=True)
    C.to_csv(ROOT / "reports" / "fn_other_full_sweep_all.csv", index=False)
    v = C[C.family != "hourdrift"].copy()
    v["ROBUST"] = (v["first60 R"] > 0) & (v["unseen R"] > 0) & (v["unseen t"] >= 2) & (v["2x cost unseen R"] > 0)
    v["rule"] = v.method.str.replace(r"\s+sl[\d.]+\s+tp[\d.]+$", "", regex=True)
    print(f"{len(v)} variants; ROBUST {int(v.ROBUST.sum())} ({100 * v.ROBUST.mean():.1f} %); "
          f"profitable unseen {100 * (v['unseen R'] > 0).mean():.1f} %")
    g = v.groupby(["symbol", "tf", "family", "rule"]).agg(n=("ROBUST", "size"), robust=("ROBUST", "sum"),
                                                         unseen=("unseen R", "median"), drift=("drift R", "first"),
                                                         tr_yr=("trades/yr", "median")).reset_index()
    cl = g[(g.robust >= np.ceil(g.n / 3)) & (g.robust >= 2)].sort_values(["robust", "unseen"], ascending=False)
    cl.to_csv(ROOT / "reports" / "fn_other_full_sweep_clusters.csv", index=False)
    with pd.option_context("display.width", 220, "display.max_rows", 200):
        print(cl.to_string(index=False))
    h = C[C.family == "hourdrift"]
    if len(h):
        hh = h[(h["first60 R"] > 1) & (h["unseen R"] > 1) & (h["unseen t"] >= 2)]
        print(f"\nhour drift beating cost in both halves: {len(hh)}")
        if len(hh):
            print(hh[["symbol", "method", "first60 R", "unseen R", "unseen t"]].to_string(index=False))


def main() -> int:
    if "--report" in sys.argv:
        report()
        return 0
    only = sys.argv[sys.argv.index("--fam") + 1].split(",") if "--fam" in sys.argv else None
    tfs = sys.argv[sys.argv.index("--tf") + 1].split(",") if "--tf" in sys.argv else ["D1", "H4", "H1", "M15", "M5"]
    for tf in tfs:
        for sym in SYMS + LIVE:
            for fam in PLAN[tf]:
                if sym in LIVE and fam not in NEW_ONLY:
                    continue
                if only is None or fam in only:
                    run_one(sym, tf, fam)
    report()
    return 0


if __name__ == "__main__":
    sys.exit(main())
