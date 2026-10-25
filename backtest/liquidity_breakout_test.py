"""
Owner 2026-10-25: buy-stop above the swing high (buy-side liquidity), sell-stop below the swing low (sell-side liquidity),
stop-loss on the opposite side.  Pure stop-entry liquidity breakout on the 5 live markets, verified data, FundedNext costs.

    python -m backtest.liquidity_breakout_test

PRE-REGISTERED (mirror for sells)
  swing high  highest high of the previous N bars (N = 10 / 20 / 50)
  buy-stop    resting order at the swing high + buffer (0 / 0.1 ATR); armed for the next ARM bars (H1 48, H4 24, D1 15)
  fill        the bar's high reaches the level -> enter at the level (a gap open beyond it fills at the open); one side
              at a time, re-armed each bar from the latest swing
  stop        opposite swing (lowest low of the previous N bars) - buffer, clipped to 0.5-3 ATR ("structure"); OR a fixed
              2 ATR stop ("atr")
  target      2 / 3 / 4 / 6 ATR; time exit H1 96, H4 48, D1 20 bars
  filter      none, or daily EMA200 trend (break only with the daily trend)
Judge: 60/40 split; ROBUST = first 60 % > 0 AND unseen 40 % > 0 with t >= 2 AND unseen > 0 at 2x costs.  Read-only.
"""
from __future__ import annotations

import sys
import warnings

import numpy as np
import pandas as pd

from backtest import all_pairs_verified as ap
from backtest import full_reassessment as fr
from backtest import grand_sweep as gs
from backtest import long_history_backtest as lh
from backtest import strategy_round5 as r5
from backtest import strategy_round7 as r7
from backtest.btc_strategies import base_atr

warnings.filterwarnings("ignore")
ARM = {"H1": 48, "H4": 24, "D1": 15}
HOLD = {"H1": 96, "H4": 48, "D1": 20}


def trades(df, tf, n, buf, stop_kind, tp, cf, reg):
    out = []
    pieces = [df] if tf == "D1" else [p for p in fr.segments(df) if len(p) > 300]
    for p in pieces:
        p = p.reset_index(drop=True)
        o, h, l, c = (p[k].to_numpy(float) for k in ("open", "high", "low", "close"))
        A = base_atr(h, l, c, 14)
        hiN, loN = r7.prev(r7.hi(h, n)), r7.prev(r7.lo(l, n))
        side = None
        if reg is not None:
            day = (p.time + pd.Timedelta(hours=3)).dt.tz_localize(None).dt.normalize()
            side = reg.side.reindex(day, method="ffill").to_numpy()
        d = np.zeros(len(c), np.int64)
        ent = np.full(len(c), np.nan)
        stp = np.full(len(c), np.nan)
        m = len(c)
        i = n + 1
        while i < m - 1:
            a = A[i]
            if not (a > 0) or not np.isfinite(hiN[i]):
                i += 1
                continue
            lvl_up, lvl_dn = hiN[i] + buf * a, loN[i] - buf * a
            long_ok = reg is None or (side is not None and side[i] == 1)
            short_ok = reg is None or (side is not None and side[i] == -1)
            fired = 0
            if long_ok and h[i] >= lvl_up:                       # bar broke buy-side liquidity
                px = max(o[i], lvl_up) if o[i] > lvl_up else lvl_up
                fired, ent[i], d[i] = 1, px, 1
            elif short_ok and l[i] <= lvl_dn:
                px = min(o[i], lvl_dn) if o[i] < lvl_dn else lvl_dn
                fired, ent[i], d[i] = -1, px, -1
            if fired:
                if stop_kind == "structure":
                    opp = (loN[i] - 0.1 * a) if fired > 0 else (hiN[i] + 0.1 * a)
                    risk = fired * (ent[i] - opp)
                    risk = min(max(risk, 0.5 * a), 3.0 * a)
                else:
                    risk = 2.0 * a
                stp[i] = ent[i] - fired * risk
                i += 1
                continue
            i += 1
        ok = d != 0
        if not ok.any():
            continue
        risk = np.where(ok, d * (ent - stp), np.nan)
        s = r5._sig(len(c))
        s["d"][ok], s["stop"][ok], s["tgt"][ok] = d[ok], stp[ok], (ent + d * tp * risk)[ok]
        # entry already happened at ent[i] on bar i: feed as a market fill at that bar by setting the open to ent via limit=nan
        # simplest: use the engine with d on bar i-1 so it enters at o[i]; instead simulate directly here
        t = _simulate(o, h, l, c, p.time, d, ent, stp, s["tgt"], HOLD[tf], cf)
        if len(t):
            out.append(t)
    return pd.concat(out, ignore_index=True) if out else pd.DataFrame(columns=["entry", "exit", "dir", "R", "cost_R"])


def _simulate(o, h, l, c, time, d, ent, stop, tgt, hold, cf):
    """Entry on the SAME bar at ent[i] (the break level); exits on later bars, stop-first within a bar."""
    rows = []
    busy = -1
    for i in np.flatnonzero(d != 0):
        if i <= busy:
            continue
        di, ep, sp, tp = d[i], ent[i], stop[i], tgt[i]
        risk = di * (ep - sp)
        if risk <= 0:
            continue
        x, xp, why = -1, 0.0, 0
        last = min(len(c), i + hold)
        for k in range(i, last):
            if k > i and di * (o[k] - sp) <= 0:
                x, xp, why = k, o[k], 1
                break
            if (di > 0 and l[k] <= sp) or (di < 0 and h[k] >= sp):
                x, xp, why = k, sp, 1
                break
            if k > i and di * (o[k] - tp) >= 0:
                x, xp, why = k, o[k], 2
                break
            if (di > 0 and h[k] >= tp) or (di < 0 and l[k] <= tp):
                x, xp, why = k, tp, 2
                break
        if x < 0:
            x, xp = last - 1, o[last - 1]
        cost = cf * ep / risk
        rows.append((time.iloc[i], time.iloc[x], int(di), di * (xp - ep) / risk - cost, cost))
        busy = x
    return pd.DataFrame(rows, columns=["entry", "exit", "dir", "R", "cost_R"])


def main() -> int:
    rows = []
    for sym in ap.SYMS:
        for tf in ("H1", "H4", "D1"):
            df = ap.data(sym, tf)
            cut, yrs = gs.split_at(df), (df.time.iloc[-1] - df.time.iloc[0]).days / 365.25
            reg_df = lh.daily_regime(df, True) if sym in lh.LIVE_FILTER else None
            for n in (10, 20, 50):
                for buf in (0.0, 0.1):
                    for stop_kind in ("structure", "atr"):
                        for filt, reg in (("none", None), ("daily trend", reg_df)):
                            for tp in (2.0, 3.0, 4.0, 6.0):
                                t = trades(df, tf, n, buf, stop_kind, tp, ap.COST[sym], reg)
                                s = ap.summarise(t, cut, yrs)
                                if s:
                                    rows.append({"pair": sym, "tf": tf, "swingN": n, "buf": buf, "stop": stop_kind,
                                                 "filter": filt, "target": f"{tp:g}R", **s})
        print(f"{sym} done", flush=True)
    P = pd.DataFrame(rows)
    P["ROBUST"] = (P["first60 R"] > 0) & (P["unseen R"] > 0) & (P["unseen t"] >= 2) & (P["2x cost unseen R"] > 0)
    P.to_csv(ap.ROOT / "reports" / "liquidity_breakout_test.csv", index=False)
    with pd.option_context("display.width", 250, "display.max_columns", 20, "display.max_rows", 60):
        print("variants:", len(P), "| profitable unseen:", round(100 * float((P["unseen R"] > 0).mean()), 1), "% |",
              "ROBUST:", int(P.ROBUST.sum()), f"(luck ~{round(0.025 * len(P))})")
        print("\nROBUST variants:")
        print(P[P.ROBUST].sort_values("unseen t", ascending=False).to_string(index=False) if P.ROBUST.any() else "none")
        print("\nbest unseen t per pair/tf (any variant):")
        print(P.sort_values("unseen t", ascending=False).groupby(["pair", "tf"]).head(1).sort_values(
            ["pair", "tf"]).to_string(index=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
