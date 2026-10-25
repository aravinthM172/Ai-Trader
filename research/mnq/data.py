"""Data loading, validation and bar construction for the MNQ research (all times America/New_York).

Price  HistData Nasdaq-100 1-min (cash-index CFD proxy for MNQ; no contract rolls, basis ~0.03 % vs NQ=F), UTC -> ET.
Volume Alpaca QQQ 1-min share volume, joined on the minute, used only to weight the session VWAP.
Session regular hours 09:30-16:00 ET; NYSE early-close days end at 13:00 (calendar rule: July 3 when July 4 is a
Tuesday-Friday, the day after Thanksgiving, December 24 on a weekday; QQQ prints after-hours trades, so volume alone
cannot find them).

Everything a strategy may use at a 5-min bar close is computed from minutes at or before that close:
  vwap / vsd   session VWAP of the typical price (h+l+c)/3 weighted by QQQ volume, and the volume-weighted standard
               deviation sqrt(sum v*tp^2 / sum v - vwap^2), both cumulative from 09:30
  15-min       last COMPLETED 15-min RTH bar: close, its VWAP, EMA20 of 15-min closes (rising = above the previous value),
               ADX14 (Wilder) -- RTH 15-min bars chained across sessions
  daily        previous session's RTH high / low / close; ATR14 = mean true range of the 14 previous completed sessions
"""
from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
ET = "America/New_York"


def load_config(path: Path = HERE / "config.toml") -> dict:
    with open(path, "rb") as f:
        return tomllib.load(f)


def _hm(s: str) -> int:
    h, m = s.split(":")
    return int(h) * 60 + int(m)


def early_close_days(days: pd.Index) -> set:
    """NYSE 13:00 closes in the years covered (rule-based; checked against the 2016-2026 exchange calendars)."""
    out = set()
    for y in sorted({d.year for d in days}):
        j4 = pd.Timestamp(y, 7, 4)
        if j4.dayofweek in (1, 2, 3, 4):
            out.add(pd.Timestamp(y, 7, 3))
        nov = pd.date_range(f"{y}-11-01", f"{y}-11-30")
        out.add(nov[nov.dayofweek == 3][3] + pd.Timedelta(days=1))           # day after the 4th Thursday
        d24 = pd.Timestamp(y, 12, 24)
        if d24.dayofweek < 5 and d24.dayofweek != 4:                         # Friday Dec 24 = Christmas observed
            out.add(d24)
    return out


@dataclass
class Market:
    minutes: pd.DataFrame      # RTH minutes, one row per minute present: session, mos, t, o, h, l, c, v, vwap, vsd
    bars5: pd.DataFrame        # 5-min RTH bars with causal context columns
    sessions: pd.DataFrame     # one row per session: daily levels, ATR, close minute
    quality: dict


def load_raw(cfg: dict) -> tuple[pd.DataFrame, pd.DataFrame]:
    from tools import zip_history as zh
    px = zh.load_m1("NDX100")
    px = px.assign(t=px.time.dt.tz_convert(ET)).drop(columns="time")
    q = pd.read_pickle(ROOT / "data" / "alpaca" / "QQQ_m1.pkl")[["time", "volume"]]
    q = q.assign(t=pd.to_datetime(q.time, utc=True).dt.tz_convert(ET)).drop(columns="time")
    a, b = pd.Timestamp(cfg["data"]["start"], tz=ET), pd.Timestamp(cfg["data"]["end"], tz=ET) + pd.Timedelta(days=1)
    return px[(px.t >= a) & (px.t < b)].reset_index(drop=True), q[(q.t >= a) & (q.t < b)].reset_index(drop=True)


def build(cfg: dict | None = None) -> Market:
    cfg = cfg or load_config()
    px, qv = load_raw(cfg)
    s = cfg["session"]
    open_m, close_m = _hm(s["rth_open"]), _hm(s["rth_close"])
    qual = {"price_minutes_total": int(len(px)), "duplicate_timestamps": int(px.t.duplicated().sum()),
            "bad_ohlc": int(((px.high < px.low) | (px.open > px.high) | (px.open < px.low) | (px.close > px.high)
                             | (px.close < px.low)).sum())}
    px = px.drop_duplicates("t")
    mod = px.t.dt.hour * 60 + px.t.dt.minute
    px = px[(mod >= open_m) & (mod < close_m) & (px.t.dt.dayofweek < 5)].copy()
    px["session"] = px.t.dt.tz_localize(None).dt.normalize()
    px["mos"] = (px.t.dt.hour * 60 + px.t.dt.minute - open_m).astype(int)
    qv = qv.drop_duplicates("t")
    qmod = qv.t.dt.hour * 60 + qv.t.dt.minute
    qv = qv[(qmod >= open_m) & (qmod < close_m)]
    px = px.merge(qv.rename(columns={"volume": "v"}), on="t", how="left")
    px["v"] = px.v.fillna(0.0).astype(float)

    # sessions: exchange open (QQQ RTH volume), enough price minutes; early closes end at 13:00
    g = px.groupby("session")
    sess = pd.DataFrame({"n_min": g.size(), "qqq_vol": g.v.sum(),
                         "vol_after_1305": px[px.mos >= _hm("13:05") - open_m].groupby("session").v.sum()}).fillna(0.0)
    early = early_close_days(sess.index)
    sess["close_mos"] = np.where(sess.index.isin(early) | (sess.vol_after_1305 <= 0), _hm("13:00") - open_m,
                                 close_m - open_m)
    keep = (sess.qqq_vol > 0) & (sess.n_min >= np.where(sess.close_mos < close_m - open_m,
                                                       0.75 * sess.close_mos, s["min_rth_minutes"]))
    qual.update(sessions_in_range=int(len(sess)), sessions_no_qqq_volume=int((sess.qqq_vol <= 0).sum()),
                sessions_too_few_minutes=int(((sess.qqq_vol > 0) & ~keep).sum()), early_close_sessions=int(
                    ((sess.close_mos < close_m - open_m) & keep).sum()))
    sess = sess[keep].copy()
    px = px[px.session.isin(sess.index)]
    px = px[px.mos < px.session.map(sess.close_mos)].reset_index(drop=True)
    expected = sess.close_mos.sum()
    qual.update(rth_minutes_expected=int(expected), rth_minutes_present=int(len(px)),
                rth_minutes_missing_pct=round(100 * (1 - len(px) / expected), 3),
                minutes_without_qqq_volume_pct=round(100 * float((px.v <= 0).mean()), 3),
                zero_range_minutes_pct=round(100 * float((px.high == px.low).mean()), 3))

    # causal session VWAP + volume-weighted standard deviation
    tp = (px.high + px.low + px.close) / 3.0
    gk = px.session
    cv = px.v.groupby(gk).cumsum()
    cpv = (px.v * tp).groupby(gk).cumsum()
    cpv2 = (px.v * tp * tp).groupby(gk).cumsum()
    px["vwap"] = np.where(cv > 0, cpv / cv.where(cv > 0), np.nan)
    px["vsd"] = np.sqrt(np.clip(np.where(cv > 0, cpv2 / cv.where(cv > 0), np.nan) - px.vwap ** 2, 0, None))
    px = px.rename(columns={"open": "o", "high": "h", "low": "l", "close": "c"})
    px["gi"] = np.arange(len(px))

    # daily RTH levels
    g = px.groupby("session")
    day = pd.DataFrame({"open": g.o.first(), "high": g.h.max(), "low": g.l.min(), "close": g.c.last(),
                        "first_mos": g.mos.first()})
    day = day.join(sess[["close_mos"]])
    pc = day.close.shift()
    tr = np.maximum(day.high - day.low, np.maximum((day.high - pc).abs(), (day.low - pc).abs()))
    day["prev_high"], day["prev_low"], day["prev_close"] = day.high.shift(), day.low.shift(), pc
    day["atr14_prev"] = tr.rolling(14).mean().shift()          # 14 previous COMPLETED sessions, known at today's open
    day["sma50_prev"] = day.close.rolling(50).mean().shift()
    day["atr_rank_prev"] = day.atr14_prev.rolling(252, min_periods=60).rank(pct=True)
    qual["sessions_used"] = int(len(day))
    qual["first_session"], qual["last_session"] = str(day.index[0].date()), str(day.index[-1].date())

    bars5 = _bars(px, 5)
    b15 = _bars(px, 15)
    b15 = _ema_adx(b15)
    bars5 = _attach_15(bars5, b15)
    return Market(px, bars5, day, qual)


def _bars(px: pd.DataFrame, n: int) -> pd.DataFrame:
    k = px.mos // n
    g = px.groupby([px.session, k])
    b = pd.DataFrame({"o": g.o.first(), "h": g.h.max(), "l": g.l.min(), "c": g.c.last(), "vwap": g.vwap.last(),
                      "vsd": g.vsd.last(), "first_gi": g.gi.first(), "last_gi": g.gi.last(), "last_mos": g.mos.last()})
    b.index.names = ["session", "k"]
    b = b.reset_index()
    b["start_mos"], b["end_mos"] = b.k * n, (b.k + 1) * n           # bar covers [start, end) minutes of the session
    return b


def _ema_adx(b: pd.DataFrame, n_ema: int = 20, n_adx: int = 14) -> pd.DataFrame:
    c, h, l = b.c.to_numpy(), b.h.to_numpy(), b.l.to_numpy()
    b["ema20"] = pd.Series(c).ewm(span=n_ema, adjust=False).mean().to_numpy()
    up, dn = np.diff(h, prepend=h[0]), -np.diff(l, prepend=l[0])
    pdm, mdm = np.where((up > dn) & (up > 0), up, 0.0), np.where((dn > up) & (dn > 0), dn, 0.0)
    pc = np.concatenate([[c[0]], c[:-1]])
    tr = np.maximum(h - l, np.maximum(np.abs(h - pc), np.abs(l - pc)))
    w = lambda x: pd.Series(x).ewm(alpha=1 / n_adx, adjust=False).mean().to_numpy()
    atr = w(tr)
    pdi, mdi = 100 * w(pdm) / np.where(atr > 0, atr, np.nan), 100 * w(mdm) / np.where(atr > 0, atr, np.nan)
    dx = 100 * np.abs(pdi - mdi) / np.where(pdi + mdi > 0, pdi + mdi, np.nan)
    b["adx14"] = w(np.nan_to_num(dx))
    b["ema_rising"] = b.ema20 > b.ema20.shift()
    return b


def _attach_15(b5: pd.DataFrame, b15: pd.DataFrame) -> pd.DataFrame:
    """For each 5-min bar: the last 15-min bar of the same session that has COMPLETED at the 5-min bar's close."""
    key = b15.set_index(["session", "end_mos"])[["c", "vwap", "ema_rising", "adx14"]]
    key.columns = ["c15", "vwap15", "ema15_rising", "adx15"]
    end15 = (b5.end_mos // 15) * 15                                      # completed 15-min bar end at/before close
    idx = pd.MultiIndex.from_arrays([b5.session, end15])
    ctx = key.reindex(idx).reset_index(drop=True)
    return pd.concat([b5.reset_index(drop=True), ctx], axis=1)


def split_sessions(day: pd.DataFrame, cfg: dict) -> dict[str, pd.Index]:
    s = day.index
    n = len(s)
    a = int(n * cfg["split"]["development"])
    b = int(n * (cfg["split"]["development"] + cfg["split"]["validation"]))
    return {"development": s[:a], "validation": s[a:b], "test": s[b:]}


def quality_report(m: Market, cfg: dict) -> pd.DataFrame:
    """Data checks + an independent comparison of RTH daily returns with Yahoo NQ=F futures closes."""
    q = dict(m.quality)
    try:
        y = pd.read_csv(ROOT / "data" / "us_idx" / "yahoo_NQ_F.csv")
        y["d"] = pd.to_datetime(y.iloc[:, 0]).dt.tz_localize(None).dt.normalize()
        y = y.set_index("d")["close"]
        both = pd.concat([m.sessions.close.pct_change(), y.pct_change()], axis=1, join="inner").dropna()
        q["rth_close_vs_NQF_daily_return_corr"] = round(float(both.corr().iloc[0, 1]), 4)
        q["NQF_comparison_days"] = int(len(both))
    except Exception as e:                                                  # noqa: BLE001
        q["NQF_comparison"] = f"unavailable: {e}"
    q["contract_rolls"] = "not applicable: cash-index proxy (no back-adjustment, no roll jumps)"
    q["bid_ask"] = "not available (OHLC only): spread + slippage modelled as ticks in config.costs"
    return pd.DataFrame({"check": list(q), "value": [str(v) for v in q.values()]})
