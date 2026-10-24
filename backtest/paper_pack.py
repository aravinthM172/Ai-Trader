"""
White-paper anomalies + comparative (SMT) divergence (owner 2026-10-22: "white papers, TradingView ideas, indicators ... all
timeframes").  Same exits as the grid (stop / target in ATR) but each rule keeps the holding time its paper uses.

Papers (rules as published, timed in the exchange's own clock; signals use bars <= j only):
  intraday_momentum   Gao, Han, Li, Zhou (JFE 2018): sign of (first 30 min of the cash session vs previous cash close)
                      -> trade the last 30 min.  M5 / M15 only, indices with a cash session.
  overnight_long      buy the cash close, hold to the next cash open (overnight-return anomaly).  H1 and below.
  pre_fomc_drift      Lucca and Moench (JF 2015): long the 24 h before a scheduled FOMC statement (14:00 New York).
                      US and European indices (the paper finds it in DAX, FTSE, CAC too) + gold for comparison.
  tsmom_12m           Moskowitz, Ooi, Pedersen (JFE 2012): at each month end go with the sign of the 12-month return, hold a month.
  halloween_long      Bouman and Jacobsen (AER 2002): long from the end of October to the end of April, month by month.
  high52_breakout     George and Hwang (JF 2004): close above the prior 52-week high -> buy (mirror: 52-week low -> sell).
  opex_week_long      Stivers and Sun: long the week ending on the third Friday (options expiration).
  pre_holiday_long    Ariel (1990) / Lakonishok-Smidt: long the last session before a US federal holiday (US indices).
  smt_divergence_N    ICT "SMT": market makes a new N-bar low while its partner does not -> BUY (mirror SELL), N = 10 / 20 / 50.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
from pandas.tseries.holiday import USFederalHolidayCalendar

from backtest import all_pairs_verified as ap
from backtest import full_reassessment as fr
from backtest import strategy_round5 as r5
from backtest.btc_strategies import base_atr
from backtest.strategy_round7 import hi, lo, prev

ROOT = Path(__file__).resolve().parents[1]
SESSION = {"SPX500": ("America/New_York", "09:30", "16:00"), "US30": ("America/New_York", "09:30", "16:00"),
           "NDX100": ("America/New_York", "09:30", "16:00"), "US2000": ("America/New_York", "09:30", "16:00"),
           "GER30": ("Europe/Berlin", "09:00", "17:30"), "FRA40": ("Europe/Paris", "09:00", "17:30"),
           "EUSTX50": ("Europe/Berlin", "09:00", "17:30"), "UK100": ("Europe/London", "08:00", "16:30"),
           "JP225": ("Asia/Tokyo", "09:00", "15:00"), "HK50": ("Asia/Hong_Kong", "09:30", "16:00"),
           "AUS200": ("Australia/Sydney", "10:00", "16:00")}
US = ("SPX500", "US30", "NDX100", "US2000")
FOMC_MARKETS = US + ("GER30", "FRA40", "EUSTX50", "UK100", "XAUUSD")
PARTNER = {"SPX500": "NDX100", "NDX100": "SPX500", "US30": "SPX500", "GER30": "EUSTX50", "FRA40": "EUSTX50",
           "EUSTX50": "GER30", "UK100": "EUSTX50", "USOUSD": "UKOUSD", "UKOUSD": "USOUSD", "XAGUSD": "XAUUSD",
           "XAUUSD": "XAGUSD", "JP225": "HK50", "HK50": "JP225", "BTCUSD": "ETHUSD", "ETHUSD": "BTCUSD"}
TF_MIN = {"M5": 5, "M15": 15, "H1": 60, "H4": 240, "D1": 1440}


def fomc_times() -> pd.DatetimeIndex:
    days = sorted(p.stem for p in (ROOT / "data" / "fomc_statements").glob("*.txt"))
    return pd.DatetimeIndex([pd.Timestamp(f"{d[:4]}-{d[4:6]}-{d[6:]} 14:00", tz="America/New_York") for d in days]).tz_convert("UTC")


def _mask(n):
    return np.zeros(n, bool)


def paper_rules(p: pd.DataFrame, sym: str, tf: str) -> dict:
    """name -> (buy, sell, hold in bars)."""
    t = pd.DatetimeIndex(p.time)
    t = t.tz_localize("UTC") if t.tz is None else t.tz_convert("UTC")
    o, h, l, c = (p[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    n, step = len(c), TF_MIN[tf]
    R = {}
    if tf == "D1":
        m = t.to_period("M")
        month_end = np.append(m[1:] != m[:-1], False)
        r12 = c / prev(c, 252) - 1
        R["tsmom_12m"] = (month_end & (r12 > 0), month_end & (r12 < 0), 21)
        nxt = np.append(t.month[1:], 0)
        R["halloween_long"] = (month_end & np.isin(nxt, [11, 12, 1, 2, 3, 4]), _mask(n), 21)
        R["high52_breakout"] = (c > prev(hi(h, 252)), c < prev(lo(l, 252)), 20)
        fri = t.dayofweek == 4
        dom = t.day
        R["opex_week_long"] = (fri & (dom >= 8) & (dom <= 14), _mask(n), 5)       # Friday one week before the 3rd Friday
        if sym in US:                                   # holidays are known in advance -> no lookahead
            days = pd.DatetimeIndex(t.normalize().tz_localize(None))
            hol = USFederalHolidayCalendar().holidays(days.min(), days.max() + pd.Timedelta(days=10))
            nxt = days[1:].append(pd.DatetimeIndex([days[-1] + pd.Timedelta(days=1)]))
            pre = np.array([((hol > x) & (hol < y)).any() for x, y in zip(days, nxt)])   # session j is the last before a holiday
            R["pre_holiday_long"] = (np.append(pre[1:], False), _mask(n), 1)            # buy the close before it, hold it
        if sym in FOMC_MARKETS:
            fd = fomc_times().normalize()
            nxt_day = pd.DatetimeIndex(np.append(t.normalize()[1:], t.normalize()[-1:] + pd.Timedelta(days=1)))
            R["pre_fomc_drift"] = (np.isin(nxt_day, fd), _mask(n), 1)
        return R
    end = t + pd.Timedelta(minutes=step)                    # bar close time
    if sym in FOMC_MARKETS and step <= 240:
        ft = fomc_times()
        sig = np.isin(end, ft - pd.Timedelta(hours=24)) if step <= 60 else np.isin(end.floor("4h"), (ft - pd.Timedelta(hours=24)).floor("4h"))
        R["pre_fomc_drift"] = (sig, _mask(n), max(1, 24 * 60 // step))
    if sym in SESSION and step <= 60:
        tz, op, cl = SESSION[sym]
        loc_end = end.tz_convert(tz)
        hm = loc_end.strftime("%H:%M")
        open_m = int(op[:2]) * 60 + int(op[3:])
        close_m = int(cl[:2]) * 60 + int(cl[3:])
        at_close = (hm == cl) & (loc_end.dayofweek < 5)
        night = (24 * 60 - (close_m - open_m)) // step
        R["overnight_long"] = (at_close, _mask(n), max(1, night))
        if step <= 30:
            f30 = f"{(open_m + 30) // 60:02d}:{(open_m + 30) % 60:02d}"
            l30 = f"{(close_m - 30) // 60:02d}:{(close_m - 30) % 60:02d}"
            day = loc_end.normalize()
            close_px = pd.Series(np.where(at_close, c, np.nan)).ffill().shift(1)          # previous cash close
            first = pd.Series(np.where(hm == f30, c, np.nan))
            ref = pd.Series(np.where(hm == f30, close_px, np.nan))
            first_ret = pd.Series(np.where(hm == f30, (first - ref) / ref, np.nan))
            # carry today's first-half-hour return forward within the same local day only
            key = pd.Series(day)
            fr_day = first_ret.groupby(key).transform(lambda v: v.ffill())
            at_l30 = (hm == l30) & (loc_end.dayofweek < 5)
            R["intraday_momentum"] = (at_l30 & (fr_day.to_numpy() > 0), at_l30 & (fr_day.to_numpy() < 0), max(1, 30 // step))
    return R


def _sim(p, buy, sell, hold, tf, cf):
    o, h, l, c = (p[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    A = base_atr(h, l, c, 14)
    buy, sell = np.asarray(buy, bool), np.asarray(sell, bool)
    out = {}
    for sl, tp in ap.EXITS[tf]:
        s = r5._put(r5._sig(len(c)), buy, sell, c - sl * A, c + sl * A, c + tp * A, c - tp * A)
        t = r5.simulate_piece(p, dict(s, hold=hold), dict(cost_frac=cf, swap_long=0.0, swap_short=0.0))
        if len(t):
            out[(sl, tp)] = t
    return out


def fam_paper(df, tf, cf, sym):
    res = {}
    for p in ([df] if tf == "D1" else [p for p in fr.segments(df) if len(p) > 300]):
        p = p.reset_index(drop=True)
        with np.errstate(all="ignore"):
            rs = paper_rules(p, sym, tf)
        for name, (buy, sell, hold) in rs.items():
            for (sl, tp), t in _sim(p, buy, sell, hold, tf, cf).items():
                res.setdefault(f"{name} sl{sl:g} tp{tp:g}", []).append(t)
    return {k: pd.concat(v, ignore_index=True) for k, v in res.items()}


def fam_smt(df, tf, cf, sym, partner: pd.DataFrame | None):
    if partner is None:
        return {}
    def utc(x):
        x = pd.DatetimeIndex(pd.to_datetime(x))
        x = x.tz_localize("UTC") if x.tz is None else x.tz_convert("UTC")
        return x.tz_localize(None)
    q = pd.DataFrame({"high": partner.high.to_numpy(float), "low": partner.low.to_numpy(float)}, index=utc(partner.time))
    if tf == "D1":
        q.index = q.index.normalize()
    q = q[~q.index.duplicated(keep="last")].sort_index()
    res = {}
    for p in ([df] if tf == "D1" else [p for p in fr.segments(df) if len(p) > 300]):
        key = utc(p.time)
        if tf == "D1":
            key = key.normalize()
        inside = (key >= q.index.min()) & (key <= q.index.max())           # only the period both markets have
        p, key = p[inside].reset_index(drop=True), key[inside]
        if len(p) < 300:
            continue
        ph = q.high.reindex(key).to_numpy(float)
        pl = q.low.reindex(key).to_numpy(float)
        if np.isfinite(ph).mean() < 0.3:                                  # partner may only have cash hours
            continue
        ph = pd.Series(ph).ffill(limit=1).to_numpy()
        pl = pd.Series(pl).ffill(limit=1).to_numpy()
        h, l = p.high.to_numpy(float), p.low.to_numpy(float)
        for N in (10, 20, 50):
            hh, ll, oh, ol = prev(hi(h, N)), prev(lo(l, N)), prev(hi(ph, N)), prev(lo(pl, N))
            ok = np.isfinite(oh) & np.isfinite(ol) & np.isfinite(ph) & np.isfinite(pl)
            buy = ok & (l < ll) & ~(pl < ol)
            sell = ok & (h > hh) & ~(ph > oh)
            buy, sell = buy & ~np.concatenate([[False], buy[:-1]]), sell & ~np.concatenate([[False], sell[:-1]])
            for (sl, tp), t in _sim(p, buy, sell, ap.HOLD[tf], tf, cf).items():
                res.setdefault(f"smt_divergence_{N} sl{sl:g} tp{tp:g}", []).append(t)
    return {k: pd.concat(v, ignore_index=True) for k, v in res.items()}
