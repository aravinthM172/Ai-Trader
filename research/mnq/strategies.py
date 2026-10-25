"""The five predefined MNQ strategies.  PRE-REGISTERED definitions (fixed before any result was seen, 2026-10-25):

General   5-min RTH bars (bar k covers minutes [5k, 5k+5) after 09:30).  A signal is evaluated at a bar's CLOSE using only
          that bar and earlier ones; the order is a market entry at the OPEN OF THE NEXT 5-MIN BAR (its first minute).
          Signals only on bars ending at or before the last-entry time (15:00, or close - 60 min on early-close days).
          One position at a time per strategy (a signal while in a trade is skipped).  1 tick = 0.25 index points.
A  ORB    OR = high / low of 09:30-09:44:59 (bars 0-2).  From the 09:45 bar: long = close > OR high and close > VWAP;
          short = close < OR low and close < VWAP.  First qualifying bar of the day only (max 1 trade / day).
          Stop: "signal candle swing" = lowest low (long) / highest high (short) of the signal bar and the 2 bars before
          it, -/+ 1 tick.  Target 1.5 R from the fill.
B  VWAP   Trend (last COMPLETED 15-min bar): long = 15-min close > its VWAP and EMA20(15-min) rising (> previous value);
   pull-  short = reverse.  Pullback = a 5-min bar whose low <= its VWAP (long) / high >= its VWAP (short).  Signal =
   back   a 5-min close back above VWAP (long) with a pullback bar within the last L bars incl. the signal bar (L = 3).
          Stop: extreme of the bars from the first pullback bar in that window to the signal bar, -/+ 1 tick.  One entry
          per pullback: a new signal needs a pullback bar AFTER the previous signal bar.  Max 2 trades / day.  1.5 R.
C  PDH /  Breakout bar b: close > previous-session RTH high with the previous close <= it (b = 0: today's open <= it).
   PDL    Retest = one of the next 3 bars (b+1..b+3, never b itself) whose low <= the level and whose close > it; a close
   retest <= the level before that cancels.  Entry next bar's open.  Stop: lowest low of bars b+1..retest -/+ 1 tick.
          Each level once per day (max 1 long + 1 short).  1.5 R.
D  Gap    gap = (today's 09:30 open - previous RTH close) / ATR14 of the 14 previous completed sessions; long only on a
          gap >= +0.25 ATR, short on <= -0.25.  From the 09:45 bar: long = close > OR high and close > VWAP (short reverse).
          Stop = OR low - 1 tick (long) / OR high + 1 tick.  "Unacceptable risk" = stop farther than 0.75 x ATR14 from the
          signal close -> skip.  Max 1 trade / day.  1.5 R.
E  VWAP   Only when ADX14 of the last completed 15-min bar < 20.  Bands = VWAP +- 2 x the volume-weighted standard
   mean   deviation (data.py).  Long = a bar that closes back above the lower band after reaching it (its low <= band or
   rev.   the previous close < band); short mirror on the upper band.  Stop = signal bar low - 1 tick (high + 1 tick).
          Target = session VWAP at the signal bar's close (fixed level, known at entry); the trade is skipped if the fill
          is already at / past it.  Max 3 trades / day.
Variants allowed in the development / validation stages (declared here, nothing else is tuned):
  A: swing window 1 bar; target 2.0 R      B: L = 5      C: retest touch tolerance 2 ticks above / below the level
  D: gap threshold 0.50 / 0.75             E: ADX < 25; bands 2.5 sd
"""
from __future__ import annotations

import numpy as np
import pandas as pd

TICK = 0.25
BASE = {"A": dict(swing=3, rmult=1.5), "B": dict(L=3, rmult=1.5), "C": dict(tol_ticks=0, rmult=1.5),
        "D": dict(gap=0.25, max_atr=0.75, rmult=1.5), "E": dict(adx=20.0, k=2.0)}
VARIANTS = {"A": [dict(swing=1, rmult=1.5), dict(swing=3, rmult=2.0)], "B": [dict(L=5, rmult=1.5)],
            "C": [dict(tol_ticks=2, rmult=1.5)], "D": [dict(gap=0.50, max_atr=0.75, rmult=1.5),
                                                      dict(gap=0.75, max_atr=0.75, rmult=1.5)],
            "E": [dict(adx=25.0, k=2.0), dict(adx=20.0, k=2.5)]}
NAMES = {"A": "15-min ORB", "B": "VWAP trend pullback", "C": "PDH/PDL breakout-retest", "D": "Opening gap continuation",
         "E": "VWAP mean reversion"}


def _sig(rows, sess, k, d, stop, target=np.nan, rmult=np.nan, note=""):
    rows.append((sess, k, d, stop, target, rmult, note))


def signals(strategy: str, params: dict, bars5: pd.DataFrame, sessions: pd.DataFrame) -> pd.DataFrame:
    """All signals of one strategy: session, signal bar k, dir, stop, fixed target (E) or R multiple."""
    rows = []
    fn = {"A": _orb, "B": _pullback, "C": _pdhl, "D": _gap, "E": _meanrev}[strategy]
    for sess, b in bars5.groupby("session", sort=True):
        day = sessions.loc[sess]
        last_entry = min(330, int(day.close_mos) - 60)
        fn(rows, sess, b.reset_index(drop=True), day, last_entry, params)
    return pd.DataFrame(rows, columns=["session", "k", "dir", "stop", "target", "rmult", "note"])


def _ok_bar(b, i, last_entry):
    return b.end_mos.iat[i] <= last_entry


def _orb(rows, sess, b, day, last_entry, p):
    if len(b) < 4 or b.k.iat[0] != 0 or b.k.iat[2] != 2:
        return
    orh, orl = b.h.iloc[:3].max(), b.l.iloc[:3].min()
    for i in range(3, len(b)):
        if not _ok_bar(b, i, last_entry):
            break
        c, vw = b.c.iat[i], b.vwap.iat[i]
        w = slice(max(0, i - p["swing"] + 1), i + 1)
        if c > orh and c > vw:
            _sig(rows, sess, b.k.iat[i], 1, b.l.iloc[w].min() - TICK, rmult=p["rmult"])
            return
        if c < orl and c < vw:
            _sig(rows, sess, b.k.iat[i], -1, b.h.iloc[w].max() + TICK, rmult=p["rmult"])
            return


def _pullback(rows, sess, b, day, last_entry, p):
    n, last_sig, taken = len(b), -1, 0
    for i in range(3, n):
        if not _ok_bar(b, i, last_entry) or taken >= 2:
            break
        if pd.isna(b.c15.iat[i]) or pd.isna(b.vwap15.iat[i]):
            continue
        up = b.c15.iat[i] > b.vwap15.iat[i] and bool(b.ema15_rising.iat[i])
        dn = b.c15.iat[i] < b.vwap15.iat[i] and b.ema15_rising.iat[i] is not None and not bool(b.ema15_rising.iat[i])
        lo_w = max(last_sig + 1, i - p["L"] + 1)
        if up and b.c.iat[i] > b.vwap.iat[i]:
            touch = [j for j in range(lo_w, i + 1) if b.l.iat[j] <= b.vwap.iat[j]]
            if touch:
                _sig(rows, sess, b.k.iat[i], 1, b.l.iloc[touch[0]:i + 1].min() - TICK, rmult=p["rmult"])
                last_sig, taken = i, taken + 1
        elif dn and b.c.iat[i] < b.vwap.iat[i]:
            touch = [j for j in range(lo_w, i + 1) if b.h.iat[j] >= b.vwap.iat[j]]
            if touch:
                _sig(rows, sess, b.k.iat[i], -1, b.h.iloc[touch[0]:i + 1].max() + TICK, rmult=p["rmult"])
                last_sig, taken = i, taken + 1


def _pdhl(rows, sess, b, day, last_entry, p):
    if pd.isna(day.prev_high):
        return
    tol = p["tol_ticks"] * TICK
    for d, lev in ((1, day.prev_high), (-1, day.prev_low)):
        done = False
        for i in range(len(b)):
            if done:
                break
            prev_side = (b.c.iat[i - 1] if i > 0 else b.o.iat[0])
            if not (d * (b.c.iat[i] - lev) > 0 and d * (prev_side - lev) <= 0):
                continue
            for r in range(i + 1, min(i + 4, len(b))):
                if d * (b.c.iat[r] - lev) <= 0:
                    break                                               # closed back through the level: cancelled
                touched = (b.l.iat[r] <= lev + tol) if d > 0 else (b.h.iat[r] >= lev - tol)
                if touched:
                    if _ok_bar(b, r, last_entry):
                        ext = b.l.iloc[i + 1:r + 1].min() - TICK if d > 0 else b.h.iloc[i + 1:r + 1].max() + TICK
                        _sig(rows, sess, b.k.iat[r], d, ext, rmult=p["rmult"])
                    done = True
                    break
            if done:
                break


def _gap(rows, sess, b, day, last_entry, p):
    if len(b) < 4 or b.k.iat[0] != 0 or b.k.iat[2] != 2 or pd.isna(day.atr14_prev) or pd.isna(day.prev_close):
        return
    gap = (b.o.iat[0] - day.prev_close) / day.atr14_prev
    if abs(gap) < p["gap"]:
        return
    d = 1 if gap > 0 else -1
    orh, orl = b.h.iloc[:3].max(), b.l.iloc[:3].min()
    for i in range(3, len(b)):
        if not _ok_bar(b, i, last_entry):
            break
        c, vw = b.c.iat[i], b.vwap.iat[i]
        if (d > 0 and c > orh and c > vw) or (d < 0 and c < orl and c < vw):
            stop = orl - TICK if d > 0 else orh + TICK
            if abs(c - stop) <= p["max_atr"] * day.atr14_prev:
                _sig(rows, sess, b.k.iat[i], d, stop, rmult=p["rmult"])
            else:
                _sig(rows, sess, b.k.iat[i], 0, stop, note="skipped: stop farther than max_atr x ATR")
            return


def _meanrev(rows, sess, b, day, last_entry, p):
    taken = 0
    lo = b.vwap - p["k"] * b.vsd
    hi = b.vwap + p["k"] * b.vsd
    for i in range(3, len(b)):
        if not _ok_bar(b, i, last_entry) or taken >= 3:
            break
        if pd.isna(b.adx15.iat[i]) or not (b.adx15.iat[i] < p["adx"]) or not (b.vsd.iat[i] > 0):
            continue
        c = b.c.iat[i]
        if c > lo.iat[i] and (b.l.iat[i] <= lo.iat[i] or b.c.iat[i - 1] < lo.iat[i - 1]) and c < b.vwap.iat[i]:
            _sig(rows, sess, b.k.iat[i], 1, b.l.iat[i] - TICK, target=b.vwap.iat[i])
            taken += 1
        elif c < hi.iat[i] and (b.h.iat[i] >= hi.iat[i] or b.c.iat[i - 1] > hi.iat[i - 1]) and c > b.vwap.iat[i]:
            _sig(rows, sess, b.k.iat[i], -1, b.h.iat[i] + TICK, target=b.vwap.iat[i])
            taken += 1
