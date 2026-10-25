"""
Owner 2026-10-25: "a smart close method: when a trade is struggling to hit TP it should close".  Pre-registered exit rules on
BOTH bots' real rules, judged against holding to stop / target:

    python -m backtest.smart_close_study

  A stall     after N bars the trade has never been m R in profit -> close at the next open
              N = 24 / 48 H1 bars (Bot 2: 6 / 12 H4 bars, 3 / 6 D1 bars), m = 0.5 / 1.0
  B giveback  once the best close reached g R, close when the close falls back to k x that best
              g = 1 / 1.5 / 2, k = 0.3 / 0.5
  C loser     after N bars the close is still below entry -> close (N as A)
  D trail     once the best close reached 2 R, stop = best close -/+ 3 ATR (never looser than the original stop)
Simulation: entry at the next bar's open; stop / target are levels from the signal bar (gap through = exit at the open);
the rule acts on a bar's CLOSE and exits at the NEXT bar's open (no look-ahead); time exit as live (Bot 1 96 H1, Bot 2
48 H4 / 20 D1); FundedNext costs.  Bot 1 = live H1 rule (strong-signal gold / NDX, daily EMA200 filter, NDX / USDJPY
buy-only, weekend-flat entries), target 4.5 ATR; Bot 2 = the six live swing components.
PASS = more $ per year AND not a bigger max drop than hold, better in BOTH halves (2018-2022 / 2022-), on Bot 1 AND Bot 2.
Verified zip data from 2018.  Read-only.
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
from backtest import long_history_backtest as lh
from backtest import next_account_sim as nas
from backtest import tp_weekday_study as tw
from backtest.btc_strategies import base_atr
from tools import zip_history as zh

warnings.filterwarnings("ignore")
FROM, HALF = pd.Timestamp("2018-01-01", tz="UTC"), pd.Timestamp("2022-01-01", tz="UTC")
MIN_RISK, MAX_RISK, MIN_RR = 0.5, 6.0, 0.5
# bars for A / C, per timeframe
NBARS = {"H1": (24, 48), "H4": (6, 12), "D1": (3, 6)}


def variants(tf):
    """[(key, rule)]: the key names the same rule on every timeframe ("short" = 24 H1 / 6 H4 / 3 D1 bars, "long" = double)."""
    v = [("hold", None)]
    for slot, n in zip(("short", "long"), NBARS[tf]):
        for m in (0.5, 1.0):
            v.append((f"A stall: {slot} wait, never +{m:g}R", ("A", n, m)))
    for g in (1.0, 1.5, 2.0):
        for k in (0.3, 0.5):
            v.append((f"B giveback: best +{g:g}R, back to {int(k * 100)} %", ("B", g, k)))
    for slot, n in zip(("short", "long"), NBARS[tf]):
        v.append((f"C loser: below entry after {slot} wait", ("C", n)))
    v.append(("D trail 3 ATR after +2R", ("D",)))
    return v


def walk(o, h, l, c, A, i, d, sl, tp, hold, rule):
    """One trade entered at the open of bar i.  Returns (exit bar, exit price, reason) or None if skipped."""
    n = len(c)
    ep = o[i]
    risk = d * (ep - sl)
    a = A[i - 1]
    if not (a > 0) or risk < MIN_RISK * a or risk > MAX_RISK * a or d * (tp - ep) < MIN_RR * risk:
        return None
    stop, best = sl, 0.0
    last = min(n - 1, i + hold)
    k = i
    while k < last:
        if k > i:                                     # gaps through stop / target at the open
            if d * (o[k] - stop) <= 0:
                return k, o[k], "stop"
            if d * (o[k] - tp) >= 0:
                return k, o[k], "target"
        if (d > 0 and l[k] <= stop) or (d < 0 and h[k] >= stop):
            return k, stop, "stop" if stop == sl else "trail"
        if (d > 0 and h[k] >= tp) or (d < 0 and l[k] <= tp):
            return k, tp, "target"
        r_close = d * (c[k] - ep) / risk
        best = max(best, r_close)
        bars_in = k - i + 1
        if rule is not None and k + 1 < n:
            kind = rule[0]
            if kind == "A" and bars_in >= rule[1] and best < rule[2]:
                return k + 1, o[k + 1], "smart"
            if kind == "B" and best >= rule[1] and r_close <= rule[2] * best:
                return k + 1, o[k + 1], "smart"
            if kind == "C" and bars_in >= rule[1] and r_close < 0:
                return k + 1, o[k + 1], "smart"
            if kind == "D" and best >= 2.0:
                new = c[k] - d * 3.0 * A[k]
                if d * (new - stop) > 0:
                    stop = new
        k += 1
    return last, o[last], "time"


def run(p, tf, d, stop, tgt, hold, cf, rules):
    o, h, l, c = (p[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    A = base_atr(h, l, c, 14)
    sig = np.flatnonzero(d != 0)
    out = {name: [] for name, _ in rules}
    for name, rule in rules:
        busy = -1
        for j in sig:
            i = j + 1
            if i >= len(c) - 1 or i <= busy:
                continue
            r = walk(o, h, l, c, A, i, int(d[j]), stop[j], tgt[j], hold, rule)
            if r is None:
                continue
            x, xp, why = r
            ep = o[i]
            risk = d[j] * (ep - stop[j])
            cost = cf * ep / risk
            out[name].append((p.time.iloc[i], p.time.iloc[x], d[j] * (xp - ep) / risk - cost, why, risk / ep))
            busy = x
    res = {}
    for k, v in out.items():
        t = pd.DataFrame(v, columns=["entry", "exit", "R", "why", "risk_frac_px"])
        t["entry"], t["exit"] = pd.to_datetime(t.entry, utc=True), pd.to_datetime(t.exit, utc=True)
        res[k] = t
    return res


def bot1(rules):
    res = {name: [] for name, _ in rules}
    for sym in tw.SYMS:
        df = zh.resample(zh.load_m1(sym), "1h")
        reg = lh.daily_regime(df, True) if sym in lh.LIVE_FILTER else None
        for p in fr.segments(df):
            if len(p) < 400:
                continue
            p = p.reset_index(drop=True)
            h, l, c = (p[k].to_numpy(float) for k in ("high", "low", "close"))
            A = base_atr(h, l, c, 14)
            ent, _ = tw.signals(p, sym, True)
            d = np.zeros(len(c), np.int64)
            d[:-1] = ent[1:]
            if reg is not None:
                day = (p.time + pd.Timedelta(hours=3)).dt.tz_localize(None).dt.normalize()
                side = np.r_[reg.side.reindex(day, method="ffill").to_numpy()[1:], np.nan]
                d[(d != 0) & (d != side)] = 0
            if sym in ("NDX100", "USDJPY"):
                d[d < 0] = 0
            out = run(p, "H1", d, c - d * 2.0 * A, c + d * 4.5 * A, 96, ap.COST[sym], rules)
            for k, t in out.items():
                res[k].append(t.assign(sym=sym, at_open=True))
    out = {}
    for k, v in res.items():
        t = pd.concat(v, ignore_index=True).sort_values(["entry", "sym"]).reset_index(drop=True)
        t = t[t.entry >= FROM - pd.Timedelta(days=30)]
        t = nas.capped(t, crypto=2)
        out[k] = t.assign(R=t.R.where(~t.sym.isin(["BTCUSD", "ETHUSD"]), t.R * 0.30 / 0.35))   # crypto 0.30 % live
    return out


def bot2(tf_rules):
    res = {}
    for name, (sym, tf, rule, sl, tp) in gc.COMP.items():
        if name == "G_dc":
            sl, tp = 1.0, 3.0                                   # live since 2026-10-21
        df = gc.data(sym, tf)
        cf = ap.COST.get(sym, fom.COST.get(sym))
        pieces = [df] if tf == "D1" else [p for p in fr.segments(df) if len(p) > 300]
        rules = tf_rules(tf)
        for p in pieces:
            p = p.reset_index(drop=True)
            d, stop, tgt = b2.signals(p, tf, rule, sl, tp)
            for key, t in run(p, tf, d, stop, tgt, b2.HOLD[tf], cf, rules).items():
                res.setdefault(key, {}).setdefault(name, []).append(gc.real_lots(t.assign(sym=sym), sym, 0.0025, 0.005))
    out = {}
    for fam, comps in res.items():
        c = {k: pd.concat(v, ignore_index=True) for k, v in comps.items()}
        c["us_dip"] = gc.one_slot(pd.concat([c.pop("N_rsi2"), c.pop("S_rsi2")], ignore_index=True))
        out[fam] = {k: v.assign(R=v.R * 0.0025 / 0.0035) for k, v in c.items()}
    return out


def main() -> int:
    r1 = bot1(variants("H1"))
    r2 = bot2(variants)
    rows = []
    for key, _ in variants("H1"):
        t1, c2 = r1[key], r2[key]
        e1 = bt.evaluate(bt.book({"live": t1}), 0.0035, key)
        e2 = bt.evaluate(bt.book(c2, max_open=8), 0.0035, key)
        eb = bt.evaluate(bt.book({"live": t1, **c2}, max_open=8), 0.0035, key)
        x1 = t1[t1.entry >= FROM]
        x2 = pd.concat([v[v.entry >= FROM] for v in c2.values()], ignore_index=True)
        usd = lambda x, a, b: float((x[(x.entry >= a) & (x.entry < b)].R * 0.0035 * 15000).sum())
        end = pd.Timestamp("2030-01-01", tz="UTC")
        rows.append({"rule": key, "B1 $/yr": e1["$/yr"], "B1 drop": e1["max drop $"],
                     "B1 18-21 $": round(usd(x1, FROM, HALF)), "B1 22- $": round(usd(x1, HALF, end)),
                     "B1 smart %": round(100 * float((x1.why == "smart").mean()), 1),
                     "B2 $/yr": e2["$/yr"], "B2 drop": e2["max drop $"],
                     "B2 18-21 $": round(usd(x2, FROM, HALF)), "B2 22- $": round(usd(x2, HALF, end)),
                     "both $/yr": eb["$/yr"], "both drop": eb["max drop $"], "pass %": eb["pass %"], "fail %": eb["fail %"],
                     "last 12m $": eb["last 12 m $"]})
    P = pd.DataFrame(rows)
    h = P.iloc[0]
    P["PASS"] = ((P["B1 $/yr"] > h["B1 $/yr"]) & (P["B1 drop"] <= h["B1 drop"]) & (P["B1 18-21 $"] > h["B1 18-21 $"]) &
                 (P["B1 22- $"] > h["B1 22- $"]) & (P["B2 $/yr"] > h["B2 $/yr"]) & (P["B2 drop"] <= h["B2 drop"]) &
                 (P["B2 18-21 $"] > h["B2 18-21 $"]) & (P["B2 22- $"] > h["B2 22- $"]))
    with pd.option_context("display.width", 320, "display.max_columns", 30):
        print(P.to_string(index=False))
    P.to_csv(ap.ROOT / "reports" / "smart_close_study.csv", index=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
