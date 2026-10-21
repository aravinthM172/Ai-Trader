"""
Bot 2 go-live checks (owner 2026-10-22: "add SPX500", then "do" = build Bot 2).  Three things the earlier validation did not
cover, all about how the bot will really trade on FundedNext:

    python -m backtest.bot2_golive_check

  1 SPX500 RSI-2 dip on the bars the bot will see: Dukascopy SP500 H1 -> UTC days (24 h CFD session), against Yahoo cash days
  2 ETH D1 rules without weekend bars: FundedNext crypto does not trade Saturday / Sunday (weekend move = Monday gap)
  3 the FundedNext 2-step challenge at REAL lot sizes: min lot 0.01, today's price level and $ per point (VPS MT5 2026-10-22);
    a trade whose min lot risks more than the cap is skipped, a bigger one is rounded down to the lot step
    -- Bot 1 (live) + Bot 2 (6 components, NDX / SPX share one slot), several risk / cap settings
Read-only.
"""
from __future__ import annotations

import sys
import warnings

import numpy as np
import pandas as pd

from backtest import all_pairs_verified as ap
from backtest import bot2_validation as b2
from backtest import book_test as bt
from backtest import fn_other_markets as fom
from backtest import full_reassessment as fr
from backtest import strategy_round5 as r5
from backtest.btc_strategies import base_atr
from tools import zip_history as zh

warnings.filterwarnings("ignore")
FROM = pd.Timestamp("2018-01-01", tz="UTC")
COMP = {"G_pb": ("XAUUSD", "H4", "ema20_pullback", 1.0, 6.0), "G_macd": ("XAUUSD", "H4", "macd_zero_trend", 2.0, 6.0),
        "G_dc": ("XAUUSD", "D1", "donchian55_breakout", 1.5, 4.0), "N_rsi2": ("NDX100", "D1", "rsi2_trend_dip", 2.0, 4.0),
        "S_rsi2": ("SPX500", "D1", "rsi2_trend_dip", 2.0, 4.0), "E_rr": ("ETHUSD", "D1", "rr_trend", None, 3.0)}
# E_200 (ETH D1 SMA200 cross) is checked in 2) only: without weekend bars it fell to +0.17R t 0.7 (n 24) -> dropped
E200 = ("ETHUSD", "D1", "price_sma200_cross", 2.0, 3.0)
SLOT = {"N_rsi2": "us_dip", "S_rsi2": "us_dip"}           # one US-index dip trade at a time
# $ per 1.0 price move per 1.0 lot, and today's price (VPS MT5 2026-10-22)
USD_PER_UNIT = {"XAUUSD": 100.0, "NDX100": 10.0, "SPX500": 10.0, "ETHUSD": 1.0}
PRICE_NOW = {"XAUUSD": 4136.0, "NDX100": 29796.0, "SPX500": 7761.0, "ETHUSD": 2493.0}
LOT_MIN = 0.01
EQUITY = 15000.0


def utc_days(h1: pd.DataFrame) -> pd.DataFrame:
    return zh.resample(h1, "1D")


def spx_utc() -> pd.DataFrame:
    h1 = fr._dense_from(fr._read(ap.ROOT / "data" / "dukascopy_H1" / "SP500.vx.csv"))
    return utc_days(pd.concat(fr.segments(h1), ignore_index=True))


def eth_weekdays() -> pd.DataFrame:
    m1 = zh.load_m1("ETHUSD")
    m1 = m1[m1.time.dt.dayofweek < 5]
    return zh.resample(m1, "1D")


def data(sym: str, tf: str) -> pd.DataFrame:
    if sym == "SPX500":
        d = spx_utc()
    elif sym == "ETHUSD" and tf == "D1":
        d = eth_weekdays()
    else:
        return ap.data(sym, tf)
    d["spr"] = ap.COST.get(sym, fom.COST.get(sym, 0.0)) * d.close / 1.5
    d["tick_volume"] = 1.0
    return d


def trades(df: pd.DataFrame, tf: str, rule: str, sl, tp, cf: float) -> pd.DataFrame:
    """Same trade loop as bot2_validation.run, plus entry price and risk distance (for lot sizing)."""
    out = []
    for p in ([df] if tf == "D1" else [p for p in fr.segments(df) if len(p) > 300]):
        p = p.reset_index(drop=True)
        d, stop, tgt = b2.signals(p, tf, rule, sl, tp)
        o, h, l, c = (p[k].to_numpy(float) for k in ("open", "high", "low", "close"))
        s = r5._sig(len(p))
        ok = d != 0
        s["d"][ok], s["stop"][ok], s["tgt"][ok] = d[ok], stop[ok], tgt[ok]
        ei, xi, dd, ep, xp, rk, why = r5._run(o, h, l, c, base_atr(h, l, c, 14), s["d"], s["stop"], s["tgt"],
                                              np.full(len(c), np.nan), np.zeros(len(c), bool), b2.HOLD[tf], 1,
                                              r5.MIN_RISK_ATR, r5.MAX_RISK_ATR, r5.MIN_RR)
        if not len(ei):
            continue
        cost_R = cf * ep / rk
        out.append(pd.DataFrame({"entry": p.time.iloc[ei].values, "exit": p.time.iloc[xi].values, "dir": dd,
                                 "R": dd * (xp - ep) / rk - cost_R, "cost_R": cost_R, "risk_frac_px": rk / ep}))
    t = pd.concat(out, ignore_index=True)
    t["entry"], t["exit"] = pd.to_datetime(t.entry, utc=True), pd.to_datetime(t.exit, utc=True)
    return t


def stat(t: pd.DataFrame, since=None) -> str:
    if since is not None:
        t = t[t.entry >= since]
    if len(t) < 8:
        return f"n={len(t)}"
    tt = t.R.mean() / t.R.std() * np.sqrt(len(t))
    return f"{t.R.mean():+.3f}R t{tt:+.1f} n{len(t)}"


def one_slot(t: pd.DataFrame) -> pd.DataFrame:
    keep, busy = [], pd.Timestamp.min.tz_localize("UTC")
    for r in t.sort_values("entry").itertuples():
        if r.entry >= busy:
            keep.append(r.Index)
            busy = r.exit
    return t.loc[keep]


def real_lots(t: pd.DataFrame, sym: str, risk: float, cap: float) -> pd.DataFrame:
    """Scale R to the risk really taken with 0.01-lot steps at today's price level; drop trades the cap forbids."""
    per_lot = t.risk_frac_px * PRICE_NOW[sym] * USD_PER_UNIT[sym]           # $ lost at the stop per 1.0 lot
    want = EQUITY * risk
    lots = np.floor(want / per_lot / LOT_MIN + 1e-9) * LOT_MIN
    lots = np.where(lots < LOT_MIN, LOT_MIN, lots)
    real = lots * per_lot / EQUITY
    t = t.assign(R=t.R * real / risk, real_risk=real)
    return t[real <= cap + 1e-12]


def main() -> int:
    print("1) SPX500 D1 rsi2_trend_dip 2/4")
    y = b2.yahoo("_GSPC")
    for lab, d in (("Yahoo cash days", y), ("Dukascopy CFD, UTC days (as the bot)", spx_utc())):
        cf = fom.COST["SPX500"]
        t = trades(d.assign(spr=cf * d.close / 1.5, tick_volume=1.0), "D1", "rsi2_trend_dip", 2.0, 4.0, cf)
        print(f"   {lab:40} 2012+: {stat(t, pd.Timestamp('2012-01-01', tz='UTC'))}   2018+: {stat(t, FROM)}")
    print("2) ETH D1 without weekend bars")
    for name, spec in (("E_200", E200), ("E_rr", COMP["E_rr"])):
        sym, tf, rule, sl, tp = spec
        full = trades(ap.data(sym, tf), tf, rule, sl, tp, ap.COST[sym])
        wk = trades(data(sym, tf), tf, rule, sl, tp, ap.COST[sym])
        print(f"   {name}: 7-day bars {stat(full)} | weekdays only {stat(wk)} | weekdays 2022+ {stat(wk, pd.Timestamp('2022-01-01', tz='UTC'))}")

    print("3) FundedNext challenge at real lot sizes")
    comps = {}
    for name, (sym, tf, rule, sl, tp) in COMP.items():
        cf = ap.COST.get(sym, fom.COST.get(sym))
        comps[name] = trades(data(sym, tf), tf, rule, sl, tp, cf).assign(sym=sym)
    live = bt.live_trades()
    rows = []
    for risk, cap, b1 in ((0.0025, 0.005, 0.0025), (0.0025, 0.004, 0.0035), (0.0025, 0.005, 0.0035), (0.0025, 0.007, 0.0035)):
        b = {}
        for name, t in comps.items():
            b[name] = real_lots(t, t.sym.iloc[0], risk, cap)
        us = one_slot(pd.concat([b.pop("N_rsi2"), b.pop("S_rsi2")], ignore_index=True))
        b["us_dip"] = us
        two = {k: v.assign(R=v.R * risk / b1) for k, v in b.items()}          # evaluate() sizes everything at b1
        both = bt.book({"live": live, **two}, max_open=8)
        r = bt.evaluate(both, b1, f"Bot1 {100 * b1:g} % + Bot2 {100 * risk:g} % (cap {100 * cap:g} %)")
        kept = sum(len(v[v.entry >= FROM]) for v in b.values())
        allv = sum(len(t[t.entry >= FROM]) for t in comps.values())
        r["bot2 trades kept"] = f"{kept}/{allv}"
        rows.append(r)
    rows.append(bt.evaluate(bt.book({"live": live}), 0.0035, "Bot 1 alone 0.35 % (today)"))
    with pd.option_context("display.width", 260, "display.max_columns", 20):
        print(pd.DataFrame(rows).to_string(index=False))
    print("\nmin-lot risk today per component (median of trades since 2018, % of $15k at 0.01 lot):")
    for name, t in comps.items():
        t = t[t.entry >= FROM]
        sym = t.sym.iloc[0]
        print(f"   {name:7} {100 * float((t.risk_frac_px * PRICE_NOW[sym] * USD_PER_UNIT[sym] * LOT_MIN / EQUITY).median()):.2f} %")
    return 0


if __name__ == "__main__":
    sys.exit(main())
