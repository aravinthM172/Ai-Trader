"""
Read the ATAS "Footprint CSV Export" files (tools/atas_footprint_export) into the same 5-min footprint bars that
tools.build_footprint makes from Binance, so backtest.footprint_study rules can run on ES / NQ.
    python -m tools.atas_footprint_import ES 0.25        (instrument prefix, tick size)
Reads %USERPROFILE%/Documents/ATAS_footprint_export/<prefix>*_bars.csv + _levels.csv, de-duplicates by bar time,
writes data/footprint/<prefix>/atas.pkl.  ATAS times are taken as UTC (check one bar against the chart once).
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from tools.build_footprint import RATIO, longest_run

SRC = Path.home() / "Documents" / "ATAS_footprint_export"


def main(prefix: str, tick: float) -> None:
    bars = pd.concat([pd.read_csv(f, parse_dates=["time_utc"]) for f in sorted(SRC.glob(f"{prefix}*_bars.csv"))])
    lv = pd.concat([pd.read_csv(f, parse_dates=["time_utc"]) for f in sorted(SRC.glob(f"{prefix}*_levels.csv"))])
    bars = bars.drop_duplicates("time_utc", keep="last").set_index("time_utc").sort_index()
    lv = lv.drop_duplicates(["time_utc", "price"], keep="last")
    big = 0                                                  # no per-print sizes in a footprint export
    rows = []
    for t, b in lv.groupby("time_utc"):
        b = b.sort_values("price")
        idx = np.round((b.price.to_numpy() - b.price.min()) / tick).astype(int)
        n = idx.max() + 1
        bq, sq = np.zeros(n), np.zeros(n)
        bq[idx], sq[idx] = b.buy.to_numpy(), b.sell.to_numpy()
        bi, si = np.zeros(n, bool), np.zeros(n, bool)
        if n >= 2:
            bi[1:] = (bq[1:] >= RATIO * np.maximum(sq[:-1], 1e-12)) & (bq[1:] > 0)
            si[:-1] = (sq[:-1] >= RATIO * np.maximum(bq[1:], 1e-12)) & (sq[:-1] > 0)
        kb, eb = longest_run(bi)
        ks, es = longest_run(si)
        lo = b.price.min()
        tot = bq + sq
        rows.append((t, kb, lo + (eb - kb + 1) * tick if kb else np.nan, ks, lo + es * tick + tick if ks else np.nan,
                     sq[:2].sum(), bq[:2].sum(), bq[-2:].sum(), sq[-2:].sum(), tot.sum() / n, lo + tot.argmax() * tick))
    F = pd.DataFrame(rows, columns=["bar", "stk_buy", "stk_buy_lo", "stk_sell", "stk_sell_hi", "low_sell", "low_buy",
                                    "high_buy", "high_sell", "lvl_avg", "poc"]).set_index("bar")
    out = bars.rename(columns={"volume": "vol"})[["open", "high", "low", "close", "vol", "buy", "delta", "trades"]]
    out["big_buy"] = out["big_sell"] = big
    out = out.join(F)
    out.index = out.index.tz_localize("UTC") if out.index.tz is None else out.index
    dst = Path("data/footprint") / prefix
    dst.mkdir(parents=True, exist_ok=True)
    out.to_pickle(dst / "atas.pkl")
    print(prefix, len(out), "bars", out.index[0], "->", out.index[-1])


if __name__ == "__main__":
    main(sys.argv[1], float(sys.argv[2]))
