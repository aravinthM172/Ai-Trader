"""Wyckoff spring / upthrust study on all verified markets (owner 2026-10-25: "test wyckoff on all pairs").

    python -m backtest.wyckoff_all [SYM ...]      -> reports/wyckoff_all.csv

Data   HistData / Binance verified M1 (data/zips) resampled to H1 / H4 / D1 (UTC); BTC / ETH use Binance H1 OHLCV
       (data/binance_H1, real volume) with weekend bars dropped (FundedNext crypto trades Mon-Fri).  The other markets
       have no volume, so they run the price-only rules.
Rules  (accumulation; distribution is the mirror: upthrust after an up-trend, sell)
  trading range  last N bars (N = 30 / 60) high - low <= H x ATR14 (H = 4 / 8), after a down-move (close N bars ago
                 below the close 2N bars ago) = selling climax -> range
  spring         bar low under the range low by <= 1 ATR and the bar closes back inside the range
  volume         none | hv: spring volume >= 1.5 x 20-bar average (shakeout) | lv: the test bar has less volume than
                 the spring (supply exhausted)  -- hv / lv only where real volume exists
  entry          spring: close of the spring bar
                 test:   first later bar (<= 10) that dips to <= range low + 0.5 ATR, holds above the spring low and
                         closes up; cancelled if price breaks the spring low or the range high first
                 sos:    first close above the range high (jump across the creek) before the spring low breaks
  stop           spring low - 0.1 ATR
  target         opp: range high (sos entry: range high + range height, the measured move) | 2R | 3R
  exit           target / stop (stop first when both in one bar) / 3N bars;  one trade at a time per rule
Costs  FundedNext (session_open_ict_all.COST), no swap.
Pass   first 60 % mean R > 0, last 40 % mean R > 0 with t >= 2, last 40 % > 0 at 2x costs (all_pairs_verified gate).
Read-only.
"""
import itertools
import sys
import warnings

import numpy as np
import pandas as pd

from backtest.session_open_ict_all import COST, SESSION

warnings.filterwarnings("ignore")
TFS = {"H1": "1h", "H4": "4h", "D1": "1D"}
CRYPTO = ("BTCUSD", "ETHUSD")


def bars(sym, tf):
    if sym in CRYPTO:
        d = pd.read_csv(f"data/binance_H1/{sym[:3]}USDT.csv", parse_dates=["time"]).set_index("time")
        d = d[d.index.dayofweek < 5]
    else:
        d = pd.read_pickle(f"data/zips/m1_{sym}.pkl").set_index("time")
        d["volume"] = np.nan
    agg = {"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"}
    d = d.resample(TFS[tf], label="left", closed="left").agg(agg).dropna(subset=["close"])
    if sym not in CRYPTO:
        d["volume"] = np.nan
    if tf == "D1":
        d = d[d.index.dayofweek < 5]      # Sunday-evening stubs are not a trading day
    pc = d.close.shift()
    tr = np.maximum(d.high - d.low, np.maximum((d.high - pc).abs(), (d.low - pc).abs()))
    d["atr"] = tr.ewm(alpha=1 / 14, adjust=False).mean()
    return d


def run(d, sym, n, hmax, vol, entry, target):
    o, h, l, c, v, atr = (d[k].values for k in ("open", "high", "low", "close", "volume", "atr"))
    times = d.index
    lo = pd.Series(l).rolling(n).min().shift().values
    hi = pd.Series(h).rolling(n).max().shift().values
    vavg = pd.Series(v).rolling(20).mean().shift().values
    cost_f = COST[sym]
    out = []
    busy = -1
    for side in (1, -1):
        busy = -1
        L, H_, C = (l, h, c) if side > 0 else (-h, -l, -c)
        sup, res = (lo, hi) if side > 0 else (-hi, -lo)
        for j in range(2 * n, len(c) - 1):
            if j <= busy:
                continue
            a = atr[j]
            if not (res[j] - sup[j] <= hmax * a) or C[j - n] >= C[j - 2 * n] - 0 or not np.isfinite(a):
                continue
            if not (L[j] < sup[j] and L[j] >= sup[j] - a and C[j] > sup[j]):
                continue
            if vol == "hv" and not (v[j] >= 1.5 * vavg[j]):
                continue
            spring_lo = L[j]
            stop = spring_lo - 0.1 * a
            height = res[j] - sup[j]
            k = None
            if entry == "spring":
                k = j
            else:
                for i in range(j + 1, min(j + (11 if entry == "test" else n + 1), len(c) - 1)):
                    if L[i] <= spring_lo:
                        break
                    if entry == "test":
                        if H_[i] > res[j]:
                            break
                        if L[i] <= sup[j] + 0.5 * a and C[i] > (o[i] if side > 0 else -o[i]) and \
                                (vol != "lv" or v[i] < v[j]):
                            k = i
                            break
                    elif C[i] > res[j]:
                        k = i
                        break
            if k is None:
                continue
            ent = C[k]
            risk = ent - stop
            if risk <= 0:
                continue
            if target == "opp":
                tgt = res[j] + (height if entry == "sos" else 0)
            else:
                tgt = ent + float(target[0]) * risk
            if tgt - ent <= 0:
                continue
            ex, e = C[min(k + 3 * n, len(c) - 1)], min(k + 3 * n, len(c) - 1)
            for i in range(k + 1, min(k + 3 * n + 1, len(c))):
                if L[i] <= stop:
                    ex, e = stop, i
                    break
                if H_[i] >= tgt:
                    ex, e = tgt, i
                    break
            busy = e
            cost = cost_f * abs(ent)
            out.append((times[k], side, (ex - ent - cost) / risk, cost / risk, times[e]))
    return pd.DataFrame(out, columns=["date", "side", "R", "cost_R", "exit"])


def judge(t):
    if len(t) < 30:
        return None
    t = t.sort_values("date")
    k = int(len(t) * 0.6)
    a, b = t.R.iloc[:k], t.R.iloc[k:]
    tb = b.mean() / b.std() * np.sqrt(len(b)) if b.std() > 0 else 0
    b2 = (b - t.cost_R.iloc[k:]).mean()
    yrs = max((t.date.iloc[-1] - t.date.iloc[0]).days / 365.25, 1)
    return dict(n=len(t), tr_yr=round(len(t) / yrs, 1), avgR=round(t.R.mean(), 3), first60=round(a.mean(), 3),
                last40=round(b.mean(), 3), last40_t=round(tb, 2), x2cost=round(b2, 3),
                PASS=bool(a.mean() > 0 and b.mean() > 0 and tb >= 2 and b2 > 0))


if __name__ == "__main__":
    syms = sys.argv[1:] or list(SESSION)
    res = []
    for s in syms:
        for tf in TFS:
            d = bars(s, tf)
            vols = ("none", "hv", "lv") if s in CRYPTO else ("none",)
            for n, hm, vol, ent, tgt in itertools.product((30, 60), (4, 8), vols, ("spring", "test", "sos"),
                                                          ("opp", "2R", "3R")):
                t = run(d, s, n, hm, vol, ent, tgt)
                for name, sub in (("all", t), ("longs", t[t.side > 0]), ("shorts", t[t.side < 0])):
                    j = judge(sub)
                    if j:
                        res.append(dict(symbol=s, tf=tf, N=n, H=hm, vol=vol, entry=ent, target=tgt, slice=name, **j))
            print(s, tf, "done", flush=True)
    r = pd.DataFrame(res)
    r.to_csv("reports/wyckoff_all.csv", index=False)
    print(f"\n{len(r)} tests, PASS {r.PASS.sum()} (chance ~{0.025 * len(r):.0f}), "
          f"last40 > 0 in {100 * (r.last40 > 0).mean():.0f} %")
    print(r.groupby(["symbol", "tf"]).agg(tests=("PASS", "size"), passes=("PASS", "sum"),
                                          avg_last40=("last40", "mean")).round(3).unstack("tf").to_string())
    print(r.groupby("entry").last40.mean().round(3).to_string())
    print(r.groupby("vol").last40.mean().round(3).to_string())
    print(r[r.PASS].sort_values("last40_t", ascending=False).head(40).to_string(index=False))
