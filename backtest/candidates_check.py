"""
Full check of the six add-on candidates the owner picked 2026-10-22 (from the sweeps: SPX500 D1 MACD zero, SPX500 H4 61.8 %
pullback, NDX100 H1 MACD zero, ETH H4 inside bar, MSFT D1 RSI-2 dip, ADA H1 live rule).

    python -m backtest.candidates_check

Exits are the best ones the sweeps found (optimistic), so each one must ALSO pass, pre-set:
  1 since 2018 and since 2022 mean R > 0 on the data the bot would trade (ETH: weekdays only, as on FundedNext)
  2 an independent data source where one exists (Dukascopy vs Yahoo / HistData) mean R > 0
  3 random-entry benchmark: same number of entries, same direction mix and exits, 200 runs -> rule beats >= 95 %
  4 MSFT only: the same rule on the other FN stocks (survivor bias check) -- median stock > 0
  5 FundedNext 15K challenge with both bots at today's live settings: more $/yr, fail % not higher
Read-only.
"""
from __future__ import annotations

import sys
import warnings

import numpy as np
import pandas as pd

from backtest import all_pairs_verified as ap
from backtest import book_test as bt
from backtest import bot2_golive_check as gc
from backtest import bot2_validation as b2
from backtest import fn_other_markets as fom
from backtest import full_reassessment as fr
from backtest import next_account_sim as nas
from tools import zip_history as zh

warnings.filterwarnings("ignore")
b2.HOLD["H1"] = 96
FROM, RECENT = pd.Timestamp("2018-01-01", tz="UTC"), pd.Timestamp("2022-01-01", tz="UTC")
ROOT = ap.ROOT


def duka(name: str, tf: str, sym_cost: str) -> pd.DataFrame:
    d = fr._dense_from(fr._read(ROOT / "data" / "dukascopy_H1" / f"{name}.vx.csv"))
    if tf == "H4":
        d = b2.h4_from_h1(f"{name}.vx")
    elif tf == "D1":
        d = zh.resample(pd.concat(fr.segments(d), ignore_index=True), "1D")
    cf = ap.COST.get(sym_cost, fom.COST.get(sym_cost))
    return d.assign(spr=cf * d.close / 1.5, tick_volume=1.0)


def eth_h4_weekdays() -> pd.DataFrame:
    m1 = zh.load_m1("ETHUSD")
    d = zh.resample(m1[m1.time.dt.dayofweek < 5], "4h")
    return d.assign(spr=ap.COST["ETHUSD"] * d.close / 1.5, tick_volume=1.0)


def ada_h1() -> pd.DataFrame:
    d = fr._dense_from(fr._read(ROOT / "data" / "fn_extra" / "ADAUSD_H1.csv"))
    return d.assign(spr=0.0012 * d.close / 1.5, tick_volume=1.0)      # FN ADA ~0.12 % per trade (2026-10-14 sweep)


# name -> (sym, tf, rule, sl, tp, main data, independent data or None)
CAND = {
    "SPX_D1_macd": ("SPX500", "D1", "macd_zero_trend", 3.0, 6.0, lambda: fom.data("SPX500", "D1"), lambda: gc.spx_utc().assign(spr=fom.COST["SPX500"] * gc.spx_utc().close / 1.5, tick_volume=1.0)),
    "SPX_H4_fib": ("SPX500", "H4", "fib_618_pullback", 2.0, 4.0, lambda: fom.data("SPX500", "H4"), None),
    "NDX_H1_macd": ("NDX100", "H1", "macd_zero_trend", 1.0, 6.0, lambda: ap.data("NDX100", "H1"), lambda: duka("NAS100", "H1", "NDX100")),
    "ETH_H4_inside": ("ETHUSD", "H4", "inside_bar_breakout", 2.0, 4.0, eth_h4_weekdays, lambda: duka("ETHUSD", "H4", "ETHUSD")),
    "MSFT_D1_rsi2": ("MSFT", "D1", "rsi2_trend_dip", 3.0, 4.0, lambda: fom.data("MSFT", "D1"), None),
    "ADA_H1_live": ("ADAUSD", "H1", "live_momentum_rsi60", 2.0, 4.5, ada_h1, None),
}


def cost(sym):
    return ap.COST.get(sym, fom.COST.get(sym, 0.0012))


def stat(t, since=None):
    t = t if since is None else t[t.entry >= since]
    if len(t) < 8:
        return np.nan, len(t), np.nan
    return float(t.R.mean()), len(t), float(t.R.mean() / t.R.std() * np.sqrt(len(t)))


def random_pct(df, tf, rule, sl, tp, cf, real_mean, runs=200, seed=7):
    rng = np.random.default_rng(seed)
    beats = 0
    for k in range(runs):
        def ov(p, d):
            n = int((d != 0).sum())
            r = np.zeros(len(d), int)
            if n:
                idx = rng.choice(np.arange(60, len(d) - 1), size=min(n, len(d) - 61), replace=False)
                r[idx] = rng.choice(d[d != 0], size=len(idx))
            return r
        t = b2.run(df, tf, rule, sl, tp, cf, d_override=ov)
        t = t[pd.to_datetime(t.entry, utc=True) >= FROM] if len(t) else t
        if len(t) and real_mean > t.R.mean():
            beats += 1
    return 100 * beats / runs


def trades(df, tf, rule, sl, tp, cf):
    t = b2.run(df, tf, rule, sl, tp, cf)
    t["entry"], t["exit"] = pd.to_datetime(t.entry, utc=True), pd.to_datetime(t.exit, utc=True)
    return t


def main() -> int:
    rows, add = [], {}
    for name, (sym, tf, rule, sl, tp, main_d, ind_d) in CAND.items():
        df = main_d()
        cf = cost(sym)
        t = trades(df, tf, rule, sl, tp, cf)
        m18, n18, t18 = stat(t, FROM)
        m22, n22, _ = stat(t, RECENT)
        mall, nall, _ = stat(t)
        cut = t.entry.min() + (t.entry.max() - t.entry.min()) * 0.5
        first_half, _, _ = stat(t[t.entry < cut])
        ind = np.nan
        if ind_d is not None:
            ti = trades(ind_d(), tf, rule, sl, tp, cf)
            ind, _, _ = stat(ti, FROM)
        rnd = random_pct(df, tf, rule, sl, tp, cf, m18, runs=100 if tf == "H1" else 200)
        row = {"candidate": name, "since": f"{t.entry.min():%Y}", "all R": round(mall, 3), "1st half R": round(first_half, 3),
               "2018+ R": round(m18, 3), "2018+ t": round(t18, 2), "tr/yr": round(n18 / ((t.entry.max() - FROM).days / 365.25), 1),
               "2022+ R": round(m22, 3), "indep. source 2018+ R": None if np.isnan(ind) else round(ind, 3), "beats random %": rnd}
        if sym == "MSFT":
            other = []
            for s2 in [k for k, v in fom.KIND.items() if v == "stock" and k != "MSFT"]:
                try:
                    o2 = trades(fom.data(s2, "D1"), "D1", rule, sl, tp, fom.COST[s2])
                    other.append(stat(o2, FROM)[0])
                except Exception:
                    pass
            row["other FN stocks median R"] = round(float(np.nanmedian(other)), 3)
            row["other stocks > 0"] = f"{int(np.nansum(np.array(other) > 0))}/{len(other)}"
        rows.append(row)
        add[name] = t.assign(sym=sym)
        print(row, flush=True)
    with pd.option_context("display.width", 260, "display.max_columns", 30):
        print(pd.DataFrame(rows).to_string(index=False))

    # challenge sim: both bots at today's live settings + each candidate at Bot 2 risk 0.25 % (R-scaled, no lot rounding)
    B = 0.0035
    orig = nas.capped
    nas.capped = lambda t, crypto=1, **k: orig(t, crypto=2, **k)
    live = bt.live_trades()
    nas.capped = orig
    live = live.assign(R=live.R * live.sym.map({"BTCUSD": 0.003 / B, "ETHUSD": 0.003 / B}).fillna(1.0))
    gc.COMP["G_dc"] = ("XAUUSD", "D1", "donchian55_breakout", 1.0, 3.0)
    comps = {}
    for nm, (sym, tf, rule, sl, tp) in gc.COMP.items():
        t = gc.trades(gc.data(sym, tf), tf, rule, sl, tp, ap.COST.get(sym, fom.COST.get(sym))).assign(sym=sym)
        comps[nm] = gc.real_lots(t, sym, 0.0025, 0.005)
    comps["us_dip"] = gc.one_slot(pd.concat([comps.pop("N_rsi2"), comps.pop("S_rsi2")], ignore_index=True))
    two = {k: v.assign(R=v.R * 0.0025 / B) for k, v in comps.items()}
    res = [bt.evaluate(bt.book({"live": live, **two}, max_open=8), B, "both bots now")]
    for name, t in add.items():
        extra = {name: t.assign(R=t.R * 0.0025 / B)}
        res.append(bt.evaluate(bt.book({"live": live, **two, **extra}, max_open=8), B, f"+ {name}"))
    with pd.option_context("display.width", 260, "display.max_columns", 20):
        print(pd.DataFrame(res).to_string(index=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
