"""Performance metrics (all after costs) for a trade log over a set of sessions."""
from __future__ import annotations

import numpy as np
import pandas as pd
from scipy import stats


def _dd(x: np.ndarray) -> float:
    eq = np.cumsum(x)
    return float(np.max(np.maximum.accumulate(np.r_[0.0, eq])[1:] - eq)) if len(x) else 0.0


def _streak(x: np.ndarray) -> int:
    best = cur = 0
    for v in x:
        cur = cur + 1 if v <= 0 else 0
        best = max(best, cur)
    return best


def summary(t: pd.DataFrame, sessions: pd.Index, rth_minutes: float) -> dict:
    """One row of metrics.  t = traded rows (net_usd, R, dir, hold_min, session, contracts, entry_time)."""
    n_days = len(sessions)
    months = max(n_days / 21.0, 1e-9)
    if len(t) == 0:
        return {"trades": 0, "trading days": n_days}
    net = t.net_usd.to_numpy()
    wins, losses = net[net > 0], net[net <= 0]
    daily = t.groupby("session").net_usd.sum().reindex(sessions, fill_value=0.0)
    monthly = daily.groupby(daily.index.to_period("M")).sum()
    r = t.R.to_numpy()
    tt = stats.ttest_1samp(r, 0.0, alternative="greater") if len(r) > 2 else None
    top = np.sort(net)[::-1][: max(1, int(np.ceil(0.05 * len(net))))]
    return {
        "trades": len(t), "long": int((t.dir > 0).sum()), "short": int((t.dir < 0).sum()),
        "win %": round(100 * len(wins) / len(net), 1),
        "gross profit $": round(float(wins.sum()), 0), "gross loss $": round(float(losses.sum()), 0),
        "net profit $": round(float(net.sum()), 0),
        "profit factor": round(float(wins.sum() / -losses.sum()), 3) if losses.sum() < 0 else np.inf,
        "avg trade $": round(float(net.mean()), 2), "avg winner $": round(float(wins.mean()), 2) if len(wins) else 0.0,
        "avg loser $": round(float(losses.mean()), 2) if len(losses) else 0.0,
        "expectancy R": round(float(np.nanmean(r)), 4), "t-stat R": round(float(tt.statistic), 2) if tt else np.nan,
        "p (mean R>0)": round(float(tt.pvalue), 4) if tt else np.nan,
        "max drawdown $": round(_dd(net), 0), "max daily-equity drawdown $": round(_dd(daily.to_numpy()), 0),
        "longest losing streak": _streak(net), "avg hold min": round(float(t.hold_min.mean()), 1),
        "trading days": n_days, "trades / month": round(len(t) / months, 2),
        "worst day $": round(float(daily.min()), 0), "worst month $": round(float(monthly.min()), 0),
        "best month $": round(float(monthly.max()), 0), "losing months %": round(100 * float((monthly < 0).mean()), 1),
        "exposure %": round(100 * float(t.hold_min.sum()) / rth_minutes, 2) if rth_minutes else np.nan,
        "contracts / month": round(float(t.contracts.sum()) / months, 1),
        "top 5 % trades share of net %": round(100 * float(top.sum() / net.sum()), 1) if net.sum() > 0 else np.nan,
        "net without top 5 % $": round(float(net.sum() - top.sum()), 0),
        "long R": round(float(t[t.dir > 0].R.mean()), 4) if (t.dir > 0).any() else np.nan,
        "short R": round(float(t[t.dir < 0].R.mean()), 4) if (t.dir < 0).any() else np.nan,
    }


def by_group(t: pd.DataFrame, key: pd.Series) -> pd.DataFrame:
    g = t.groupby(key)
    return pd.DataFrame({"trades": g.size(), "net $": g.net_usd.sum().round(0), "avg R": g.R.mean().round(4),
                         "win %": (100 * g.net_usd.apply(lambda x: (x > 0).mean())).round(1)})


def regimes(t: pd.DataFrame, sessions: pd.DataFrame) -> pd.DataFrame:
    """Causal regimes known at the session open: volatility tercile (ATR14 rank over the previous year) and trend
    (previous close more than 2 ATR from its 50-day average = trending)."""
    day = sessions.reindex(t.session)
    vol = pd.cut(day.atr_rank_prev.to_numpy(), [0, 1 / 3, 2 / 3, 1.0], labels=["low vol", "mid vol", "high vol"])
    trend = np.where((day.prev_close - day.sma50_prev).abs() / day.atr14_prev > 2, "trending", "range")
    a = by_group(t, pd.Series(np.asarray(vol, dtype=object), index=t.index).fillna("n/a")).assign(kind="volatility")
    b = by_group(t, pd.Series(trend, index=t.index)).assign(kind="trend")
    return pd.concat([a, b]).rename_axis("regime").reset_index()


def monthly(t: pd.DataFrame, sessions: pd.Index) -> pd.Series:
    daily = t.groupby("session").net_usd.sum().reindex(sessions, fill_value=0.0)
    return daily.groupby(daily.index.to_period("M")).sum()


def block_bootstrap_dd(t: pd.DataFrame, sessions: pd.Index, seed: int, paths: int = 5000, block: int = 10) -> dict:
    """Max drawdown and longest losing streak (in days) over resampled day blocks of the same length."""
    rng = np.random.default_rng(seed)
    daily = t.groupby("session").net_usd.sum().reindex(sessions, fill_value=0.0).to_numpy()
    n = len(daily)
    if n < block * 2:
        return {}
    starts = np.arange(n - block + 1)
    dds, streaks = np.empty(paths), np.empty(paths)
    for p in range(paths):
        idx = np.concatenate([np.arange(s, s + block) for s in rng.choice(starts, n // block + 1)])[:n]
        x = daily[idx]
        dds[p] = _dd(x)
        streaks[p] = _streak(x[x != 0])
    return {"bootstrap max DD $ median": round(float(np.median(dds)), 0),
            "bootstrap max DD $ p95": round(float(np.percentile(dds, 95)), 0),
            "bootstrap losing-day streak p95": int(np.percentile(streaks, 95))}
