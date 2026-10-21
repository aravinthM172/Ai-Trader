"""
Bot 2 -- the swing book (owner 2026-10-22).  Six swing rules on H4 / D1 bars that passed the verified-data tests
(backtest/all_pairs_verified, bot2_validation, bot2_golive_check), run by execution/swing_bot.py beside the live H1 bot.

  G_pb    XAUUSD H4  ema20_pullback          stop 1 ATR   / target 6 ATR
  G_macd  XAUUSD H4  macd_zero_trend         stop 2 ATR   / target 6 ATR
  G_dc    XAUUSD D1  donchian55_breakout     stop 1 ATR   / target 3 ATR   (owner 2026-10-22; was 1.5 / 4: +0.48R ->
                                             +0.70R/trade since 2018; 1 / 3 on the other rules cut them, so not used)
  N_rsi2  NDX100 D1  rsi2_trend_dip          stop 2 ATR   / target 4 ATR   } one US-index dip trade at a time
  S_rsi2  SPX500 D1  rsi2_trend_dip          stop 2 ATR   / target 4 ATR   }  (slot "us_dip")
  E_rr    ETHUSD D1  role reversal + daily EMA200 side, stop under the retest (0.5-3 ATR), target 3R

Bars are built from the broker's H1 bars in UTC (H4 = 00/04/08/12/16/20 UTC, D1 = UTC day), as in the backtests.  The rule
code is a copy of backtest/strategy_round7.rules and backtest/role_reversal_test.signals (tests/test_swing_book.py checks
they agree on the full history).  Trade rules copied from backtest/strategy_round5._run: entry at the next bar's open;
stop and target are price LEVELS fixed at the signal bar; skip when the risk at the entry price is outside 0.5-6 ATR or the
target is closer than 0.5 x the risk; time exit at the open of the bar `hold` bars after the entry bar.
Dropped after the go-live check: E_200 (ETH SMA200 cross needs weekend bars, which FundedNext does not have).
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from strategy.btc_features import _atr

MIN_RISK_ATR, MAX_RISK_ATR, MIN_RR = 0.5, 6.0, 0.5
HOLD = {"H4": 48, "D1": 20}
FREQ = {"H4": "4h", "D1": "1D"}
RR_ARM = {"H4": 12, "D1": 10}


@dataclass(frozen=True)
class Component:
    name: str
    symbol: str
    tf: str
    rule: str
    sl_atr: float | None          # None: the rule sets its own stop (role reversal)
    tp: float                     # ATR multiple, or R multiple when sl_atr is None
    slot: str                     # components sharing a slot hold at most one position together
    magic: int


COMPONENTS = [
    Component("G_pb", "XAUUSD", "H4", "ema20_pullback", 1.0, 6.0, "G_pb", 27_100_001),
    Component("G_macd", "XAUUSD", "H4", "macd_zero_trend", 2.0, 6.0, "G_macd", 27_100_002),
    Component("G_dc", "XAUUSD", "D1", "donchian55_breakout", 1.0, 3.0, "G_dc", 27_100_003),
    Component("N_rsi2", "NDX100", "D1", "rsi2_trend_dip", 2.0, 4.0, "us_dip", 27_100_004),
    Component("S_rsi2", "SPX500", "D1", "rsi2_trend_dip", 2.0, 4.0, "us_dip", 27_100_005),
    Component("E_rr", "ETHUSD", "D1", "rr_trend", None, 3.0, "E_rr", 27_100_006),
]
BY_MAGIC = {c.magic: c for c in COMPONENTS}


# -- indicators (same formulas as backtest/strategy_round7) --------------------------------------
def atr(h, l, c, n=14):
    return _atr(h, l, c, n)[0]


def sma(x, n): return pd.Series(x).rolling(n).mean().to_numpy()
def ema(x, n): return pd.Series(x).ewm(span=n, adjust=False).mean().to_numpy()
def wilder(x, n): return pd.Series(x).ewm(alpha=1 / n, adjust=False).mean().to_numpy()
def hi(x, n): return pd.Series(x).rolling(n).max().to_numpy()
def lo(x, n): return pd.Series(x).rolling(n).min().to_numpy()
def prev(x, k=1): return np.concatenate([np.full(k, np.nan), x[:-k]])


def rsi(c, n):
    d = np.diff(c, prepend=c[0])
    up, dn = wilder(np.maximum(d, 0), n), wilder(np.maximum(-d, 0), n)
    return 100 - 100 / (1 + up / np.where(dn > 0, dn, np.nan))


def cross_up(a, b):
    return (a > b) & (prev(a) <= prev(b))


# -- bars ---------------------------------------------------------------------------------------------
def build_bars(h1: pd.DataFrame, tf: str) -> pd.DataFrame:
    """H4 / D1 bars from UTC H1 bars (time = bar start).  Every bar, including the one still forming."""
    t = pd.to_datetime(h1["time"], utc=True)
    g = h1.assign(time=t).groupby(t.dt.floor(FREQ[tf]))
    return pd.DataFrame({"time": g.time.first().index, "open": g.open.first().values, "high": g.high.max().values,
                         "low": g.low.min().values, "close": g.close.last().values}).reset_index(drop=True)


def split_forming(bars: pd.DataFrame, now: pd.Timestamp, tf: str) -> tuple[pd.DataFrame, pd.Series | None]:
    """(completed bars, forming bar or None).  A bar is complete once its period has ended."""
    end = bars.time + pd.Timedelta(FREQ[tf])
    done = bars[end <= now].reset_index(drop=True)
    forming = bars[end > now]
    return done, (forming.iloc[-1] if len(forming) else None)


# -- rules ---------------------------------------------------------------------------------------------
def rule_signals(p: pd.DataFrame, rule: str) -> tuple[np.ndarray, np.ndarray]:
    """(buy, sell) booleans per bar, first bar of a run only (as the backtests)."""
    o, h, l, c = (p[k].to_numpy(float) for k in ("open", "high", "low", "close"))
    if rule == "ema20_pullback":
        e20, e50, e200 = ema(c, 20), ema(c, 50), ema(c, 200)
        buy = (c > e50) & (e50 > e200) & (l <= e20) & (c > e20) & (c > o)
        sell = (c < e50) & (e50 < e200) & (h >= e20) & (c < e20) & (c < o)
    elif rule == "macd_zero_trend":
        macd, e200 = ema(c, 12) - ema(c, 26), ema(c, 200)
        buy, sell = cross_up(macd, 0 * c) & (c > e200), cross_up(0 * c, macd) & (c < e200)
    elif rule == "donchian55_breakout":
        buy, sell = c > prev(hi(h, 55)), c < prev(lo(l, 55))
    elif rule == "rsi2_trend_dip":
        r2, s200 = rsi(c, 2), sma(c, 200)
        buy, sell = (r2 < 10) & (c > s200), (r2 > 90) & (c < s200)
    else:
        raise ValueError(rule)
    buy, sell = np.nan_to_num(buy.astype(float)) > 0, np.nan_to_num(sell.astype(float)) > 0
    return buy & ~np.concatenate([[False], buy[:-1]]), sell & ~np.concatenate([[False], sell[:-1]])


def daily_side(p: pd.DataFrame) -> np.ndarray:
    dc = p.set_index("time").close.resample("1D").last().dropna()
    side = np.sign(dc - dc.ewm(span=200, adjust=False).mean()).shift(1)
    return side.reindex(p.time.dt.floor("1D")).to_numpy()


def rr_signals(p: pd.DataFrame, tf: str) -> tuple[np.ndarray, np.ndarray]:
    """Role reversal with the daily EMA200 side (backtest/role_reversal_test.signals, trend=True): (direction, risk)."""
    h, l, c = (p[k].to_numpy(float) for k in ("high", "low", "close"))
    n = len(c)
    A = atr(h, l, c, 14)
    hi50, lo50 = prev(hi(h, 50)), prev(lo(l, 50))
    side = daily_side(p)
    d, stop = np.zeros(n, np.int64), np.full(n, np.nan)
    armed = None
    for i in range(55, n):
        if armed and i - armed[2] > RR_ARM[tf]:
            armed = None
        if armed:
            dr, lev, st, ext = armed
            ext = min(ext, l[i]) if dr > 0 else max(ext, h[i])
            armed = (dr, lev, st, ext)
            if dr > 0 and l[i] <= lev + 0.25 * A[i] and c[i] > lev:
                d[i], stop[i] = 1, ext - 0.1 * A[i]
                armed = None
            elif dr < 0 and h[i] >= lev - 0.25 * A[i] and c[i] < lev:
                d[i], stop[i] = -1, ext + 0.1 * A[i]
                armed = None
            continue
        if c[i] > hi50[i] and side[i] > 0:
            armed = (1, hi50[i], i, l[i])
        elif c[i] < lo50[i] and side[i] < 0:
            armed = (-1, lo50[i], i, h[i])
    risk = np.where(d != 0, d * (c - stop), np.nan)
    return d, np.clip(risk, 0.5 * A, 3.0 * A)


def plans(p: pd.DataFrame, comp: Component) -> pd.DataFrame:
    """Every signal in `p` (completed bars): time, dir, stop, target, atr -- stop / target are price levels."""
    h, l, c = (p[k].to_numpy(float) for k in ("high", "low", "close"))
    A = atr(h, l, c, 14)
    if comp.rule == "rr_trend":
        d, risk = rr_signals(p, comp.tf)
        stop, tgt = c - d * risk, c + d * comp.tp * risk
    else:
        buy, sell = rule_signals(p, comp.rule)
        d = np.where(buy, 1, np.where(sell, -1, 0))
        stop, tgt = c - d * comp.sl_atr * A, c + d * comp.tp * A
    i = np.flatnonzero(d != 0)
    return pd.DataFrame({"time": p.time.to_numpy()[i], "dir": d[i], "stop": stop[i], "target": tgt[i], "atr": A[i],
                         "close": c[i]})


def last_signal(done: pd.DataFrame, comp: Component) -> dict | None:
    """The signal on the LAST completed bar, or None."""
    if len(done) < 260:
        return None
    s = plans(done, comp)
    if s.empty or s.time.iloc[-1] != done.time.iloc[-1]:
        return None
    r = s.iloc[-1]
    if not np.isfinite(r.stop) or not np.isfinite(r.target) or not (r.atr > 0):
        return None
    return {"bar": pd.Timestamp(r.time), "dir": int(r.dir), "stop": float(r.stop), "target": float(r.target),
            "atr": float(r.atr)}


def entry_ok(direction: int, entry: float, stop: float, target: float, atr_: float) -> tuple[bool, str]:
    """The backtest's entry filter, at the real entry price."""
    risk = direction * (entry - stop)
    if not (atr_ > 0) or risk < MIN_RISK_ATR * atr_:
        return False, f"stop too close ({risk / atr_:.2f} ATR < {MIN_RISK_ATR})" if atr_ > 0 else "no ATR"
    if risk > MAX_RISK_ATR * atr_:
        return False, f"stop too far ({risk / atr_:.2f} ATR > {MAX_RISK_ATR})"
    if direction * (target - entry) < MIN_RR * risk:
        return False, "target already (nearly) reached"
    return True, "ok"


def bars_since(bars: pd.DataFrame, opened: pd.Timestamp, tf: str) -> int:
    """How many bars have STARTED after the bar the position was opened in (the forming bar counts)."""
    start = pd.Timestamp(opened).floor(FREQ[tf])
    return int((bars.time > start).sum())
