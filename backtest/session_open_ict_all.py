"""ICT session-open study on ALL verified 1-min markets (owner 2026-10-25: "backtest the strategies I sent today on all
pairs, not only crypto").  Generalises backtest/ny_open_ict_study.py (NDX / SPX only) to each market's own cash session.

    python -m backtest.session_open_ict_all            -> reports/session_open_ict_all.csv (+ per-trade csv per market)
    python -m backtest.session_open_ict_all --futures  -> reports/session_open_ict_all_fut.csv (futures costs:
                                                          commission + 1 tick, orderflow_amt_study.FUT; no crypto)

Per market and day (exchange-local time, DST aware):
  session         US indices + all 24 h markets (FX, gold, silver, oil, crypto): New York 09:30-16:00;
                  GER30 / FRA40 / EUSTX50 Berlin 09:00-17:30; UK100 London 08:00-16:30; JP225 Tokyo 09:00-15:00;
                  HK50 Hong Kong 09:30-16:00; AUS200 Sydney 10:00-16:00
  prev close      last bar before the previous session's close   -> gap = session open - prev close
  raw liquidity   overnight high / low (prev close -> open) = for 24 h markets the Asia + London range
  Q1 / Q2         first / second hour of the session
Models (PO3 = accumulation -> manipulation -> distribution), one trade per model per day:
  open : in Q1 price sweeps the overnight low (high), a 1-min close back inside -> long (short) to the opposite
         overnight extreme ("liq") or a fixed 2R / 3R;  stop = sweep extreme (+ optional 0.1 ATR room)
  q2   : in Q2 price sweeps the Q1 low (high) (internal liquidity), close back inside -> same targets
  SMT  : the partner market (same session clock) did NOT take its matching level by the entry minute
Exit at target / stop (stop first if both in one bar) / session close.  FundedNext costs.
Pass (same as all_pairs_verified): first 60 % mean R > 0, last 40 % mean R > 0 with t >= 2, last 40 % > 0 at 2x costs.
Read-only.
"""
import sys
import warnings

import numpy as np
import pandas as pd

from backtest import all_pairs_verified as ap
from backtest import fn_other_markets as fo

warnings.filterwarnings("ignore")

NY = ("America/New_York", 570, 960)
SESSION = {s: NY for s in ("NDX100", "SPX500", "XAUUSD", "XAGUSD", "EURUSD", "GBPUSD", "USDJPY", "UKOUSD", "USOUSD",
                           "BTCUSD", "ETHUSD")}
SESSION.update({"GER30": ("Europe/Berlin", 540, 1050), "FRA40": ("Europe/Berlin", 540, 1050),
                "EUSTX50": ("Europe/Berlin", 540, 1050), "UK100": ("Europe/London", 480, 990),
                "JP225": ("Asia/Tokyo", 540, 900), "HK50": ("Asia/Hong_Kong", 570, 960),
                "AUS200": ("Australia/Sydney", 600, 960)})
# SMT partners share the session clock
PARTNER = {"NDX100": "SPX500", "SPX500": "NDX100", "EURUSD": "GBPUSD", "GBPUSD": "EURUSD", "XAUUSD": "XAGUSD",
           "XAGUSD": "XAUUSD", "BTCUSD": "ETHUSD", "ETHUSD": "BTCUSD", "UKOUSD": "USOUSD", "USOUSD": "UKOUSD",
           "GER30": "EUSTX50", "FRA40": "EUSTX50", "EUSTX50": "GER30"}
COST = dict(fo.COST)
COST.update(ap.COST)
COST.update({"EURUSD": 0.00008, "GBPUSD": 0.00010})     # assumed (FN FX: raw spread + $5/lot), not measured
FUTURES = "--futures" in sys.argv
if FUTURES:
    from backtest.orderflow_amt_study import FUT
SETTINGS = [(0.0, 0), (0.1, 0), (0.1, 2), (0.1, 3)]     # (stop room in ATR, fixed R target; 0 = opposite liquidity)


def days(sym):
    tz, op, cl = SESSION[sym]
    d = pd.read_pickle(f"data/zips/m1_{sym}.pkl")
    loc = d["time"].dt.tz_convert(tz).dt.tz_localize(None)
    m = (loc.dt.hour * 60 + loc.dt.minute).values
    date = loc.dt.normalize().values
    o, h, l, c = (d[k].values for k in ("open", "high", "low", "close"))
    bounds = np.flatnonzero(np.r_[True, date[1:] != date[:-1], True])
    need = 0.75 * (cl - op)
    rows, prev, rng = {}, None, []
    for a, b in zip(bounds[:-1], bounds[1:]):
        mm = m[a:b]
        rs = np.flatnonzero((mm >= op) & (mm < cl)) + a
        if len(rs) < need or m[rs[0]] > op + 5:
            prev = None
            continue
        if prev is not None:
            pa, pb, prs = prev
            on = np.r_[np.flatnonzero(m[pa:pb] >= cl) + pa, np.flatnonzero(mm < op) + a]
            if len(on) > 30 and len(rng) >= 14:
                rows[pd.Timestamp(date[a])] = dict(
                    m=m[rs], o=o[rs], h=h[rs], l=l[rs], c=c[rs], op=op,
                    on_h=h[on].max(), on_l=l[on].min(), pclose=c[prs[-1]], atr=float(np.mean(rng[-14:])))
        rng.append(h[rs].max() - l[rs].min())
        prev = (a, b, rs)
    return rows


def levels(x, model):
    if model == "open":
        return x["on_l"], x["on_h"], x["op"], x["op"] + 60
    q1 = x["m"] < x["op"] + 60
    return x["l"][q1].min(), x["h"][q1].max(), x["op"] + 60, x["op"] + 120


def trades(rows, other, sym, model, buf, fixed_r):
    out = []
    for dt, x in rows.items():
        m, h, l, c = x["m"], x["h"], x["l"], x["c"]
        lvl_l, lvl_h, w0, w1 = levels(x, model)
        win = np.flatnonzero((m >= w0) & (m < w1))
        if len(win) < 10:
            continue
        ext_l = ext_h = None
        trade = None
        for i in win:
            if l[i] < lvl_l:
                ext_l = l[i] if ext_l is None else min(ext_l, l[i])
            if h[i] > lvl_h:
                ext_h = h[i] if ext_h is None else max(ext_h, h[i])
            if ext_l is not None and c[i] > lvl_l and i > win[0]:
                trade = (1, i, c[i], ext_l - buf * x["atr"], x["on_h"])
                break
            if ext_h is not None and c[i] < lvl_h and i > win[0]:
                trade = (-1, i, c[i], ext_h + buf * x["atr"], x["on_l"])
                break
        if trade is None:
            continue
        side, i, entry, stop, tgt = trade
        r0 = abs(entry - stop)
        f = FUT[sym] if FUTURES else None
        cost = (f[1] * entry if isinstance(f, tuple) else f) if FUTURES else COST[sym] * entry
        if r0 <= 0:
            continue
        if fixed_r:
            tgt = entry + side * fixed_r * r0
        if side * (tgt - entry) <= cost:
            continue
        ex = c[-1]
        for j in range(i + 1, len(m)):
            if (l[j] <= stop) if side > 0 else (h[j] >= stop):
                ex = stop
                break
            if (h[j] >= tgt) if side > 0 else (l[j] <= tgt):
                ex = tgt
                break
        smt = np.nan
        y = other.get(dt) if other else None
        if y is not None:
            ol, oh, ow0, _ = levels(y, model)
            oi = (y["m"] >= ow0) & (y["m"] <= m[i])
            if oi.any():
                smt = float(y["l"][oi].min() >= ol) if side > 0 else float(y["h"][oi].max() <= oh)
        gap = x["o"][0] - x["pclose"]
        out.append(dict(date=dt, side=side, R=(side * (ex - entry) - cost) / r0, cost_R=cost / r0, smt=smt,
                        with_gap=float(np.sign(gap) == side)))
    return pd.DataFrame(out)


def judge(t):
    if len(t) < 40:
        return None
    t = t.sort_values("date")
    k = int(len(t) * 0.6)
    a, b = t.R.iloc[:k], t.R.iloc[k:]
    tb = b.mean() / b.std() * np.sqrt(len(b)) if b.std() > 0 else 0
    b2 = (b - t.cost_R.iloc[k:]).mean()
    return dict(n=len(t), tr_yr=round(len(t) / max(1, t.date.dt.year.nunique()), 1), avgR=round(t.R.mean(), 3),
                first60=round(a.mean(), 3), last40=round(b.mean(), 3), last40_t=round(tb, 2), x2cost=round(b2, 3),
                PASS=bool(a.mean() > 0 and b.mean() > 0 and tb >= 2 and b2 > 0))


def describe(rows):
    hi_q1 = lo_q1 = ohlc = up = fill = big = 0
    n = len(rows)
    for x in rows.values():
        q1 = x["m"] < x["op"] + 60
        hi_q1 += x["h"].argmax() < q1.sum()
        lo_q1 += x["l"].argmin() < q1.sum()
        u = x["c"][-1] > x["o"][0]
        up += u
        ohlc += (x["h"].argmax() < x["l"].argmin()) == (not u)
        g = x["o"][0] - x["pclose"]
        if abs(g) > 0.25 * x["atr"]:
            big += 1
            fill += (x["l"].min() <= x["pclose"]) if g > 0 else (x["h"].max() >= x["pclose"])
    return dict(days=n, high_in_Q1=round(hi_q1 / n, 2), low_in_Q1=round(lo_q1 / n, 2),
                OHLC_OLHC_matches_close=round(ohlc / n, 2), big_gap_fill=round(fill / max(big, 1), 2))


if __name__ == "__main__":
    syms = [s for s in sys.argv[1:] if not s.startswith("--")] or [s for s in SESSION if not FUTURES or s in FUT]
    data = {}
    for s in sorted(set(syms) | {PARTNER[s] for s in syms if s in PARTNER}):
        data[s] = days(s)
        print(s, len(data[s]), "days", describe(data[s]), flush=True)
    res = []
    for s in syms:
        for model in ("open", "q2"):
            for buf, fr in SETTINGS:
                t = trades(data[s], data.get(PARTNER.get(s)), s, model, buf, fr)
                if t.empty:
                    continue
                tgt = f"{fr}R" if fr else "liq"
                for name, sub in [("all", t), ("longs", t[t.side > 0]), ("shorts", t[t.side < 0]),
                                  ("SMT", t[t.smt == 1]), ("no SMT", t[t.smt == 0]),
                                  ("with gap", t[t.with_gap == 1]), ("against gap", t[t.with_gap == 0])]:
                    j = judge(sub)
                    if j:
                        res.append(dict(symbol=s, model=model, stop_room=buf, target=tgt, slice=name, **j))
        print(s, "done", flush=True)
    r = pd.DataFrame(res)
    r.to_csv(f"reports/session_open_ict_all{'_fut' if FUTURES else ''}.csv", index=False)
    print(f"\n{len(r)} tests, PASS {r.PASS.sum()} (chance ~{0.025 * len(r):.0f})")
    print(r.groupby("symbol").agg(tests=("PASS", "size"), passes=("PASS", "sum"),
                                  avg_last40=("last40", "mean")).round(3).to_string())
    print(r[r.PASS].sort_values("last40_t", ascending=False).to_string(index=False))
