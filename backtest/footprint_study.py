"""
Footprint / time-and-sales / order-book heat-map study on BTC + ETH (owner 2026-10-24 "test all").
    python -m backtest.footprint_study
Data  data/footprint/<SYM>/*.pkl (tools.build_footprint: 5-min bars from every Binance spot trade, 2024-01 on)
      data/bookdepth/<SYM>.pkl  (tools.build_bookdepth: futures order-book depth within 1-5 %, 2023 on)
Every rule: enter at the signal bar's close, stop / target in R, max 4 h (48 bars), one position per rule at a time,
FundedNext costs (BTC 0.075 %, ETH 0.071 % round trip), weekdays only (no FN weekend crypto bars).  a = average 5-min
range of the last 48 bars.
Footprint rules
  stacked_cont    >= 3 stacked buy imbalances (ask >= 3x bid one level below), positive delta, up bar -> long;
                  stop 0.5 a under the stack, 2R  (mirror for sells)
  stacked_retest  price comes back to that stack's lower edge within 2 h and closes above it -> long; stop 1 a under, 2R
  absorption      1-h low, sell volume in the two lowest levels >= 3x the bar's average level volume, delta <= 0, close
                  in the upper half -> long (passive buyers absorbed the selling); stop 0.25 a under the low, 2R
  exhaustion      1-h low with almost no selling at the low (< 20 % of the average level) -> long ("finished auction")
  big_follow      net large prints (>= 2 BTC / 50 ETH, buy - sell) > 3 sd of the last day -> go with them; stop 1 a, 2R
  big_fade        the same signal, faded
  delta_div       1-h high with negative bar delta and a close in the lower half -> short (mirror); stop 0.25 a, 2R
Heat-map rules (order-book depth)
  depth_follow    bid-ask imbalance within 1 % in the top 10 % of the last 30 days -> long (bottom 10 % short), 2R on 1 a
  depth_fade      the same signal, faded
  wall_bounce     ask notional within 1 % in the top 5 % of 30 days (a sell wall) -> short; bid wall -> long; 2R on 1 a
  plus the plain correlation of imbalance with the next 1 h / 4 h return.
Pass = first 60 % mean R > 0, last 40 % mean R > 0 with t >= 2, last 40 % > 0 at 2x costs.
"""
import sys
from pathlib import Path

import numpy as np
import pandas as pd

COST = {"BTCUSDT": 0.00075, "ETHUSDT": 0.00071, "GC": ("pts", 0.145)}     # GC: CME gold, commission + 1 tick
if "--fn" in sys.argv:                                                     # gold at the FundedNext CFD cost instead
    COST["GC"] = 0.00018
HOLD = 48


def footprint(sym):
    P = sorted(Path(f"data/footprint/{sym}").glob("????-??.pkl"))
    if not P:
        return None
    B = pd.concat([pd.read_pickle(p) for p in P]).sort_index()
    num = ["vol", "buy", "trades", "big_buy", "big_sell"]
    B[num] = B[num].astype(float)                    # Databento sizes are unsigned: delta / net prints must be signed
    B["delta"] = 2 * B["buy"] - B["vol"]
    return B


def sim(o, i, side, stop, tgt, cost):
    h, l, c = o["high"], o["low"], o["close"]
    px = c[i]
    risk = (px - stop) * side
    if risk <= 0 or (tgt - px) * side <= 0 or i + 1 >= len(c):
        return None
    e = min(i + 1 + HOLD, len(c))
    hh, ll = h[i + 1:e], l[i + 1:e]
    hs = (ll <= stop) if side > 0 else (hh >= stop)
    ht = (hh >= tgt) if side > 0 else (ll <= tgt)
    js = hs.argmax() if hs.any() else len(hh)
    jt = ht.argmax() if ht.any() else len(hh)
    if js == jt == len(hh):
        ex, k = c[e - 1], e - 1
    elif js <= jt:
        ex, k = stop, i + 1 + js
    else:
        ex, k = tgt, i + 1 + jt
    cR = (cost[1] if isinstance(cost, tuple) else cost * px) / risk
    return (ex - px) * side / risk - cR, cR, k


def run_rules(sym, B, signals):
    """signals: dict rule -> list of (i, side, stop, tgt) in time order."""
    o = {k: B[k].to_numpy() for k in ("high", "low", "close")}
    rows = []
    for rule, sig in signals.items():
        busy = -1
        for i, side, stop, tgt in sig:
            if i <= busy:
                continue
            r = sim(o, i, side, stop, tgt, COST[sym])
            if r:
                rows.append(dict(symbol=sym, rule=rule, time=B.index[i], side=side, R=r[0], cost_R=r[1]))
                busy = r[2]
    return rows


def fp_signals(B):
    h, l, c, op = (B[k].to_numpy() for k in ("high", "low", "close", "open"))
    a = pd.Series(h - l).rolling(48, min_periods=24).mean().shift(1).to_numpy()
    lo12 = pd.Series(l).rolling(12).min().shift(1).to_numpy()
    hi12 = pd.Series(h).rolling(12).max().shift(1).to_numpy()
    wk = B.index.dayofweek < 5
    S = {k: [] for k in ("stacked_cont", "stacked_retest", "absorption", "exhaustion", "big_follow", "big_fade", "delta_div")}
    d = B["delta"].to_numpy()
    lv = B["lvl_avg"].to_numpy()
    pos = (c - l) / np.maximum(h - l, 1e-12)
    net = (B["big_buy"] - B["big_sell"]).to_numpy()
    sd = pd.Series(net).rolling(288, min_periods=100).std().shift(1).to_numpy()
    zones = []                                    # (expiry bar, side, level)
    for i in range(50, len(c) - 1):
        if not wk[i] or np.isnan(a[i]):
            continue
        ai = a[i]
        # stacked imbalances: continuation + remember the zone
        if B["stk_buy"].iat[i] >= 3 and d[i] > 0 and c[i] > op[i]:
            z = B["stk_buy_lo"].iat[i]
            stop = z - 0.5 * ai
            S["stacked_cont"].append((i, 1, stop, c[i] + 2 * (c[i] - stop)))
            zones.append((i + 24, 1, z))
        if B["stk_sell"].iat[i] >= 3 and d[i] < 0 and c[i] < op[i]:
            z = B["stk_sell_hi"].iat[i]
            stop = z + 0.5 * ai
            S["stacked_cont"].append((i, -1, stop, c[i] - 2 * (stop - c[i])))
            zones.append((i + 24, -1, z))
        keep = []
        for exp, side, z in zones:
            if i > exp:
                continue
            if exp - 24 < i and ((side > 0 and l[i] <= z < c[i]) or (side < 0 and h[i] >= z > c[i])):
                stop = z - side * ai
                S["stacked_retest"].append((i, side, stop, c[i] + side * 2 * abs(c[i] - stop)))
                continue
            keep.append((exp, side, z))
        zones = keep
        # absorption / exhaustion at a 1-h extreme
        if l[i] < lo12[i]:
            stop = l[i] - 0.25 * ai
            if B["low_sell"].iat[i] >= 3 * lv[i] and d[i] <= 0 and pos[i] >= 0.5:
                S["absorption"].append((i, 1, stop, c[i] + 2 * (c[i] - stop)))
            if B["low_sell"].iat[i] < 0.2 * lv[i]:
                S["exhaustion"].append((i, 1, stop, c[i] + 2 * (c[i] - stop)))
            if d[i] > 0 and pos[i] >= 0.5:
                S["delta_div"].append((i, 1, stop, c[i] + 2 * (c[i] - stop)))
        if h[i] > hi12[i]:
            stop = h[i] + 0.25 * ai
            if B["high_buy"].iat[i] >= 3 * lv[i] and d[i] >= 0 and pos[i] <= 0.5:
                S["absorption"].append((i, -1, stop, c[i] - 2 * (stop - c[i])))
            if B["high_buy"].iat[i] < 0.2 * lv[i]:
                S["exhaustion"].append((i, -1, stop, c[i] - 2 * (stop - c[i])))
            if d[i] < 0 and pos[i] <= 0.5:
                S["delta_div"].append((i, -1, stop, c[i] - 2 * (stop - c[i])))
        # time and sales: large prints
        if not np.isnan(sd[i]) and sd[i] > 0 and abs(net[i]) > 3 * sd[i]:
            side = 1 if net[i] > 0 else -1
            for rule, s in (("big_follow", side), ("big_fade", -side)):
                stop = c[i] - s * ai
                S[rule].append((i, s, stop, c[i] + s * 2 * ai))
    return S


def depth_signals(B, D):
    j = B.join(D[["imb1", "bid1", "ask1"]], how="left")
    h, l, c = (j[k].to_numpy() for k in ("high", "low", "close"))
    a = pd.Series(h - l).rolling(48, min_periods=24).mean().shift(1).to_numpy()
    win = 288 * 30
    rk = {k: j[k].rolling(win, min_periods=288 * 5).rank(pct=True).to_numpy() for k in ("imb1", "bid1", "ask1")}
    wk = j.index.dayofweek < 5
    S = {k: [] for k in ("depth_follow", "depth_fade", "wall_bounce")}
    for i in range(50, len(c) - 1):
        if not wk[i] or np.isnan(a[i]) or np.isnan(rk["imb1"][i]):
            continue
        ai = a[i]
        side = 1 if rk["imb1"][i] >= 0.9 else (-1 if rk["imb1"][i] <= 0.1 else 0)
        if side:
            S["depth_follow"].append((i, side, c[i] - side * ai, c[i] + side * 2 * ai))
            S["depth_fade"].append((i, -side, c[i] + side * ai, c[i] - side * 2 * ai))
        if rk["ask1"][i] >= 0.95:
            S["wall_bounce"].append((i, -1, c[i] + ai, c[i] - 2 * ai))
        elif rk["bid1"][i] >= 0.95:
            S["wall_bounce"].append((i, 1, c[i] - ai, c[i] + 2 * ai))
    # plain predictive power: imbalance vs next 1 h / 4 h return
    for k, n in (("1h", 12), ("4h", 48)):
        fwd = j["close"].shift(-n) / j["close"] - 1
        ok = j["imb1"].notna() & fwd.notna() & wk
        x, y = j["imb1"][ok], fwd[ok]
        cut = int(len(x) * 0.6)
        print(f"   imb1 vs next {k} return: corr all {x.corr(y):+.3f}  first60 {x.iloc[:cut].corr(y.iloc[:cut]):+.3f}  "
              f"last40 {x.iloc[cut:].corr(y.iloc[cut:]):+.3f}  (n {len(x)})")
    return S, j


def summary(T):
    out = []
    for (sym, rule), b in T.groupby(["symbol", "rule"]):
        b = b.sort_values("time")
        cut = int(len(b) * 0.6)
        f, u = b.R.iloc[:cut], b.R.iloc[cut:]
        yrs = max((b.time.iloc[-1] - b.time.iloc[0]).days / 365.25, 0.25)
        ut = u.mean() / u.std(ddof=1) * np.sqrt(len(u)) if len(u) > 2 and u.std() > 0 else 0
        out.append({"symbol": sym, "rule": rule, "trades": len(b), "tr/yr": round(len(b) / yrs), "win %": round(100 * (b.R > 0).mean(), 1),
                    "avg R": round(b.R.mean(), 3), "gross R": round((b.R + b.cost_R).mean(), 3), "first60 R": round(f.mean(), 3),
                    "unseen R": round(u.mean(), 3), "unseen t": round(ut, 2),
                    "2x cost unseen R": round((u - b.cost_R.iloc[cut:]).mean(), 3), "from": str(b.time.iloc[0])[:10]})
    S = pd.DataFrame(out)
    S["ROBUST"] = (S["first60 R"] > 0) & (S["unseen R"] > 0) & (S["unseen t"] >= 2) & (S["2x cost unseen R"] > 0)
    return S


if __name__ == "__main__":
    pd.set_option("display.width", 240)
    rows = []
    for sym in [a for a in sys.argv[1:] if not a.startswith("--")] or COST:
        B = footprint(sym)
        if B is None:
            continue
        print(sym, "footprint bars", len(B), B.index[0], "->", B.index[-1])
        rows += run_rules(sym, B, fp_signals(B))
        dp = Path(f"data/bookdepth/{sym}.pkl")
        if dp.exists():
            D = pd.read_pickle(dp)
            m1 = pd.read_pickle(f"data/zips/m1v_{sym.replace('USDT', 'USD')}.pkl").set_index("time")
            P = m1.resample("5min").agg({"open": "first", "high": "max", "low": "min", "close": "last"}).dropna()
            P = P[P.index >= D.index[0]]
            S, _ = depth_signals(P, D)
            rows += run_rules(sym, P, S)
    T = pd.DataFrame(rows)
    T.to_csv("reports/footprint_study_trades.csv", index=False)
    S = summary(T)
    S.to_csv("reports/footprint_study.csv", index=False)
    print(S.to_string(index=False))
    print("ROBUST:", int(S.ROBUST.sum()), "of", len(S))
