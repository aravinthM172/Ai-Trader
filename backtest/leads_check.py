"""
Full check of the D1 leads from the 2026-10-22/23 full sweep (fn_other_full_sweep) that beat their "buy anything" drift:
turn-of-month buy (US30, SPX500, UK100), 12-month time-series momentum (SPX500), Halloween (UK100, gold), 52-week-high
breakout (silver), choppiness breakout (ETH, FundedNext weekdays-only bars), + NDX H1 MACD zero buy-only (candidates_check).

    python -m backtest.leads_check

One fixed exit for every D1 lead (stop 2 / target 4 ATR, the Bot 2 style) -- not each rule's best exit.  Pre-set pass:
  since 2018 and since 2022 mean R > 0; independent source (Dukascopy UTC days) mean R > 0 where it exists;
  beats >= 95 % of 200 random-entry runs (same count, direction mix, exits and holding time);
  added to both bots at today's live settings (Bot 2 risk 0.25 %): more $/yr, challenge fail % not higher.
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
from backtest import candidates_check as cc
from backtest import fn_other_markets as fom
from backtest import next_account_sim as nas
from backtest import paper_pack as pp
from backtest import strategy_round5 as r5
from backtest import web_indicator_pack as wp
from backtest.btc_strategies import base_atr

warnings.filterwarnings("ignore")
FROM, RECENT = cc.FROM, cc.RECENT
SL, TP = 2.0, 4.0
HOLD_D1 = 20


def rule_arrays(p, sym, tf, rule):
    o, h, l, c = (p[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    with np.errstate(all="ignore"):
        if rule in ("turn_of_month_buy", "chop_breakout"):
            b, s, _ = wp.rules(o, h, l, c, p.time)[rule]
            return np.asarray(b, bool), np.asarray(s, bool), HOLD_D1 if rule != "turn_of_month_buy" else 4
        b, s, hold = pp.paper_rules(p, sym, tf)[rule]
        return np.asarray(b, bool), np.asarray(s, bool), hold


def run(p, sym, tf, rule, cf, override=None):
    p = p.reset_index(drop=True)
    b, s, hold = rule_arrays(p, sym, tf, rule)
    b, s = b & ~np.concatenate([[False], b[:-1]]), s & ~np.concatenate([[False], s[:-1]])
    if override is not None:
        b, s = override(b, s)
    o, h, l, c = (p[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    A = base_atr(h, l, c, 14)
    sg = r5._put(r5._sig(len(c)), b, s, c - SL * A, c + SL * A, c + TP * A, c - TP * A)
    t = r5.simulate_piece(p, dict(sg, hold=hold), dict(cost_frac=cf, swap_long=0.0, swap_short=0.0))
    t["entry"], t["exit"] = pd.to_datetime(t.entry, utc=True), pd.to_datetime(t.exit, utc=True)
    return t


def random_pct(p, sym, tf, rule, cf, real, runs=200, seed=11):
    rng = np.random.default_rng(seed)
    beats = 0
    for _ in range(runs):
        def ov(b, s):
            nb, ns = int(b.sum()), int(s.sum())
            idx = rng.choice(np.arange(260, len(b) - 1), size=nb + ns, replace=False)
            rb, rs = np.zeros(len(b), bool), np.zeros(len(b), bool)
            rb[idx[:nb]], rs[idx[nb:]] = True, True
            return rb, rs
        t = run(p, sym, tf, rule, cf, ov)
        t = t[t.entry >= FROM]
        if len(t) and real > t.R.mean():
            beats += 1
    return 100 * beats / runs


def eth_d1_weekdays():
    d = gc.eth_weekdays()
    return d.assign(spr=ap.COST["ETHUSD"] * d.close / 1.5, tick_volume=1.0)


LEADS = {   # name -> sym, rule, main data, independent data
    "US30_tom": ("US30", "turn_of_month_buy", lambda: fom.data("US30", "D1"), lambda: cc.duka("US30", "D1", "US30")),
    "SPX_tom": ("SPX500", "turn_of_month_buy", lambda: fom.data("SPX500", "D1"), lambda: cc.duka("SP500", "D1", "SPX500")),
    "UK100_tom": ("UK100", "turn_of_month_buy", lambda: fom.data("UK100", "D1"), lambda: cc.duka("UK100", "D1", "UK100")),
    "SPX_tsmom12": ("SPX500", "tsmom_12m", lambda: fom.data("SPX500", "D1"), lambda: cc.duka("SP500", "D1", "SPX500")),
    "UK100_halloween": ("UK100", "halloween_long", lambda: fom.data("UK100", "D1"), lambda: cc.duka("UK100", "D1", "UK100")),
    "XAU_halloween": ("XAUUSD", "halloween_long", lambda: ap.data("XAUUSD", "D1"), lambda: cc.duka("XAUUSD", "D1", "XAUUSD")),
    "XAG_high52": ("XAGUSD", "high52_breakout", lambda: fom.data("XAGUSD", "D1"), lambda: cc.duka("XAGUSD", "D1", "XAGUSD")),
    "ETH_chop": ("ETHUSD", "chop_breakout", eth_d1_weekdays, None),
}


def main() -> int:
    rows, add = [], {}
    for name, (sym, rule, main_d, ind_d) in LEADS.items():
        cf = ap.COST.get(sym, fom.COST.get(sym))
        df = main_d()
        t = run(df, sym, "D1", rule, cf)
        m18, n18, t18 = cc.stat(t, FROM)
        ind = np.nan
        if ind_d is not None:
            try:
                ind = cc.stat(run(ind_d(), sym, "D1", rule, cf), FROM)[0]
            except Exception as e:
                print(name, "independent source failed:", e)
        row = {"lead": name, "since": f"{t.entry.min():%Y}", "all R": round(cc.stat(t)[0], 3), "2018+ R": round(m18, 3),
               "2018+ t": round(t18, 2), "tr/yr": round(n18 / ((t.entry.max() - FROM).days / 365.25), 1),
               "2022+ R": round(cc.stat(t, RECENT)[0], 3), "indep. 2018+ R": None if np.isnan(ind) else round(ind, 3),
               "beats random %": random_pct(df, sym, "D1", rule, cf, m18)}
        rows.append(row)
        add[name] = t.assign(sym=sym)
        print(row, flush=True)
    with pd.option_context("display.width", 260, "display.max_columns", 30):
        print(pd.DataFrame(rows).to_string(index=False))

    # NDX H1 MACD zero, buy-only (candidates_check winner)
    nd = cc.trades(ap.data("NDX100", "H1"), "H1", "macd_zero_trend", 1.0, 6.0, ap.COST["NDX100"])
    add["NDX_H1_macd_buy"] = nd[nd.dir > 0].assign(sym="NDX100")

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
    sc = lambda t: t.assign(R=t.R * 0.0025 / B)
    res = [bt.evaluate(bt.book({"live": live, **two}, max_open=8), B, "both bots now")]
    for name, t in add.items():
        res.append(bt.evaluate(bt.book({"live": live, **two, name: sc(t)}, max_open=8), B, f"+ {name}"))
    keep = [r["lead"] for r in rows if r["2018+ R"] > 0 and r["2022+ R"] > 0 and r["beats random %"] >= 95
            and (r["indep. 2018+ R"] is None or r["indep. 2018+ R"] > 0)]
    combo = {k: sc(add[k]) for k in keep + ["NDX_H1_macd_buy"]}
    res.append(bt.evaluate(bt.book({"live": live, **two, **combo}, max_open=10), B, "+ all that pass: " + ", ".join(combo)))
    with pd.option_context("display.width", 300, "display.max_columns", 20, "display.max_colwidth", 90):
        print(pd.DataFrame(res).to_string(index=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
