"""
CME futures trades (every trade with the aggressor side) from Databento -> the same 5-min footprint bars as
tools.build_footprint, so backtest.footprint_study runs on ES / NQ (owner 2026-10-24, $125 free credit).
    python -m tools.fetch_databento cost  ES NQ 2018-01-01 2026-10-23   (price check only, costs nothing)
    python -m tools.fetch_databento fetch ES NQ 2024-01-01 2026-10-23   (downloads; month by month, resumable)
Key: DATABENTO_API_KEY in the environment or in .env.  Dataset GLBX.MDP3, schema "trades", continuous front month
(ES.v.0 / NQ.v.0 = the most-traded contract each day).  side: "B" = buyer was the aggressor, "A" = seller, "N" = unknown.
Raw month files: data/databento/<ROOT>/<YYYY-MM>.dbn.zst ; bars: data/footprint/<ROOT>/<YYYY-MM>.pkl.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from tools.build_footprint import RATIO, longest_run

ROOT = Path(__file__).resolve().parents[1]
DATASET = "GLBX.MDP3"
TICK = {"ES": 0.25, "NQ": 0.25, "YM": 1.0, "GC": 0.1, "CL": 0.01, "RTY": 0.1}
BIG = {"ES": 50, "NQ": 20, "YM": 20, "GC": 20, "CL": 50, "RTY": 20}     # contracts per print = "large lot"


def key() -> str:
    k = os.environ.get("DATABENTO_API_KEY")
    if not k and (ROOT / ".env").exists():
        for line in (ROOT / ".env").read_text().splitlines():
            if line.startswith("DATABENTO_API_KEY="):
                k = line.split("=", 1)[1].strip().strip('"')
    if not k:
        sys.exit("DATABENTO_API_KEY not set (environment or .env)")
    return k


def client():
    import databento as db
    return db.Historical(key())


def cost(roots, a, b) -> None:
    c = client()
    tot = 0.0
    for r in roots:
        usd = c.metadata.get_cost(dataset=DATASET, schema="trades", symbols=[f"{r}.v.0"], stype_in="continuous",
                                  start=a, end=b)
        gb = c.metadata.get_billable_size(dataset=DATASET, schema="trades", symbols=[f"{r}.v.0"],
                                          stype_in="continuous", start=a, end=b) / 1e9
        print(f"{r}: {a} -> {b}  ${usd:,.2f}  ({gb:,.2f} GB)")
        tot += usd
    print(f"TOTAL ${tot:,.2f}")


def bars(t: pd.DataFrame, root: str) -> pd.DataFrame:
    tick = TICK[root]
    t = t[t["side"].isin(["A", "B"])].copy()
    t["size"] = t["size"].astype(float)                 # unsigned in DBN: keep delta = buy - sell signed
    t["bar"] = t.index.floor("5min")
    t["lvl"] = np.round(t["price"] / tick).astype(np.int64)
    buy = t["side"].eq("B")
    t["buyq"] = np.where(buy, t["size"], 0)
    t["sellq"] = np.where(buy, 0, t["size"])
    big = t["size"] >= BIG[root]
    t["bigb"] = np.where(big, t["buyq"], 0)
    t["bigs"] = np.where(big, t["sellq"], 0)
    out = t.groupby("bar").agg(open=("price", "first"), high=("price", "max"), low=("price", "min"),
                               close=("price", "last"), vol=("size", "sum"), buy=("buyq", "sum"),
                               trades=("size", "size"), big_buy=("bigb", "sum"), big_sell=("bigs", "sum"))
    out["delta"] = 2 * out["buy"] - out["vol"]
    L = t.groupby(["bar", "lvl"])[["buyq", "sellq"]].sum().reset_index()
    rows = []
    for bar, b in L.groupby("bar"):
        lv = b["lvl"].to_numpy()
        n = lv.max() - lv.min() + 1
        bq, sq = np.zeros(n), np.zeros(n)
        bq[lv - lv.min()] = b["buyq"].to_numpy()
        sq[lv - lv.min()] = b["sellq"].to_numpy()
        bi, si = np.zeros(n, bool), np.zeros(n, bool)
        if n >= 2:
            bi[1:] = (bq[1:] >= RATIO * np.maximum(sq[:-1], 1e-12)) & (bq[1:] > 0)
            si[:-1] = (sq[:-1] >= RATIO * np.maximum(bq[1:], 1e-12)) & (sq[:-1] > 0)
        kb, eb = longest_run(bi)
        ks, es = longest_run(si)
        lo = lv.min()
        tot = bq + sq
        rows.append((bar, kb, (lo + eb - kb + 1) * tick if kb else np.nan, ks, (lo + es + 1) * tick if ks else np.nan,
                     sq[:2].sum(), bq[:2].sum(), bq[-2:].sum(), sq[-2:].sum(), tot.sum() / n, (lo + tot.argmax()) * tick))
    F = pd.DataFrame(rows, columns=["bar", "stk_buy", "stk_buy_lo", "stk_sell", "stk_sell_hi", "low_sell", "low_buy",
                                    "high_buy", "high_sell", "lvl_avg", "poc"]).set_index("bar")
    return out.join(F)


def fetch(roots, a, b) -> None:
    c = client()
    for r in roots:
        for p in pd.period_range(a, b, freq="M")[::-1]:                 # newest first
            dst = ROOT / "data" / "footprint" / r / f"{p}.pkl"
            if dst.exists():
                continue
            raw = ROOT / "data" / "databento" / r / f"{p}.dbn.zst"
            raw.parent.mkdir(parents=True, exist_ok=True)
            s = max(pd.Timestamp(a), p.start_time).strftime("%Y-%m-%d")
            e = min(pd.Timestamp(b), p.end_time + pd.Timedelta(days=1)).strftime("%Y-%m-%d")
            if not raw.exists():
                c.timeseries.get_range(dataset=DATASET, schema="trades", symbols=[f"{r}.v.0"], stype_in="continuous",
                                       start=s, end=e, path=str(raw))
            import databento as db
            t = db.DBNStore.from_file(str(raw)).to_df()
            if t.empty:
                print(r, p, "no trades", flush=True)
                continue
            dst.parent.mkdir(parents=True, exist_ok=True)
            bars(t, r).to_pickle(dst)
            print(r, p, len(t), "trades", flush=True)


if __name__ == "__main__":
    mode, *rest = sys.argv[1:]
    roots, (a, b) = rest[:-2], rest[-2:]
    (cost if mode == "cost" else fetch)(roots, a, b)
