"""
github Jakeschincariol/day-trader-skill, replicated rule for rule (owner 2026-10-25: "backtest the strategy, it is tested
10k times").  Rules read from trader-entry/entry.py, trader-exit, trader-scanner/scan.py, trader-timemachine/timemachine.py:
  entry   LONG only; 5-min bars New York time; opening range = first 15 min (09:30, 09:35, 09:40 bars); trigger = first
          completed bar after it that CLOSES above the range high (a wick is not a trigger); entries 09:45-15:30.
          Optional volume filter: trigger bar volume >= X x the average opening-range bar volume.
  exit    stop at the opening-range midpoint, target 1R, flat by 15:55 (stop checked before target in every bar).
  scanner (pre-market, daily closes only, price >= $5, volume >= 1M): breakout_20d, bull_flag, reclaim_ma20, oversold
          (RSI14 < 30), oversold_bounce.
  time machine  10,000 replays, seed 19: from the entry bar to 16:00, bar i is drawn from slot i +- 2 of the previous
          ~60 full sessions as ratios to the prior close; stop before target; verdict = target share of decided paths
          minus the break-even share 1 / (1 + R) (< 5 pts coin flip, 5-15 leans, >= 15 strong).
    python -m backtest.day_trader_skill_test
Parts
  A  the exact rule on long real history: NDX100 / SPX500 / XAUUSD (HistData 1-min, 2010 on, futures costs: commission
     + 1 tick) and BTCUSD / ETHUSD (Binance, FundedNext costs), weekdays, the same 09:30-16:00 New York session.
     Variants: target 1R / 2R, stop midpoint / far side of the range.
  B  its home market: S&P 500 stocks, Yahoo 5-min for the last 60 days (exactly the data the repo uses) + daily bars for
     the scanner; cost 0.03 % round trip (spread + slippage, $0 commission).  ORB on every stock-day, and only on stocks
     the scanner flagged that morning.
  C  the Time Machine itself: for each trade, 10,000 replays from that day's own prior sessions; does its prediction
     (lean target / coin flip / lean stop) line up with what the trade then did?
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

FUT_PTS = {"NDX100": 0.475, "SPX500": 0.34, "XAUUSD": 0.145}
CRYPTO = {"BTCUSD": 0.00075, "ETHUSD": 0.00071}
STOCK_COST = 0.0003
N_SIM, SEED, WINDOW = 10_000, 19, 2
STOCKS = Path("data/us_stocks")


# ---------------------------------------------------------------- data
def sessions_from_utc(d: pd.DataFrame, vol: bool = False) -> dict:
    """5-min bars 09:30-15:55 New York -> {date: array (78, 5) o h l c v}; full sessions only."""
    et = d.index.tz_convert("America/New_York")
    m = et.hour * 60 + et.minute
    keep = (m >= 570) & (m < 960) & (et.dayofweek < 5)
    d = d[keep].copy()
    d["slot"] = ((m[keep] - 570) // 5).astype(int)
    d["date"] = et[keep].date
    if "volume" not in d:
        d["volume"] = 0.0
    g = d.groupby(["date", "slot"]).agg(open=("open", "first"), high=("high", "max"), low=("low", "min"),
                                        close=("close", "last"), volume=("volume", "sum"))
    out = {}
    for date, b in g.groupby(level=0):
        if len(b) == 78:
            out[date] = b.to_numpy(float)
    return out


def load_long(sym):
    if sym in CRYPTO:
        d = pd.read_pickle(f"data/zips/m1v_{sym}.pkl")
        d = d.set_index("time")[["open", "high", "low", "close", "vol"]].rename(columns={"vol": "volume"})
    else:
        d = pd.read_pickle(f"data/zips/m1_{sym}.pkl").set_index("time")[["open", "high", "low", "close"]]
    return sessions_from_utc(d)


# ---------------------------------------------------------------- the rule
def orb(b, tgt_r=1.0, stop_mode="mid", vol_x=0.0):
    """Returns (entry_slot, entry, stop, target, exit_px, outcome) or None."""
    hi, lo = b[:3, 1].max(), b[:3, 2].min()
    for k in range(3, 72):                                   # bar closes by 15:30
        if b[k, 3] > hi:
            if vol_x and b[:3, 4].mean() > 0 and b[k, 4] < vol_x * b[:3, 4].mean():
                return None
            e = b[k, 3]
            stop = (hi + lo) / 2 if stop_mode == "mid" else lo
            risk = e - stop
            if risk <= 0:
                return None
            tgt = e + tgt_r * risk
            for j in range(k + 1, 77):                       # flat at the 15:55 open = 15:50 close
                if b[j, 2] <= stop:
                    return k, e, stop, tgt, stop, "stop"
                if b[j, 1] >= tgt:
                    return k, e, stop, tgt, tgt, "target"
            return k, e, stop, tgt, b[76, 3], "flat"
    return None


def trades(ses: dict, cost, tgt_r=1.0, stop_mode="mid", vol_x=0.0, flags=None):
    rows = []
    for date, b in ses.items():
        if flags is not None and date not in flags:
            continue
        r = orb(b, tgt_r, stop_mode, vol_x)
        if r is None:
            continue
        k, e, stop, tgt, ex, why = r
        risk = e - stop
        c = cost(e) / risk
        rows.append(dict(date=date, slot=k, entry=e, stop=stop, tgt=tgt, outcome=why, R=(ex - e) / risk - c, cost_R=c))
    return pd.DataFrame(rows)


def stats(t: pd.DataFrame, name: str) -> dict:
    if len(t) < 5:
        return {"test": name, "trades": len(t)}
    t = t.sort_values("date")
    cut = int(len(t) * 0.6)
    u = t.R.iloc[cut:]
    tt = lambda x: round(float(x.mean() / x.std(ddof=1) * np.sqrt(len(x))), 2) if len(x) > 2 and x.std() > 0 else 0.0
    return {"test": name, "trades": len(t), "win %": round(100 * (t.R > 0).mean(), 1),
            "target %": round(100 * (t.outcome == "target").mean(), 1), "avg R": round(t.R.mean(), 3),
            "t": tt(t.R), "first60 R": round(t.R.iloc[:cut].mean(), 3), "last40 R": round(u.mean(), 3), "last40 t": tt(u),
            "2x cost R": round((t.R - t.cost_R).mean(), 3)}


# ---------------------------------------------------------------- scanner (daily closes before the session)
def rsi(c, n=14):
    d = np.diff(c)
    up, dn = np.clip(d, 0, None), np.clip(-d, 0, None)
    au, ad = up[:n].mean(), dn[:n].mean()
    out = [np.nan] * (n + 1)
    for i in range(n, len(d)):
        au = (au * (n - 1) + up[i]) / n
        ad = (ad * (n - 1) + dn[i]) / n
        out.append(100 - 100 / (1 + au / ad) if ad > 0 else 100.0)
    return np.array(out[: len(c)])


def scanner_flags(daily: pd.DataFrame) -> dict:
    """{setup: set(dates)} -- a setup on close of day d is tradable on the next session."""
    et = daily.index.tz_convert("America/New_York").date
    c, v = daily.close.to_numpy(float), daily.volume.to_numpy(float)
    r = rsi(c)
    flags = {k: set() for k in ("breakout_20d", "bull_flag", "reclaim_ma20", "oversold", "oversold_bounce")}
    for i in range(21, len(c) - 1):
        nxt = et[i + 1]
        last = c[i]
        if last < 5 or v[i] < 1_000_000:
            continue
        if last > c[i - 20:i].max():
            flags["breakout_20d"].add(nxt)
        if i >= 16 and c[i - 5] / c[i - 15] - 1 > 0.10 and (c[i - 4:i + 1].max() - c[i - 4:i + 1].min()) / last < 0.05:
            flags["bull_flag"].add(nxt)
        ma20, ma20p = c[i - 19:i + 1].mean(), c[i - 20:i].mean()
        if c[i - 1] < ma20p and last > ma20:
            flags["reclaim_ma20"].add(nxt)
        if r[i] < 30:
            flags["oversold"].add(nxt)
        if r[i - 1] < 30 and last > c[i - 1]:
            flags["oversold_bounce"].add(nxt)
    return flags


# ---------------------------------------------------------------- time machine
def time_machine(prior: list, k: int, e: float, stop: float, tgt: float, seed=SEED):
    """prior: list of (78, 5) arrays (previous full sessions).  Returns share target-first, stop-first."""
    P = np.stack(prior)                                          # S x 78 x 5
    prev = P[:, :-1, 3]
    ratio = P[:, 1:, :4] / prev[:, :, None]                      # S x 77 x (o h l c) vs prior bar close, slots 1..77
    rng = np.random.default_rng(seed)
    m = 77 - k
    if m <= 0:
        return np.nan, np.nan
    slots = np.clip(np.arange(k + 1, 78)[None, :] + rng.integers(-WINDOW, WINDOW + 1, (N_SIM, m)), 1, 77) - 1
    sess = rng.integers(0, len(P), (N_SIM, m))
    R = ratio[sess, slots]                                       # N x m x 4
    px = e * np.cumprod(R[:, :, 3], axis=1)
    base = np.concatenate([np.full((N_SIM, 1), e), px[:, :-1]], axis=1)
    hs, ls = base * R[:, :, 1], base * R[:, :, 2]
    s_hit, t_hit = ls <= stop, hs >= tgt
    js = np.where(s_hit.any(1), s_hit.argmax(1), m)
    jt = np.where(t_hit.any(1), t_hit.argmax(1), m)
    tf = (jt < js).mean()
    sf = ((js <= jt) & (js < m)).mean()
    return tf, sf


def tm_check(ses: dict, cost, sample=None, lookback=59):
    dates = sorted(ses)
    rows = []
    idx = range(lookback, len(dates)) if sample is None else sample
    for i in idx:
        b = ses[dates[i]]
        r = orb(b)
        if r is None:
            continue
        k, e, stop, tgt, ex, why = r
        prior = [ses[d] for d in dates[max(0, i - lookback):i]]
        if len(prior) < 20:
            continue
        tf, sf = time_machine(prior, k, e, stop, tgt)
        risk = e - stop
        gap = 100 * (tf / (tf + sf) - 0.5) if tf + sf > 0 else np.nan        # break-even share at 1R = 50 %
        rows.append(dict(date=dates[i], tm_target=tf, tm_stop=sf, gap=gap, outcome=why,
                         R=(ex - e) / risk - cost(e) / risk))
    return pd.DataFrame(rows)


def tm_table(T: pd.DataFrame, name: str):
    T = T.dropna(subset=["gap"]).copy()
    T["time machine says"] = pd.cut(T.gap, [-100, -15, -5, 5, 15, 100],
                                    labels=["strong stop", "leans stop", "coin flip", "leans target", "strong target"])
    g = T.groupby("time machine says", observed=True)
    out = g.agg(trades=("R", "size"), predicted_target=("tm_target", "mean"),
                actual_target=("outcome", lambda s: (s == "target").mean()), avg_R=("R", "mean")).round(3)
    print(f"\nC) Time Machine vs reality -- {name} ({len(T)} trades, {N_SIM:,} replays each)")
    print(out.to_string())
    print("   correlation of its prediction with the trade's R:", round(T.gap.corr(T.R), 3))


# ---------------------------------------------------------------- main
def main():
    pd.set_option("display.width", 220)
    res = []
    long = {}
    for sym in ("NDX100", "SPX500", "XAUUSD", "BTCUSD", "ETHUSD"):
        ses = load_long(sym)
        long[sym] = ses
        cost = (lambda p, s=sym: CRYPTO[s] * p) if sym in CRYPTO else (lambda p, s=sym: FUT_PTS[s])
        for tr, sm in ((1.0, "mid"), (2.0, "mid"), (1.0, "far"), (2.0, "far")):
            res.append(dict(stats(trades(ses, cost, tr, sm), f"{sym} ORB {tr:.0f}R stop {sm}"),
                            since=str(min(ses))[:4], **({"repo default": "<<"} if (tr, sm) == (1.0, "mid") else {})))
    print("A) the exact rule on long real history (long only, 09:30 New York session)")
    print(pd.DataFrame(res).fillna("").to_string(index=False))

    # B: S&P 500 stocks, the repo's own data
    files = sorted((STOCKS / "5m").glob("*.pkl"))
    if files:
        allt, flagged = [], {k: [] for k in ("breakout_20d", "bull_flag", "reclaim_ma20", "oversold", "oversold_bounce")}
        volx = []
        stock_ses = {}
        for f in files:
            d5 = pd.read_pickle(f)
            ses = sessions_from_utc(d5)
            if not ses:
                continue
            stock_ses[f.stem] = ses
            cost = lambda p: STOCK_COST * p
            t = trades(ses, cost)
            allt.append(t.assign(ticker=f.stem))
            volx.append(trades(ses, cost, vol_x=1.5).assign(ticker=f.stem))
            dp = STOCKS / "1d" / f.name
            if dp.exists():
                fl = scanner_flags(pd.read_pickle(dp))
                for k, ds in fl.items():
                    flagged[k].append(t[t.date.isin(ds)].assign(ticker=f.stem))
        A = pd.concat(allt, ignore_index=True)
        rows = [stats(A, "all S&P 500 stock-days"), stats(pd.concat(volx), "with volume filter 1.5x")]
        anyf = []
        for k, parts in flagged.items():
            x = pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()
            anyf.append(x)
            rows.append(stats(x, f"scanner: {k}"))
        rows.append(stats(pd.concat(anyf).drop_duplicates(["ticker", "date"]), "scanner: any setup"))
        print(f"\nB) its home market: {len(stock_ses)} S&P 500 stocks, Yahoo 5-min, "
              f"{min(A.date)} -> {max(A.date)} (repo default rule: 1R, stop at the range midpoint)")
        print(pd.DataFrame(rows).to_string(index=False))
        # C on stocks: every stock-day with >= 20 prior sessions in the 60-day window
        T = []
        for tk, ses in stock_ses.items():
            T.append(tm_check(ses, lambda p: STOCK_COST * p, lookback=59).assign(ticker=tk))
        tm_table(pd.concat(T, ignore_index=True), "S&P 500 stocks")
    # C on index futures: last 3 years
    for sym in ("NDX100", "SPX500"):
        ses = long[sym]
        dates = sorted(ses)
        start = next(i for i, d in enumerate(dates) if d >= pd.Timestamp("2023-10-01").date())
        tm_table(tm_check(ses, lambda p, s=sym: FUT_PTS[s], sample=range(start, len(dates))), f"{sym} 2023-10 -> 2026-10")


if __name__ == "__main__":
    main()
