"""
Owner 2026-10-25: close a trade that is struggling to reach its target -- with the waiting time set per bot, and using the
tools the owner gave on 2026-10-24 (VWAP, value area / volume profile, POC / high-volume node, delta / order flow) to confirm
that the market has really turned against the trade.

    python -m backtest.struggle_tools_exit_study

Trades: Bot 1 (H1, live rules, target 4.5 ATR) and Bot 2 (six live swing rules), from tool_filters_study (same trades,
1-min data, FundedNext costs), 2018+.
STRUGGLING at an H1 close = the wait has passed AND the best price so far never reached +0.5R.
  wait = 25 / 50 / 75 % of the bot's max hold: Bot 1 24 / 48 / 72 h | Bot 2 H4 48 / 96 / 144 h | Bot 2 D1 5 / 10 / 15 days
Close (at that H1 close, first time it is true, until the trade's own exit) when struggling AND:
  alone      nothing else
  vwap       the close is on the wrong side of the UTC-day VWAP
  delta      last-hour delta against the trade (Binance taker flow BTC / ETH, tick rule elsewhere)
  va         the close is not beyond the previous day's value area in the trade's direction (inside or against)
  poc        the close is within 0.5 day-ATR of the previous day's POC (stuck at the volume node)
  two_of_3   at least two of vwap / delta / va against
PASS (per bot) = avg R better than holding in BOTH the first 60 % and the last 40 % of trades.  Read-only.
"""
from __future__ import annotations

import warnings

import numpy as np
import pandas as pd

from backtest import tool_filters_study as tf
from backtest.session_open_ict_all import COST

warnings.filterwarnings("ignore")
FROM = tf.FROM
MAXH = {"H1": 96, "H4": 192, "D1": 480}                       # max hold in hours
SHARES = (0.25, 0.5, 0.75)
CONF = ("alone", "vwap", "delta", "va", "poc", "two_of_3")


def walk(r, m: tf.M1) -> dict:
    """{(share, conf): R at the close (gross) or NaN if never triggered}."""
    k, x = m.at(pd.Timestamp(r.entry).value), m.at(pd.Timestamp(r.exit).value)
    d, ep, rk = r.dir, r.ep, r.risk
    out = {(s, c): np.nan for s in SHARES for c in CONF}
    if x - k < 120:
        return out
    best = -np.inf
    j0 = k + 59
    for j in range(j0, x, 60):                                 # H1 closes
        seg_hi, seg_lo = m.h[max(k, j - 59):j + 1].max(), m.l[max(k, j - 59):j + 1].min()
        best = max(best, d * ((seg_hi if d > 0 else seg_lo) - ep) / rk)
        if best >= 0.5:
            break                                              # reached +0.5R: never "struggling" again
        hours = (j - k + 1) / 60
        c = m.c[j]
        R = d * (c - ep) / rk
        vw = m.cpv[j] / m.cv[j] if m.cv[j] >= 30 and m.day[j] == m.day[k if j - k < 1440 else j] else np.nan
        vwap_bad = np.isfinite(vw) and d * (c - vw) < 0
        dd = m.dl[j - 59:j + 1].sum()
        delta_bad = d * dd < 0
        lv = m.levels(m.t[j])
        va_bad = poc_bad = False
        if lv is not None and np.isfinite(lv.atr):
            va_bad = not (d * (c - (lv.vah if d > 0 else lv.val)) > 0)
            poc_bad = abs(c - lv.poc) < 0.5 * lv.atr
        flags = {"alone": True, "vwap": vwap_bad, "delta": delta_bad, "va": va_bad, "poc": poc_bad,
                 "two_of_3": int(vwap_bad) + int(delta_bad) + int(va_bad) >= 2}
        for s in SHARES:
            if hours < s * MAXH[r.tf]:
                continue
            for cname, ok in flags.items():
                if ok and np.isnan(out[(s, cname)]):
                    out[(s, cname)] = R
    return out


def main():
    b1, b2 = tf.bot1(), tf.bot2()
    b2 = b2[b2.book == "Bot2"]
    b2["ep"] = np.nan
    T = pd.concat([b1, b2], ignore_index=True)
    T = T[T.entry >= FROM].reset_index(drop=True)
    rows = []
    for s, g in T.groupby("sym"):
        m = tf.M1(s)
        F = tf.features(g, m, None, tf.gex_low())
        g = g.join(F[["px_m1"]])
        g = g[g.px_m1.notna()].copy()
        miss = g.ep.isna()
        g.loc[miss, "ep"] = g.loc[miss, "px_m1"]
        miss = g.risk.isna() & g.risk_frac_px.notna()
        g.loc[miss, "risk"] = g.loc[miss, "risk_frac_px"] * g.loc[miss, "ep"]
        if "xp" not in g:
            g["xp"] = np.nan
        miss = g.xp.isna()
        gross = g.R + g.cost_R.fillna(0)
        g.loc[miss, "xp"] = g.loc[miss, "ep"] + g.loc[miss, "dir"] * gross[miss] * g.loc[miss, "risk"]
        g["Rg"] = np.where(g.book == "Bot1", g.dir * (g.xp - g.ep) / g.risk, gross)
        for r in g.itertuples():
            cost = COST[s] * r.ep / r.risk
            base = r.Rg - cost
            res = walk(r, m)
            for (sh, cname), R in res.items():
                rows.append({"book": r.book, "sym": s, "entry": r.entry, "share": sh, "conf": cname, "base": base,
                             "new": base if np.isnan(R) else R - cost, "trig": not np.isnan(R)})
        print(s, len(g), "trades", flush=True)
    X = pd.DataFrame(rows)
    out = []
    for (book, sh, cname), G in X.groupby(["book", "share", "conf"]):
        G = G.sort_values("entry")
        cut = G.entry.iloc[int(0.6 * len(G))]
        a, b = G[G.entry < cut], G[G.entry >= cut]
        yrs = (G.entry.max() - FROM).days / 365.25
        tr = G[G.trig]
        out.append({"bot": book, "wait": f"{int(sh * 100)} %", "close when struggling +": cname, "trades": len(G),
                    "closed early %": round(100 * G.trig.mean(), 1),
                    "hold R": round(G.base.mean(), 4), "rule R": round(G.new.mean(), 4),
                    "first60 diff": round(a.new.mean() - a.base.mean(), 4), "last40 diff": round(b.new.mean() - b.base.mean(), 4),
                    "$/yr diff": round(float((G.new - G.base).sum()) * 0.0035 * 15000 / yrs),
                    "closed trades: held R": round(tr.base.mean(), 3) if len(tr) else None,
                    "closed trades: at close R": round(tr.new.mean(), 3) if len(tr) else None,
                    "PASS": bool(a.new.mean() > a.base.mean() and b.new.mean() > b.base.mean())})
    P = pd.DataFrame(out)
    P.to_csv("reports/struggle_tools_exit.csv", index=False)
    with pd.option_context("display.width", 300, "display.max_columns", 30, "display.max_rows", 200):
        print(P.to_string(index=False))


if __name__ == "__main__":
    main()
