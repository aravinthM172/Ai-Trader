"""
Order-flow / AMT / ICT tools used the way discretionary traders use them: on top of a signal that already works
(owner 2026-10-25: "where will we use these tests? you're missing something" -> "yes test all").

Base trades (2018+ unless noted), every one with entry time, side, entry price, stop distance and exit price:
  Bot 1   H1 momentum, BTC ETH gold USDJPY NDX (live settings, tp_weekday_study.all_trades + limit_open 1)
  Bot 2   gold H4 pullback / H4 MACD / D1 Donchian, NDX + SPX D1 RSI-2, ETH D1 (bot2_golive_check.COMP)
  NDXmacd candidate NDX H1 MACD-zero (1 ATR stop, 6 ATR target)
  Wyckoff candidate D1 test after spring, 18 markets (reports/wyckoff_check_trades.csv)    -- filter only
Features, from 1-min data strictly BEFORE the entry minute:
  vwap      price vs the UTC-day VWAP (real volume for BTC/ETH, time-weighted elsewhere)     with / against
  va        price vs the previous UTC day's value area (70 % TPO of 1-min closes)              with / inside / against
  poc       distance to the previous day's POC in ATR                                        near (<0.5) / far
  delta     last-hour delta: Binance taker flow (BTC/ETH), CME GC footprint (gold, 2022-10+),
            tick rule elsewhere                                                              with / against
  big       CME GC big-lot prints, last hour (gold only)                                     with / against
  orb       NY 09:30-09:45 range of the day (entries 09:45-16:00 NY only)                     with / inside / against
  gex       SqueezeMetrics GEX of the previous trading day vs its 1-year median               low / high
  sweep     last 4 h: took the previous-day low (longs) / high (shorts) and reclaimed it      ict_sweep
            or took the previous-day high (longs) / low (shorts)                             took_pdh / none
  session   entry hour UTC: asia 0-7, london 7-13, ny 13-21, late 21-24
FILTER   skipping a bucket only adds money if its trades lose: PASS = the bucket's avg R < 0 in the first 60 % AND in
         the last 40 % (t <= -2 on the last 40 %) -> skip it.  $ effect = - sum(R of skipped) per year.
ENTRY    limit order after the signal instead of the market fill, same stop and target PRICES, waits up to
         4 h (H1) / 8 h (H4) / 24 h (D1), never past the original exit:  0.25 / 0.5 of the stop distance, the VWAP,
         the previous-day POC (levels only when between entry and stop, >= 0.3 stop away from the stop).
         same_risk = $ risk unchanged (bigger lot, R in new risk); same_lot = R in the old risk.  Missed = 0 R.
EXIT     close at an H1 close (first 3 h ignored) when: vwap_lost (closes on the wrong side of the VWAP),
         vwap_lost_1R (same but only after the trade was +1R), delta_flip (last-hour delta against and |z| > 1).
Costs    every result at FundedNext CFD costs and at futures costs (commission + 1 tick, orderflow_amt_study.FUT;
         BTC / ETH CFD only).
    python -m backtest.tool_filters_study     -> reports/tool_filters_{filter,entry,exit}.csv
Read-only.
"""
from __future__ import annotations

import glob
import warnings

import numpy as np
import pandas as pd

from backtest import all_pairs_verified as ap
from backtest import bot2_golive_check as gc
from backtest import fn_other_markets as fom
from backtest import tp_weekday_study as tw
from backtest.orderflow_amt_study import FUT
from backtest.session_open_ict_all import COST
from tools import zip_history as zh

warnings.filterwarnings("ignore")
FROM = pd.Timestamp("2018-01-01", tz="UTC")
NYZ = "America/New_York"
WAIT = {"H1": 4, "H4": 8, "D1": 24}
CRYPTO = ("BTCUSD", "ETHUSD")


# ---------------------------------------------------------------- base trades
def bot1():
    out = []
    lh, fr, fb = tw.lh, tw.fr, tw.fb
    for s in tw.SYMS:
        df = zh.resample(zh.load_m1(s), "1h")
        for p in fr.segments(df):
            ent, A = tw.signals(p, s, True)
            o, h, l = (p[k].to_numpy(float) for k in ("open", "high", "low"))
            ii, xx, xp, why, ao = tw._outcomes(o, h, l, ent, A, fr.SL_ATR, 4.5, fr.HOLD)
            if not len(ii):
                continue
            out.append(pd.DataFrame({"entry": p.time.iloc[ii].values, "exit": p.time.iloc[xx].values, "i": ii, "x": xx,
                                     "at_open": ao, "dir": ent[ii].astype(float), "ep": o[ii], "risk": fr.SL_ATR * A[ii - 1],
                                     "xp": xp, "seg": len(out), "sym": s, "tf": "H1"}))
    t = pd.concat(out, ignore_index=True)
    t["entry"], t["exit"] = pd.to_datetime(t.entry, utc=True), pd.to_datetime(t.exit, utc=True)
    keep = []
    for s, g in t.groupby("sym"):
        if s in lh.LIVE_FILTER:
            df = zh.resample(zh.load_m1(s), "1h")
            reg = lh.daily_regime(df, True)
            day = (g.entry + pd.Timedelta(hours=3)).dt.tz_localize(None).dt.normalize()
            g = g[reg.side.reindex(day, method="ffill").to_numpy() == g.dir.to_numpy()]
        if s in ("NDX100", "USDJPY"):
            g = g[g.dir > 0]
        g = g.copy()
        g["seg"] = g["seg"].astype(int)
        keep.append(tw.limit_open(g.reset_index(drop=True), 1))
    return pd.concat(keep, ignore_index=True).assign(book="Bot1")


def bot2():
    gc.COMP["G_dc"] = ("XAUUSD", "D1", "donchian55_breakout", 1.0, 3.0)      # live G_dc settings (candidates_check)
    out = []
    for nm, (sym, tf, rule, sl, tp) in gc.COMP.items():
        t = gc.trades(gc.data(sym, tf), tf, rule, sl, tp, ap.COST.get(sym, fom.COST.get(sym)))
        out.append(t.assign(sym=sym, tf=tf, comp=nm))
    gc.b2.HOLD["H1"] = 96                                                    # as candidates_check
    out.append(gc.trades(ap.data("NDX100", "H1"), "H1", "macd_zero_trend", 1.0, 6.0, ap.COST["NDX100"])
               .assign(sym="NDX100", tf="H1", comp="NDXmacd"))
    t = pd.concat(out, ignore_index=True)
    t["book"] = np.where(t.comp == "NDXmacd", "NDXmacd", "Bot2")
    return t


def wyckoff():
    w = pd.read_csv("reports/wyckoff_check_trades.csv")
    w["entry"] = pd.to_datetime(w.date, utc=True) + pd.Timedelta(days=1)     # buys the D1 close
    w["exit"] = pd.to_datetime(w.exit, utc=True) + pd.Timedelta(days=1)
    return w.assign(dir=w.side.astype(float), tf="D1", book="Wyckoff", comp="Wyckoff")


# ---------------------------------------------------------------- 1-min data + daily levels
class M1:
    def __init__(self, sym):
        if sym in CRYPTO:
            d = pd.read_pickle(f"data/zips/m1v_{sym}.pkl")
            d["delta"] = 2 * d.tbv - d.vol
        else:
            d = pd.read_pickle(f"data/zips/m1_{sym}.pkl")
            d["vol"] = 1.0
            d["delta"] = np.sign(d.close - d.open)                          # tick rule
        d = d.sort_values("time").reset_index(drop=True)
        self.t = d.time.values.astype("datetime64[ns]").astype(np.int64)
        self.o, self.h, self.l, self.c = (d[k].to_numpy(float) for k in ("open", "high", "low", "close"))
        self.v, self.dl = d.vol.to_numpy(float), d.delta.to_numpy(float)
        day = d.time.dt.floor("D")
        self.day = day.values.astype("datetime64[ns]").astype(np.int64)
        pv = self.c * self.v
        g = pd.DataFrame({"day": self.day, "pv": pv, "v": self.v})
        self.cpv = g.groupby("day").pv.cumsum().to_numpy()
        self.cv = g.groupby("day").v.cumsum().to_numpy()
        lv = []
        for k, gg in d.groupby(day):
            cc = gg.close.to_numpy()
            if len(cc) < 60:
                continue
            lo, hi = cc.min(), cc.max()
            if hi <= lo:
                continue
            cnt, edges = np.histogram(cc, bins=40, range=(lo, hi))
            pk = int(cnt.argmax())
            a, b, tot = pk, pk, cnt[pk]
            while tot < 0.7 * cnt.sum():
                la = cnt[a - 1] if a > 0 else -1
                rb = cnt[b + 1] if b < 39 else -1
                if la >= rb:
                    a -= 1
                    tot += la
                else:
                    b += 1
                    tot += rb
            lv.append((k, (edges[pk] + edges[pk + 1]) / 2, edges[b + 1], edges[a], gg.high.max(), gg.low.min(),
                       gg.high.max() - gg.low.min()))
        L = pd.DataFrame(lv, columns=["day", "poc", "vah", "val", "pdh", "pdl", "rng"]).set_index("day")
        L["atr"] = L.rng.rolling(14).mean()
        self.lv = L.shift(1)                                               # previous day's levels, known at 00:00
        self.lv_idx = self.lv.index.values.astype("datetime64[ns]").astype(np.int64)

    def at(self, ts):
        return int(np.searchsorted(self.t, ts, "left"))                    # first bar at / after ts

    def levels(self, ts):
        k = np.searchsorted(self.lv_idx, ts, "right") - 1
        return self.lv.iloc[k] if k >= 0 else None


def gc_flow():
    P = sorted(glob.glob("data/footprint/GC/*.pkl"))
    B = pd.concat([pd.read_pickle(p) for p in P]).sort_index()
    for k in ("vol", "buy", "big_buy", "big_sell"):
        B[k] = B[k].astype(float)
    B["delta"] = 2 * B["buy"] - B["vol"]
    B["big"] = B.big_buy - B.big_sell
    return B[["delta", "big"]]


def gex_low():
    g = pd.read_csv("data/gex/DIX.csv", parse_dates=["date"]).set_index("date").gex.sort_index()
    low = (g < g.rolling(252, min_periods=120).median()).shift(1)
    low.index = low.index.tz_localize("UTC")
    return low


# ---------------------------------------------------------------- features
def features(T: pd.DataFrame, m: M1, gcf, gexl) -> pd.DataFrame:
    rows = []
    gidx = gcf.index.values.astype("datetime64[ns]").astype(np.int64) if gcf is not None else None
    gex_idx = gexl.index.values.astype("datetime64[ns]").astype(np.int64)
    for r in T.itertuples():
        ts = pd.Timestamp(r.entry).value
        k = m.at(ts)
        f = {"idx": r.Index}
        if k < 61 or k >= len(m.t):
            rows.append(f)
            continue
        j = k - 1
        px, d = m.c[j], r.dir
        f["px_m1"] = m.o[k]
        if m.day[j] == m.day[k] and m.cv[j] >= 30:
            vw = m.cpv[j] / m.cv[j]
            f["vwap"] = "with" if d * (px - vw) > 0 else "against"
            f["vwap_px"] = vw
        lv = m.levels(ts)
        if lv is not None and np.isfinite(lv.atr):
            f["va"] = ("with" if d * (px - (lv.vah if d > 0 else lv.val)) > 0 else
                       "against" if d * (px - (lv.val if d > 0 else lv.vah)) < 0 else "inside")
            f["poc"] = "near" if abs(px - lv.poc) < 0.5 * lv.atr else "far"
            f["poc_px"] = lv.poc
            w0 = min(m.at(ts - 4 * 3600 * 10**9), k - 1)
            hi4, lo4 = m.h[w0:k].max(), m.l[w0:k].min()
            took_opp = (lo4 < lv.pdl and px > lv.pdl) if d > 0 else (hi4 > lv.pdh and px < lv.pdh)
            took_dir = hi4 > lv.pdh if d > 0 else lo4 < lv.pdl
            f["sweep"] = "ict_sweep" if took_opp else "took_pdh" if took_dir else "none"
        if r.sym == "XAUUSD" and gidx is not None and ts > gidx[0] + 86400 * 10**9:
            a, b = np.searchsorted(gidx, ts - 3600 * 10**9, "left"), np.searchsorted(gidx, ts - 5 * 60 * 10**9, "right")
            if b > a:
                dd, bg = gcf.delta.values[a:b].sum(), gcf.big.values[a:b].sum()
                f["delta"] = "with" if d * dd > 0 else "against"
                if bg != 0:
                    f["big"] = "with" if d * bg > 0 else "against"
        elif r.sym != "XAUUSD":
            dd = m.dl[k - 60:k].sum()
            if dd != 0:
                f["delta"] = "with" if d * dd > 0 else "against"
        ny = pd.Timestamp(ts, tz="UTC").tz_convert(NYZ)
        mins = ny.hour * 60 + ny.minute
        if 585 <= mins < 960:
            o0 = pd.Timestamp(ny.normalize() + pd.Timedelta(minutes=570)).tz_convert("UTC").value
            a, b = m.at(o0), m.at(o0 + 15 * 60 * 10**9)
            if b > a:
                oh, ol = m.h[a:b].max(), m.l[a:b].min()
                f["orb"] = ("with" if d * (px - (oh if d > 0 else ol)) > 0 else
                            "against" if d * (px - (ol if d > 0 else oh)) < 0 else "inside")
        gk = np.searchsorted(gex_idx, ts, "right") - 1
        if gk >= 0 and pd.notna(gexl.iloc[gk]) and ts - gex_idx[gk] < 5 * 86400 * 10**9:
            f["gex"] = "low" if gexl.iloc[gk] else "high"
        hr = pd.Timestamp(ts, tz="UTC").hour
        f["session"] = "asia" if hr < 7 else "london" if hr < 13 else "ny" if hr < 21 else "late"
        rows.append(f)
    return pd.DataFrame(rows).set_index("idx")


# ---------------------------------------------------------------- entry timing + exit paths
def entry_variants(r, m: M1):
    """Return {variant: (same_risk_R_gross, same_lot_R_gross, new_risk)} - NaN R = not filled."""
    k, x = m.at(pd.Timestamp(r.entry).value), m.at(pd.Timestamp(r.exit).value)
    end = min(m.at(pd.Timestamp(r.entry).value + WAIT[r.tf] * 3600 * 10**9), x)
    d, ep, rk, xp = r.dir, r.ep, r.risk, r.xp
    stop = ep - d * rk
    lv = {"pb25": ep - d * 0.25 * rk, "pb50": ep - d * 0.5 * rk}
    for nm, col in (("vwap", "vwap_px"), ("poc", "poc_px")):
        L = getattr(r, col, np.nan)
        if pd.notna(L) and d * (ep - L) > 0 and d * (L - stop) >= 0.3 * rk:
            lv[nm] = L
    out = {}
    for nm, L in lv.items():
        seg = m.l[k:end] if d > 0 else m.h[k:end]
        hit = (seg <= L).any() if d > 0 else (seg >= L).any()
        if not hit:
            out[nm] = (0.0, 0.0, np.nan)
            continue
        nr = abs(L - stop)
        out[nm] = (d * (xp - L) / nr, d * (xp - L) / rk, nr)
    return out


def exit_variants(r, m: M1):
    k, x = m.at(pd.Timestamp(r.entry).value), m.at(pd.Timestamp(r.exit).value)
    d, ep, rk = r.dir, r.ep, r.risk
    out = {"vwap_lost": np.nan, "vwap_lost_1R": np.nan, "delta_flip": np.nan}
    if x - k < 240:
        return out
    seen_1r = False
    dz = pd.Series(m.dl[max(k - 2000, 0):x]).rolling(60).sum()
    sd = dz.std()
    for j in range(k + 180, x, 60):                                        # H1 closes after the first 3 h
        c = m.c[j]
        seen_1r |= d * (m.h[j - 59:j + 1].max() if d > 0 else m.l[j - 59:j + 1].min()) - d * ep >= rk
        vw = m.cpv[j] / m.cv[j] if m.cv[j] >= 30 else np.nan
        R = d * (c - ep) / rk
        if np.isnan(out["vwap_lost"]) and np.isfinite(vw) and d * (c - vw) < 0:
            out["vwap_lost"] = R
        if np.isnan(out["vwap_lost_1R"]) and seen_1r and np.isfinite(vw) and d * (c - vw) < 0:
            out["vwap_lost_1R"] = R
        zi = j - max(k - 2000, 0)
        if np.isnan(out["delta_flip"]) and sd > 0 and zi < len(dz) and d * dz.iloc[zi] / sd < -1:
            out["delta_flip"] = R
    return out


# ---------------------------------------------------------------- judge
def tstat(x):
    x = np.asarray(x, float)
    return x.mean() / x.std(ddof=1) * np.sqrt(len(x)) if len(x) > 2 and x.std() > 0 else np.nan


def cost_pts(sym, px, fut):
    if not fut:
        return COST[sym] * px
    f = FUT.get(sym)
    if f is None:
        return np.nan
    return f[1] * px if isinstance(f, tuple) else f


def main():
    gcf, gexl = gc_flow(), gex_low()
    b1, b2 = bot1(), bot2()
    b2["ep"] = np.nan
    w = wyckoff()
    T = pd.concat([b1, b2, w], ignore_index=True)
    T = T[T.entry >= FROM].reset_index(drop=True)
    T["comp"] = T["comp"].fillna("Bot1")
    feats, ent, ext = [], [], []
    for s, g in T.groupby("sym"):
        m = M1(s)
        F = features(g, m, gcf if s == "XAUUSD" else None, gexl)
        g = g.join(F)
        g = g[g.px_m1.notna()].copy()
        miss = g.ep.isna()
        g.loc[miss, "ep"] = g.loc[miss, "px_m1"]
        miss = g.risk.isna() & g.risk_frac_px.notna()
        g.loc[miss, "risk"] = g.loc[miss, "risk_frac_px"] * g.loc[miss, "ep"]
        miss = g.risk.isna() & g.cost_R.notna()
        g.loc[miss, "risk"] = COST[s] * g.loc[miss, "ep"] / g.loc[miss, "cost_R"]
        if "xp" not in g:
            g["xp"] = np.nan
        miss = g.xp.isna()
        gross = g.R + g.cost_R.fillna(0)
        g.loc[miss, "xp"] = g.loc[miss, "ep"] + g.loc[miss, "dir"] * gross[miss] * g.loc[miss, "risk"]
        g["Rg"] = np.where(g.book == "Bot1", g.dir * (g.xp - g.ep) / g.risk, gross)
        for fut in (False, True):
            g["R_fut" if fut else "R_cfd"] = g.Rg - np.array([cost_pts(s, p, fut) for p in g.ep]) / g.risk
        feats.append(g)
        for r in g[g.book != "Wyckoff"].itertuples():
            ev = entry_variants(r, m)
            for nm, (rs, rl, nr) in ev.items():
                filled = np.isfinite(nr)
                for fut in (False, True):
                    c = cost_pts(s, r.ep, fut)
                    ent.append({"book": r.book, "sym": s, "entry": r.entry, "variant": nm, "costs": "FUT" if fut else "CFD",
                                "base": getattr(r, "R_fut" if fut else "R_cfd"), "filled": filled,
                                "same_risk": rs - c / nr if filled else 0.0, "same_lot": rl - c / r.risk if filled else 0.0})
            xv = exit_variants(r, m)
            for nm, R in xv.items():
                for fut in (False, True):
                    base = getattr(r, "R_fut" if fut else "R_cfd")
                    c = cost_pts(s, r.ep, fut) / r.risk
                    ext.append({"book": r.book, "sym": s, "entry": r.entry, "variant": nm, "costs": "FUT" if fut else "CFD",
                                "base": base, "new": base if np.isnan(R) else R - c, "triggered": not np.isnan(R)})
        print(s, len(g), "trades", flush=True)
    A = pd.concat(feats, ignore_index=True).sort_values("entry").reset_index(drop=True)
    yrs = (A.entry.max() - FROM).days / 365.25
    res = []
    for costs in ("R_cfd", "R_fut"):
        for book in ("Bot1", "Bot2", "NDXmacd", "Wyckoff", "ALL"):
            B = A if book == "ALL" else A[A.book == book]
            B = B[B[costs].notna()]
            cut = B.entry.iloc[int(len(B) * 0.6)] if len(B) > 10 else None
            for feat in ("vwap", "va", "poc", "delta", "big", "orb", "gex", "sweep", "session"):
                if feat not in B:
                    continue
                for val, sub in B.groupby(feat):
                    if len(sub) < 30:
                        continue
                    a, b = sub[sub.entry < cut][costs], sub[sub.entry >= cut][costs]
                    rest = B[B[feat] != val][costs]
                    res.append({"costs": costs[2:].upper(), "book": book, "feature": feat, "bucket": val, "n": len(sub),
                                "share %": round(100 * len(sub) / len(B), 1), "avg R": round(sub[costs].mean(), 3),
                                "others R": round(rest.mean(), 3), "first60": round(a.mean(), 3), "last40": round(b.mean(), 3),
                                "last40 t": round(tstat(b), 2), "skip $R/yr": round(-sub[costs].sum() / yrs, 1),
                                "SKIP_PASS": bool(a.mean() < 0 and b.mean() < 0 and tstat(b) <= -2)})
    R = pd.DataFrame(res)
    R.to_csv("reports/tool_filters_filter.csv", index=False)
    E = pd.DataFrame(ent)
    E["half"] = np.where(E.entry < E.entry.sort_values().iloc[int(0.6 * len(E))], "first60", "last40")
    eg = E.groupby(["costs", "book", "variant"]).agg(n=("base", "size"), fill=("filled", "mean"), base=("base", "mean"),
                                                    same_risk=("same_risk", "mean"), same_lot=("same_lot", "mean")).round(3)
    for h in ("first60", "last40"):
        eg[f"same_risk {h}"] = E[E.half == h].groupby(["costs", "book", "variant"]).same_risk.mean().round(3)
        eg[f"base {h}"] = E[E.half == h].groupby(["costs", "book", "variant"]).base.mean().round(3)
    eg.reset_index().to_csv("reports/tool_filters_entry.csv", index=False)
    E.to_csv("reports/tool_filters_entry_trades.csv", index=False)
    A.drop(columns=[c for c in A if c.endswith("_px")]).to_csv("reports/tool_filters_trades.csv", index=False)
    X = pd.DataFrame(ext)
    X["half"] = np.where(X.entry < X.entry.sort_values().iloc[int(0.6 * len(X))], "first60", "last40")
    xg = X.groupby(["costs", "book", "variant"]).agg(n=("base", "size"), trig=("triggered", "mean"), base=("base", "mean"),
                                                    new=("new", "mean")).round(3)
    for h in ("first60", "last40"):
        xg[f"new-base {h}"] = (X[X.half == h].groupby(["costs", "book", "variant"]).new.mean()
                               - X[X.half == h].groupby(["costs", "book", "variant"]).base.mean()).round(3)
    xg.reset_index().to_csv("reports/tool_filters_exit.csv", index=False)
    with pd.option_context("display.width", 250, "display.max_columns", 30, "display.max_rows", 500):
        print("\nFILTER: buckets that pass the skip test")
        print(R[R.SKIP_PASS].to_string(index=False) if R.SKIP_PASS.any() else "none")
        print("\nFILTER: ALL books, CFD")
        print(R[(R.book == "ALL") & (R.costs == "CFD")].to_string(index=False))
        print("\nENTRY"), print(eg.to_string())
        print("\nEXIT"), print(xg.to_string())


if __name__ == "__main__":
    main()
