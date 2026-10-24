"""
NY open ICT part 2 (owner 2026-10-24 "test all"): sequential SMT, equal highs / lows (EQH / EQL) as liquidity, 3-index SMT.
Follows backtest/ny_open_ict_study.py (gap, ETH liquidity, Q1 / Q2, 09:30 / 10:30 PO3, 2-index SMT: no edge).
    python -m backtest.ny_open_smt2            (NDX + SPX; adds US30 when data/dukascopy_M1/USA30IDXUSD.csv exists)
5-min bars, New York time.  Swing high at bar k = highest of k-2..k+2, usable from the close of k+2 (no look-ahead).
Liquidity pools from the previous RTH session + overnight (16:00 -> 09:29):
  EQH / EQL  two or more swing highs (lows) within 0.05 daily ATR of each other, not yet taken before 09:30.
Rules, 09:30-12:00 entries, flat 15:55, futures costs (commission + 1 tick), one trade per rule per day per index:
  seq_smt     sequential SMT: at two in-session swing highs (lows) in a row, one index makes a higher high (lower low)
              and another a lower high (higher low) -> short (long) every index at the confirming close; stop 0.05 ATR
              past the newest swing extreme of that index; target 2R ("_2R") or the nearest EQL / EQH / ETH extreme
              on the other side ("_liq").
  eq_sweep    price takes an EQL (EQH) by any amount, a 5-min close back above (below) within 3 bars -> long (short);
              stop past the sweep extreme; target the nearest EQH (EQL) or 2R.
  po3_eq      the 09:30 PO3 (ETH low / high swept in Q1, close back inside) but the target is the nearest EQH / EQL
              instead of the opposite ETH extreme (the "target raw / internal liquidity" variant).
  smt3        3-index version of seq_smt (needs US30): at least one index makes the new extreme and at least one fails.
Pass = first 60 % mean R > 0, last 40 % mean R > 0 with t >= 2, last 40 % > 0 at 2x costs.
"""
from pathlib import Path

import numpy as np
import pandas as pd

COST = {"NDX100": 0.475, "SPX500": 0.34, "US30": 1.9}       # points round trip (NQ / ES / YM)
US30 = Path("data/dukascopy_M1/USA30IDXUSD.csv")


def load(sym):
    if sym == "US30":
        d = pd.read_csv(US30, parse_dates=["time"])
        if d["time"].dt.tz is None:
            d["time"] = d["time"].dt.tz_localize("UTC")
    else:
        d = pd.read_pickle(f"data/zips/m1_{sym}.pkl")
    et = d["time"].dt.tz_convert("America/New_York").dt.tz_localize(None)
    d = d.set_index(et)[["open", "high", "low", "close"]]
    return d.resample("5min", label="left", closed="left").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last"}).dropna()


def swings(h, l):
    n = len(h)
    sh = np.zeros(n, bool)
    sl = np.zeros(n, bool)
    for k in range(2, n - 2):
        w = slice(k - 2, k + 3)
        sh[k] = h[k] == h[w].max()
        sl[k] = l[k] == l[w].min()
    return sh, sl


def equal_levels(vals, tol):
    """Levels where >= 2 swing points sit within tol."""
    v = np.sort(np.asarray(vals))
    out = []
    i = 0
    while i < len(v) - 1:
        j = i
        while j + 1 < len(v) and v[j + 1] - v[i] <= tol:
            j += 1
        if j > i:
            out.append(v[i:j + 1].mean())
        i = j + 1
    return out


def days(sym):
    b = load(sym)
    b["date"] = b.index.normalize()
    b["m"] = b.index.hour * 60 + b.index.minute
    rth = b[(b.m >= 570) & (b.m < 960)]
    rng = rth.groupby("date").apply(lambda g: g.high.max() - g.low.min())
    atr = rng.rolling(14).mean().shift(1)
    out = {}
    dates = list(rng.index)
    for i in range(1, len(dates)):
        d, p = dates[i], dates[i - 1]
        if np.isnan(atr.get(d, np.nan)):
            continue
        cur = rth[rth.date == d]
        if len(cur) < 70 or cur.m.iloc[0] != 570:
            continue
        pre = b[(b.index >= p + pd.Timedelta(minutes=570)) & (b.index < d + pd.Timedelta(minutes=570))]
        if len(pre) < 60:
            continue
        sh, sl = swings(pre.high.to_numpy(), pre.low.to_numpy())
        tol = 0.05 * atr[d]
        eqh = equal_levels(pre.high.to_numpy()[sh], tol)
        eql = equal_levels(pre.low.to_numpy()[sl], tol)
        on = pre[pre.index >= p + pd.Timedelta(minutes=960)]
        out[d] = dict(bars=cur, atr=atr[d], eqh=eqh, eql=eql, eth_h=on.high.max(), eth_l=on.low.min())
    return out


def sim(bars, i, side, px, stop, tgt):
    risk = (px - stop) * side
    if risk <= 0 or (tgt - px) * side <= 0:
        return None
    h, l = bars.high.to_numpy()[i + 1:], bars.low.to_numpy()[i + 1:]
    m = bars.m.to_numpy()[i + 1:] if "m" in bars else None
    keep = m < 955 if m is not None else slice(None)
    h, l = h[keep], l[keep]
    if len(h) == 0:
        return None
    cl = bars.close.to_numpy()[i + 1:][keep][-1]
    hs = (l <= stop) if side > 0 else (h >= stop)
    ht = (h >= tgt) if side > 0 else (l <= tgt)
    js = hs.argmax() if hs.any() else len(h)
    jt = ht.argmax() if ht.any() else len(h)
    ex = cl if js == jt == len(h) else (stop if js <= jt else tgt)
    return (ex - px) * side / risk, risk


def nearest(levels, px, side, min_gap):
    c = [v for v in levels if (v - px) * side > min_gap]
    return (min(c) if side > 0 else max(c)) if c else None


def run(syms):
    D = {s: days(s) for s in syms}
    common = sorted(set.intersection(*[set(D[s]) for s in syms]))
    rows = []
    for d in common:
        info = {s: D[s][d] for s in syms}
        for s in syms:
            info[s]["bars"] = info[s]["bars"].assign(m=info[s]["bars"].m)
        # align 5-min bars across indices
        idx = info[syms[0]]["bars"].index
        for s in syms[1:]:
            idx = idx.intersection(info[s]["bars"].index)
        if len(idx) < 70:
            continue
        al = {s: info[s]["bars"].loc[idx] for s in syms}
        sw = {s: swings(al[s].high.to_numpy(), al[s].low.to_numpy()) for s in syms}
        mins = al[syms[0]].m.to_numpy()

        def trade(rule, s, i, side, stop, tgt):
            b = al[s]
            px = b.close.iloc[i]
            if abs(px - stop) < 0.05 * info[s]["atr"]:
                return
            r = sim(b, i, side, px, stop, tgt)
            if r:
                rows.append(dict(rule=rule, symbol=s, date=d, side=side, R=r[0] - COST[s] / r[1], cost_R=COST[s] / r[1]))

        # sequential SMT (2- or 3-index): compare consecutive in-session swing points, confirmed 2 bars later
        for kind in (("seq_smt",) if len(syms) == 2 else ("seq_smt", "smt3")):
            use = syms[:2] if kind == "seq_smt" else syms
            done = set()
            for side_name, which, sgn in (("high", 0, -1), ("low", 1, 1)):
                pts = {s: [] for s in use}
                for k in range(len(idx) - 2):
                    conf = k + 2
                    if mins[conf] >= 720:
                        break
                    for s in use:
                        if sw[s][which][k]:
                            pts[s].append(al[s].high.iloc[k] if which == 0 else al[s].low.iloc[k])
                    if not all(len(pts[s]) >= 2 for s in use) or not any(sw[s][which][k] for s in use):
                        continue
                    new_ext = [(pts[s][-1] - pts[s][-2]) * (-sgn) > 0 for s in use]   # HH for highs / LL for lows
                    if any(new_ext) and not all(new_ext) and sgn not in done:
                        done.add(sgn)
                        for s in use:
                            ext = al[s].high.iloc[k - 2:conf + 1].max() if which == 0 else al[s].low.iloc[k - 2:conf + 1].min()
                            stop = ext - sgn * 0.05 * info[s]["atr"]
                            px = al[s].close.iloc[conf]
                            trade(f"{kind}_2R", s, conf, sgn, stop, px + sgn * 2 * abs(px - stop))
                            pools = (info[s]["eqh"] + [info[s]["eth_h"]]) if sgn > 0 else (info[s]["eql"] + [info[s]["eth_l"]])
                            liq = nearest(pools, px, sgn, 0.1 * info[s]["atr"])
                            if liq is not None:
                                trade(f"{kind}_liq", s, conf, sgn, stop, liq)

        for s in syms:
            b, a = al[s], info[s]["atr"]
            h, l, c = b.high.to_numpy(), b.low.to_numpy(), b.close.to_numpy()
            n = len(c)
            # EQL / EQH sweep and reclaim
            for side, pools, opp in ((1, info[s]["eql"], info[s]["eqh"]), (-1, info[s]["eqh"], info[s]["eql"])):
                fired = False
                for lvl in sorted(pools, key=lambda v: -v * side):
                    if fired:
                        break
                    took = np.where(((l < lvl) if side > 0 else (h > lvl)) & (mins < 720))[0]
                    if not len(took):
                        continue
                    j = took[0]
                    for i in range(j, min(j + 4, n - 1)):
                        if (c[i] - lvl) * side > 0:
                            ext = l[j:i + 1].min() if side > 0 else h[j:i + 1].max()
                            stop = ext - side * 0.05 * a
                            trade("eq_sweep_2R", s, i, side, stop, c[i] + side * 2 * abs(c[i] - stop))
                            t = nearest(opp, c[i], side, 0.1 * a)
                            if t is not None:
                                trade("eq_sweep_liq", s, i, side, stop, t)
                            fired = True
                            break
            # 09:30 PO3 with an EQH / EQL target
            q1 = mins < 630
            for side, lvl, pools in ((1, info[s]["eth_l"], info[s]["eqh"]), (-1, info[s]["eth_h"], info[s]["eql"])):
                took = np.where(((l < lvl) if side > 0 else (h > lvl)) & q1)[0]
                if not len(took):
                    continue
                j = took[0]
                for i in range(j, n - 1):
                    if not q1[i]:
                        break
                    if (c[i] - lvl) * side > 0:
                        ext = l[j:i + 1].min() if side > 0 else h[j:i + 1].max()
                        t = nearest(pools, c[i], side, 0.1 * a)
                        if t is not None:
                            trade("po3_eq", s, i, side, ext - side * 0.05 * a, t)
                        break
    return pd.DataFrame(rows)


def summary(T):
    out = []
    for (rule, sym), b in T.groupby(["rule", "symbol"]):
        b = b.sort_values("date")
        cut = int(len(b) * 0.6)
        f, u = b.R.iloc[:cut], b.R.iloc[cut:]
        ut = u.mean() / u.std(ddof=1) * np.sqrt(len(u)) if len(u) > 2 and u.std() > 0 else 0
        out.append({"rule": rule, "symbol": sym, "trades": len(b), "win %": round(100 * (b.R > 0).mean(), 1),
                    "avg R": round(b.R.mean(), 3), "first60 R": round(f.mean(), 3), "unseen R": round(u.mean(), 3),
                    "unseen t": round(ut, 2), "2x cost unseen R": round((u - b.cost_R.iloc[cut:]).mean(), 3),
                    "from": str(b.date.iloc[0])[:10]})
    S = pd.DataFrame(out)
    S["ROBUST"] = (S["first60 R"] > 0) & (S["unseen R"] > 0) & (S["unseen t"] >= 2) & (S["2x cost unseen R"] > 0)
    return S


if __name__ == "__main__":
    pd.set_option("display.width", 220)
    syms = ["NDX100", "SPX500"] + (["US30"] if US30.exists() else [])
    T = run(syms)
    tag = "3idx" if len(syms) == 3 else "2idx"
    T.to_csv(f"reports/ny_open_smt2_{tag}.csv", index=False)
    S = summary(T)
    print(S.to_string(index=False))
    print("ROBUST:", int(S.ROBUST.sum()), "of", len(S))
