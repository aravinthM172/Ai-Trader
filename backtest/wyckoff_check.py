"""Full check of the Wyckoff D1 lead from backtest/wyckoff_all.py (owner 2026-10-25 "ok" to the next checks):
LONG only, 30-day range <= 8 ATR after a down-move, spring, then the TEST entry; stop spring low - 0.1 ATR; target range high.
Pooled over every verified market FundedNext lists (18).

    python -m backtest.wyckoff_check

Pre-set pass (same spirit as candidates_check):
  1 since 2018 and since 2022 mean R > 0, and with R capped at 5 (no reliance on rare outliers)
  2 independent source (Dukascopy D1, UTC days) pooled since 2018 mean R > 0
  3 beats >= 95 % of 200 random-buy runs (same markets, same count, same stop / target size in ATR, same max hold)
  4 neighbouring settings (range 20 / 40 bars, height 6 / 10 ATR) also > 0 -- not a knife-edge
  5 FundedNext 15K sim, both bots at today's live settings + Wyckoff at Bot 2 risk 0.25 %: more $/yr, fail % not higher
Read-only.
"""
import sys
import warnings

import numpy as np
import pandas as pd

from backtest import wyckoff_all as wy
from backtest.candidates_check import duka
from backtest.session_open_ict_all import COST, SESSION

warnings.filterwarnings("ignore")
FROM, RECENT = pd.Timestamp("2018-01-01", tz="UTC"), pd.Timestamp("2022-01-01", tz="UTC")
DUKA = {"NDX100": "NAS100", "SPX500": "SP500", "XAUUSD": "XAUUSD", "XAGUSD": "XAGUSD", "EURUSD": "EURUSD",
        "GER30": "DAX40", "FRA40": "FRA40", "UK100": "UK100", "EUSTX50": "EU50", "JP225": "JPN225", "HK50": "HK50",
        "AUS200": "AUS200", "UKOUSD": "XBRUSD", "USOUSD": "XTIUSD", "BTCUSD": "BTCUSD", "ETHUSD": "ETHUSD"}
N, HM = 30, 8


def longs(d, s, n=N, hm=HM):
    t = wy.run(d, s, n, hm, "none", "test", "opp")
    return t[t.side > 0].assign(sym=s)


def duka_d1(s):
    d = duka(DUKA[s], "D1", s)
    d = d.set_index(pd.to_datetime(d["time"], utc=True))[["open", "high", "low", "close"]]
    d = d[d.index.dayofweek < 5].assign(volume=np.nan)
    pc = d.close.shift()
    tr = np.maximum(d.high - d.low, np.maximum((d.high - pc).abs(), (d.low - pc).abs()))
    return d.assign(atr=tr.ewm(alpha=1 / 14, adjust=False).mean())


def stat(t, since=None):
    t = t if since is None else t[t.date >= since]
    if len(t) < 8:
        return dict(n=len(t), R=np.nan, t=np.nan, cap5=np.nan)
    return dict(n=len(t), R=round(t.R.mean(), 3), t=round(t.R.mean() / t.R.std() * np.sqrt(len(t)), 2),
                cap5=round(t.R.clip(upper=5).mean(), 3))


def random_pct(D, t, runs=200, seed=7):
    rng = np.random.default_rng(seed)
    t = t[t.date >= FROM]
    real = t.R.mean()
    rr = float((t.R + t.cost_R)[t.R > 0].median())        # typical target distance in R (losers' targets unknown)
    plan = []
    for r in t.itertuples():
        d = D[r.sym]
        k = d.index.get_loc(r.date)
        a = d.atr.values[k]
        risk = COST[r.sym] * d.close.values[k] / r.cost_R
        plan.append((r.sym, risk / a, rr * risk / a))
    beats = 0
    for _ in range(runs):
        out = []
        for s, risk_a, rew_a in plan:
            d = D[s]
            c, h, l, a = d.close.values, d.high.values, d.low.values, d.atr.values
            lo = np.searchsorted(d.index, FROM)
            k = int(rng.integers(max(lo, 60), len(c) - 2))
            e, st, tg = c[k], c[k] - risk_a * a[k], c[k] + rew_a * a[k]
            ex = c[min(k + 3 * N, len(c) - 1)]
            for i in range(k + 1, min(k + 3 * N + 1, len(c))):
                if l[i] <= st:
                    ex = st
                    break
                if h[i] >= tg:
                    ex = tg
                    break
            out.append((ex - e - COST[s] * e) / (e - st))
        beats += real > np.mean(out)
    return 100 * beats / runs


def fn_sim(wt):
    from backtest import all_pairs_verified as ap
    from backtest import book_test as bt
    from backtest import bot2_golive_check as gc
    from backtest import fn_other_markets as fom
    from backtest import next_account_sim as nas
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
    w = wt.rename(columns={"date": "entry"})[["entry", "exit", "R", "sym"]]
    res = [bt.evaluate(bt.book({"live": live, **two}, max_open=8), B, "both bots now")]
    for risk in (0.0025, 0.00125):
        res.append(bt.evaluate(bt.book({"live": live, **two, "wyckoff": w.assign(R=w.R * risk / B)}, max_open=8), B,
                               f"+ Wyckoff D1 test @ {100 * risk:g} %"))
    capped = w.assign(R=w.R.clip(upper=5) * 0.0025 / B)
    res.append(bt.evaluate(bt.book({"live": live, **two, "wyckoff": capped}, max_open=8), B, "+ Wyckoff, R capped 5"))
    return pd.DataFrame(res)


if __name__ == "__main__":
    syms = list(SESSION)
    D = {s: wy.bars(s, "D1") for s in syms}
    t = pd.concat([longs(D[s], s) for s in syms]).sort_values("date")
    cut = t.date.min() + (t.date.max() - t.date.min()) * 0.5
    print("1 main data:", {"all": stat(t), "1st half": stat(t[t.date < cut]), "2018+": stat(t, FROM),
                           "2022+": stat(t, RECENT)}, flush=True)
    print("  per market 2018+:", t[t.date >= FROM].groupby("sym").R.agg(["count", "mean"]).round(2).to_dict("index"))
    ind = []
    for s in DUKA:
        try:
            ind.append(longs(duka_d1(s), s))
        except Exception as e:
            print("  duka", s, "skipped:", e)
    ti = pd.concat(ind).sort_values("date")
    print("2 Dukascopy:", {"all": stat(ti), "2018+": stat(ti, FROM), "2022+": stat(ti, RECENT)}, flush=True)
    print("3 beats random % (2018+):", random_pct(D, t), flush=True)
    nb = {}
    for n, hm in ((20, 8), (40, 8), (30, 6), (30, 10)):
        tt = pd.concat([longs(D[s], s, n, hm) for s in syms])
        nb[f"N{n} H{hm}"] = stat(tt, FROM)
    print("4 neighbours 2018+:", nb, flush=True)
    with pd.option_context("display.width", 260, "display.max_columns", 20):
        print(fn_sim(t).to_string(index=False))
    t.to_csv("reports/wyckoff_check_trades.csv", index=False)
