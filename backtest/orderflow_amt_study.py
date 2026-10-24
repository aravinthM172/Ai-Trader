"""
Order-flow / auction-market / opening-range study on 1-minute data (owner 2026-10-24: "HVN, imbalance levels, heavy
absorption, ORB, order-flow SMC, ICT, heat maps, gamma exposure, time and sales, footprint, delta, VWAP, auction market
theory, volume and market profile, github day-trader-skill, VWAP and midpoint").
    python -m backtest.orderflow_amt_study            (writes reports/orderflow_amt_study.csv)
Data   NDX100 / SPX500 / XAUUSD: HistData 1-min (no volume -> TPO profile = minutes at price, VWAP = TWAP).
       BTCUSD / ETHUSD: Binance 1-min klines WITH volume and taker-buy volume -> real volume profile, VWAP, delta (buy -
       sell aggressor volume per minute = the footprint total; Binance aggTrades would only split it further by price).
Session (New York time, DST aware): indices + crypto 09:30-16:00, gold COMEX day 08:20-13:30; crypto weekdays only
(FundedNext has no weekend crypto bars).  Flat 5 min before the session end.  One trade per rule per session.
Rules (stop / target in R; signals use bars <= the entry bar only; stop first if stop and target hit in one bar):
  orb15_skill  github Jakeschincariol/day-trader-skill: 15-min opening range, first 5-min close beyond it, stop at the
               range midpoint, target 1R (and 2R), flat at the end.
  ib_break     initial balance (first 60 min), first 5-min close beyond it, stop IB midpoint, target 1R / 2R.
  amt_80       Dalton 80 % rule: open outside the previous value area, two 30-min closes back inside -> trade to the
               far edge of the value area, stop beyond the session extreme on the open side.
  amt_accept   value-area acceptance: two 30-min closes beyond the previous VAH (VAL) -> go with it, stop back inside.
  poc_fade     first touch of the previous session POC (the highest-volume node) -> fade, stop 0.25 ATR, 1R / 2R.
  hvn_lvn      price leaves a previous-session HVN through a low-volume node (LVN) -> go with it toward the next HVN.
  vwap_mid     at 10:30 (gold 09:20) price above VWAP and above the previous-session midpoint -> buy the first VWAP
               touch (mirror for sells), stop 0.3 ATR, 2R.
  vwap_band    touch of the 2-sigma VWAP band after the first hour -> fade back to VWAP, stop 0.3 ATR beyond.
  absorption   crypto: new 60-min low, minute volume >= 4x the 60-min average, delta <= -30 % of volume (heavy selling)
               but the bar closes in its upper half -> buy (mirror), stop 0.05 ATR past the bar, 2R.
  cvd_div      crypto: new session high after the first 90 min with session cumulative delta BELOW its value at the
               previous high -> sell (mirror), stop 0.3 ATR, 2R.
  stacked_imb  crypto: three 1-min bars in a row with taker-buy share >= 75 % (3:1 imbalance) and rising closes -> buy
               (mirror), stop 0.3 ATR, 2R.
  of_sweep     order-flow SMC: price takes the previous-session low, then within 5 min a bar closes back above it with
               positive delta (crypto) / any close back inside (others) -> buy toward the previous POC (mirror).
Not testable here: gamma exposure (needs daily options open interest history), heat maps (order-book history),
true price-level footprint imbalances (aggTrades by price; the per-minute delta above is the aggregate of it).
Already failed earlier (not repeated): ICT CHoCH / FVG / kill zones, NY-open PO3 + SMT, daily volume profile fades,
H1 taker flow, VWAP fade on gold M1-M15, NY / London ORB on gold.
Pass (same as all_pairs_verified): first 60 % mean R > 0, last 40 % mean R > 0 with t >= 2, last 40 % > 0 at 2x costs.
"""
import io
import sys
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd

Z = Path("data/zips")
OUT = Path("reports/orderflow_amt_study.csv")
COST = {"BTCUSD": 0.00075, "ETHUSD": 0.00071, "XAUUSD": 0.00018, "NDX100": 0.00008, "SPX500": 0.00008}
# --futures: round trip in price points = commission ~$4.5 (EUR/GBP 4, HK$30) / point value + 1 tick slippage
# (NQ ES GC SI CL 6E 6B FDAX Z CAC FESX NKD HSI SPI); USDJPY (6J) as a fraction of price
FUT = {"NDX100": 0.475, "SPX500": 0.34, "XAUUSD": 0.145, "XAGUSD": 0.0059, "USOUSD": 0.0145, "UKOUSD": 0.0145,
       "EURUSD": 0.000086, "GBPUSD": 0.000172, "USDJPY": ("frac", 0.00013), "GER30": 0.66, "UK100": 0.95,
       "FRA40": 0.95, "EUSTX50": 1.45, "JP225": 5.9, "HK50": 1.6, "AUS200": 1.2}
FUTURES = "--futures" in sys.argv
# exchange regular session: (time zone, start, end) in local minutes of day; default New York 09:30-16:00
SESSION = {"XAUUSD": ("America/New_York", 500, 810), "XAGUSD": ("America/New_York", 505, 805),
           "USOUSD": ("America/New_York", 540, 870), "UKOUSD": ("Europe/London", 480, 1170),
           "EURUSD": ("America/New_York", 500, 900), "GBPUSD": ("America/New_York", 500, 900),
           "USDJPY": ("America/New_York", 500, 900), "GER30": ("Europe/Berlin", 540, 1050),
           "FRA40": ("Europe/Paris", 540, 1050), "EUSTX50": ("Europe/Berlin", 540, 1050),
           "UK100": ("Europe/London", 480, 990), "JP225": ("Asia/Tokyo", 540, 900),
           "HK50": ("Asia/Hong_Kong", 570, 960), "AUS200": ("Australia/Sydney", 600, 960)}
CRYPTO = {"BTCUSD": "BTCUSDT", "ETHUSD": "ETHUSDT"}


def cost_pts(sym, px):
    if not FUTURES:
        return COST[sym] * px
    f = FUT[sym]
    return f[1] * px if isinstance(f, tuple) else f


def load(sym):
    if sym not in CRYPTO:
        d = pd.read_pickle(Z / f"m1_{sym}.pkl")
        d["vol"] = 1.0
        d["tbv"] = np.nan
        return d
    cache = Z / f"m1v_{sym}.pkl"
    if cache.exists():
        return pd.read_pickle(cache)
    parts = []
    for f in sorted((Z / "binance" / CRYPTO[sym]).glob("*.zip")):
        with zipfile.ZipFile(f) as zf:
            raw = zf.read(zf.namelist()[0])
        d = pd.read_csv(io.BytesIO(raw), header=None, usecols=[0, 1, 2, 3, 4, 5, 9],
                        names=["t", "open", "high", "low", "close", "vol", "tbv"])
        d = d[pd.to_numeric(d["t"], errors="coerce").notna()].astype(float)
        unit = "us" if d["t"].iloc[0] > 1e14 else "ms"
        d["time"] = pd.to_datetime(d["t"].astype("int64"), unit=unit, utc=True)
        parts.append(d[["time", "open", "high", "low", "close", "vol", "tbv"]])
    d = pd.concat(parts, ignore_index=True)
    d.to_pickle(cache)
    return d


def sessions(sym, d):
    tz, s0, s1 = SESSION.get(sym, ("America/New_York", 570, 960))
    et = d["time"].dt.tz_convert(tz)
    m = (et.dt.hour * 60 + et.dt.minute).to_numpy()
    keep = (m >= s0) & (m < s1 - 5)
    if sym in CRYPTO:
        keep &= et.dt.dayofweek.to_numpy() < 5
    d = d[keep].assign(m=m[keep], date=et[keep].dt.date.to_numpy())
    out = []
    for date, g in d.groupby("date", sort=True):
        if len(g) < 0.8 * (s1 - 5 - s0) or g.m.iloc[0] > s0 + 2:
            continue
        out.append((date, {k: g[k].to_numpy() for k in ("m", "open", "high", "low", "close", "vol", "tbv")}))
    return out, s0


def profile(g, atr):
    """Minutes (or volume) at price -> POC, VAH, VAL, bin centres, histogram."""
    tp = (g["high"] + g["low"] + g["close"]) / 3
    step = atr / 30
    lo = tp.min()
    idx = ((tp - lo) / step).astype(int)
    hist = np.bincount(idx, weights=g["vol"])
    poc = int(hist.argmax())
    a = b = poc
    tot, acc = hist.sum(), hist[poc]
    while acc < 0.7 * tot:
        up = hist[b + 1] if b + 1 < len(hist) else -1
        dn = hist[a - 1] if a > 0 else -1
        if up >= dn:
            b += 1
            acc += up
        else:
            a -= 1
            acc += dn
    ctr = lo + (np.arange(len(hist)) + 0.5) * step
    return dict(poc=ctr[poc], vah=ctr[b] + step / 2, val=ctr[a] - step / 2, ctr=ctr, hist=hist)


def sim(g, i, side, stop, tgt):
    """Enter at close of bar i; returns (R gross, risk) or None."""
    px = g["close"][i]
    risk = (px - stop) * side
    if risk <= 0 or (tgt - px) * side <= 0:
        return None
    h, l = g["high"][i + 1:], g["low"][i + 1:]
    if len(h) == 0:
        return None
    hs = (l <= stop) if side > 0 else (h >= stop)
    ht = (h >= tgt) if side > 0 else (l <= tgt)
    js = hs.argmax() if hs.any() else len(h)
    jt = ht.argmax() if ht.any() else len(h)
    if js == len(h) and jt == len(h):
        ex = g["close"][-1]
    elif js <= jt:
        ex = stop
    else:
        ex = tgt
    return (ex - px) * side / risk, risk, px


def run(sym):
    d = load(sym)
    ses, s0 = sessions(sym, d)
    has_flow = sym in CRYPTO
    rows = []
    rng = []
    prev = None
    for date, g in ses:
        h, l, c, m, v = g["high"], g["low"], g["close"], g["m"], g["vol"]
        rng.append(h.max() - l.min())
        if prev is None or len(rng) < 15:
            prev = g
            continue
        atr = float(np.mean(rng[-15:-1]))
        pp = profile(prev, atr)
        p_hi, p_lo = prev["high"].max(), prev["low"].min()
        p_mid = (p_hi + p_lo) / 2
        t = m - s0
        n = len(c)
        trades = []

        def add(rule, i, side, stop, tgt):
            if i is None or i >= n - 1:
                return
            if abs(c[i] - stop) < 0.05 * atr:
                return
            r = sim(g, i, side, stop, tgt)
            if r:
                R, risk, px = r
                trades.append((rule, side, R, cost_pts(sym, px) / risk))

        five = np.where(t % 5 == 4)[0]
        thirty = np.where(t % 30 == 29)[0]

        # opening range (15) + initial balance (60): first 5-min close beyond, stop at the midpoint
        for rule, span in (("orb15_skill", 15), ("ib_break", 60)):
            k = t < span
            if k.sum() < span * 0.8:
                continue
            hi, lo = h[k].max(), l[k].min()
            mid = (hi + lo) / 2
            for i in five[t[five] >= span]:
                if c[i] > hi or c[i] < lo:
                    side = 1 if c[i] > hi else -1
                    risk = (c[i] - mid) * side
                    for tr in (1, 2):
                        add(f"{rule}_{tr}R", i, side, mid, c[i] + side * tr * risk)
                    break

        # AMT: 80 % rule and value-area acceptance (30-min closes)
        op = g["open"][0]
        vah, val, poc = pp["vah"], pp["val"], pp["poc"]
        if op > vah or op < val:
            side = -1 if op > vah else 1
            inside = (c[thirty] < vah) & (c[thirty] > val)
            for j in range(1, len(thirty)):
                if inside[j] and inside[j - 1]:
                    i = thirty[j]
                    ext = h[: i + 1].max() if side < 0 else l[: i + 1].min()
                    add("amt_80", i, side, ext + (0.05 * atr) * (-side), val if side < 0 else vah)
                    break
        for side, lvl in ((1, vah), (-1, val)):
            beyond = (c[thirty] - lvl) * side > 0
            for j in range(1, len(thirty)):
                if beyond[j] and beyond[j - 1]:
                    i = thirty[j]
                    stop = lvl - side * 0.25 * atr
                    add("amt_accept_2R", i, side, stop, c[i] + side * 2 * abs(c[i] - stop))
                    break

        # previous POC (highest-volume node): first touch -> fade
        touch = np.where((l <= poc) & (h >= poc))[0]
        if len(touch) and touch[0] > 0:
            i = touch[0]
            side = 1 if c[i - 1] > poc else -1
            stop = poc - side * 0.25 * atr
            for tr in (1, 2):
                add(f"poc_fade_{tr}R", i, side, stop, c[i] + side * tr * abs(c[i] - stop))

        # HVN -> LVN: close through a low-volume node next to the POC -> run to the next HVN
        hist, ctr = pp["hist"], pp["ctr"]
        if len(hist) > 10:
            sm = np.convolve(hist, np.ones(3) / 3, mode="same")
            lvn = [k for k in range(2, len(sm) - 2) if sm[k] < 0.25 * sm.max() and sm[k] <= sm[k - 1] and sm[k] <= sm[k + 1]]
            hvn = [k for k in range(1, len(sm) - 1) if sm[k] >= 0.6 * sm.max() and sm[k] >= sm[k - 1] and sm[k] >= sm[k + 1]]
            done = False
            for i in five:
                if done:
                    break
                for k in lvn:
                    lv = ctr[k]
                    if i > 0 and (c[i] - lv) * (c[i - 5 if i >= 5 else 0] - lv) < 0:
                        side = 1 if c[i] > lv else -1
                        nxt = [ctr[q] for q in hvn if (ctr[q] - c[i]) * side > 0.1 * atr]
                        if nxt:
                            tgt = min(nxt) if side > 0 else max(nxt)
                            add("hvn_lvn", i, side, lv - side * 0.25 * atr, tgt)
                            done = True
                            break

        # VWAP (volume weighted for crypto, time weighted otherwise) + previous-session midpoint
        tp = (h + l + c) / 3
        cv = np.cumsum(v)
        vw = np.cumsum(tp * v) / cv
        sd = np.sqrt(np.maximum(np.cumsum(v * tp * tp) / cv - vw * vw, 0))
        k0 = np.searchsorted(t, 60)
        if k0 < n - 1:
            side = 1 if (c[k0] > vw[k0] and c[k0] > p_mid) else (-1 if (c[k0] < vw[k0] and c[k0] < p_mid) else 0)
            if side:
                hit = np.where(((l <= vw) if side > 0 else (h >= vw)) & (np.arange(n) > k0))[0]
                if len(hit):
                    i = hit[0]
                    stop = c[i] - side * 0.3 * atr
                    add("vwap_mid_2R", i, side, stop, c[i] + side * 0.6 * atr)
            band = np.where((np.arange(n) > k0) & ((h >= vw + 2 * sd) | (l <= vw - 2 * sd)))[0]
            if len(band):
                i = band[0]
                side = -1 if h[i] >= vw[i] + 2 * sd[i] else 1
                add("vwap_band", i, side, c[i] - side * 0.3 * atr, vw[i])

        # order-flow SMC: sweep of the previous session low / high, quick reclaim
        for side, lvl in ((1, p_lo), (-1, p_hi)):
            sw = np.where((l < lvl) if side > 0 else (h > lvl))[0]
            if len(sw):
                j = sw[0]
                ext = l[j:j + 6].min() if side > 0 else h[j:j + 6].max()
                for i in range(j, min(j + 6, n - 1)):
                    back = (c[i] - lvl) * side > 0
                    flow = (2 * g["tbv"][i] - v[i]) * side > 0 if has_flow else True
                    if back and flow:
                        stop = ext - side * 0.05 * atr
                        add("of_sweep_poc", i, side, stop, poc)
                        add("of_sweep_2R", i, side, stop, c[i] + side * 2 * abs(c[i] - stop))
                        break

        if has_flow:
            delta = 2 * g["tbv"] - v
            share = np.where(v > 0, g["tbv"] / np.maximum(v, 1e-12), 0.5)
            av = pd.Series(v).rolling(60, min_periods=30).mean().shift(1).to_numpy()
            ar = pd.Series(h - l).rolling(60, min_periods=30).mean().shift(1).to_numpy()
            lo60 = pd.Series(l).rolling(60, min_periods=30).min().shift(1).to_numpy()
            hi60 = pd.Series(h).rolling(60, min_periods=30).max().shift(1).to_numpy()
            pos = (c - l) / np.maximum(h - l, 1e-12)
            big = v >= 4 * av
            longs = np.where(big & (l < lo60) & (delta <= -0.3 * v) & (pos >= 0.5))[0]
            shorts = np.where(big & (h > hi60) & (delta >= 0.3 * v) & (pos <= 0.5))[0]
            for side, idx in ((1, longs), (-1, shorts)):
                if len(idx):
                    i = idx[0]
                    stop = (l[i] if side > 0 else h[i]) - side * 0.05 * atr
                    add("absorption_2R", i, side, stop, c[i] + side * 2 * abs(c[i] - stop))
            cvd = np.cumsum(delta)
            run_hi, run_lo, cvd_hi, cvd_lo = h[0], l[0], cvd[0], cvd[0]
            done = set()
            for i in range(1, n - 1):
                if h[i] > run_hi:
                    if t[i] >= 90 and cvd[i] < cvd_hi and -1 not in done:
                        add("cvd_div_2R", i, -1, c[i] + 0.3 * atr, c[i] - 0.6 * atr)
                        done.add(-1)
                    run_hi, cvd_hi = h[i], cvd[i]
                if l[i] < run_lo:
                    if t[i] >= 90 and cvd[i] > cvd_lo and 1 not in done:
                        add("cvd_div_2R", i, 1, c[i] - 0.3 * atr, c[i] + 0.6 * atr)
                        done.add(1)
                    run_lo, cvd_lo = l[i], cvd[i]
            for side in (1, -1):
                ok = (share >= 0.75) if side > 0 else (share <= 0.25)
                ok3 = ok[2:] & ok[1:-1] & ok[:-2] & ((c[2:] - c[1:-1]) * side > 0) & ((c[1:-1] - c[:-2]) * side > 0)
                idx = np.where(ok3 & (v[2:] >= np.nan_to_num(av[2:])))[0]
                if len(idx):
                    i = idx[0] + 2
                    add("stacked_imb_2R", i, side, c[i] - side * 0.3 * atr, c[i] + side * 0.6 * atr)

        for rule, side, R, cR in trades:
            rows.append(dict(symbol=sym, date=date, rule=rule, side=side, R=R - cR, cost_R=cR))
        prev = g
    return pd.DataFrame(rows)


def summary(T):
    out = []
    for (sym, rule), b in T.groupby(["symbol", "rule"]):
        b = b.sort_values("date")
        n = len(b)
        cut = int(n * 0.6)
        f, u = b.R.iloc[:cut], b.R.iloc[cut:]
        yrs = max((pd.Timestamp(b.date.iloc[-1]) - pd.Timestamp(b.date.iloc[0])).days / 365.25, 0.5)
        ut = u.mean() / u.std(ddof=1) * np.sqrt(len(u)) if len(u) > 2 and u.std() > 0 else 0
        out.append({"symbol": sym, "rule": rule, "trades": n, "tr/yr": round(n / yrs, 1),
                    "win %": round(100 * (b.R > 0).mean(), 1), "avg R": round(b.R.mean(), 3),
                    "first60 R": round(f.mean(), 3), "unseen R": round(u.mean(), 3), "unseen t": round(ut, 2),
                    "2x cost unseen R": round((u - b.cost_R.iloc[cut:]).mean(), 3),
                    "since": str(b.date.iloc[0])[:4]})
    S = pd.DataFrame(out)
    S["ROBUST"] = (S["first60 R"] > 0) & (S["unseen R"] > 0) & (S["unseen t"] >= 2) & (S["2x cost unseen R"] > 0)
    return S


if __name__ == "__main__":
    syms = [a for a in sys.argv[1:] if not a.startswith("--")] or list(FUT if FUTURES else COST)
    tag = "_fut" if FUTURES else ""
    if "--report" in sys.argv:
        parts = [pd.read_csv(f, parse_dates=["date"]) for f in sorted(Path("reports").glob(f"orderflow_amt_trades{tag}_*.csv"))]
        S = summary(pd.concat(parts, ignore_index=True))
        S.to_csv(f"reports/orderflow_amt_study{tag}.csv", index=False)
        pd.set_option("display.width", 220)
        print(S[S["unseen R"] > 0].sort_values("unseen t", ascending=False).head(30).to_string(index=False))
        print("\nROBUST:", int(S.ROBUST.sum()), "of", len(S))
        print(S[S.ROBUST].to_string(index=False))
        sys.exit()
    parts = []
    for s in syms:
        T = run(s)
        T.to_csv(f"reports/orderflow_amt_trades{tag}_{s}.csv", index=False)
        print(s, len(T), "trades", flush=True)
        parts.append(T)
    S = summary(pd.concat(parts, ignore_index=True))
    S.to_csv(OUT, index=False)
    pd.set_option("display.width", 220)
    print(S.sort_values(["symbol", "unseen R"], ascending=[True, False]).to_string(index=False))
    print("\nROBUST:", int(S.ROBUST.sum()))
