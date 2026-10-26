"""
Owner 2026-10-26, after a day where BTC and ETH were each shorted 3 times into a bounce (+0.5/-25/-46 and +10/-23/-48):
test a TARGETED fix for the re-entry churn without the blanket cooldown that lost money before.

    python -m backtest.churn_fix_study

Idea: a market can be stopped out and re-enter the SAME direction, but after K consecutive same-direction STOPS it is
blocked in that direction until the signal flips to the other side (a buy signal clears a short block) OR a new trading
day starts.  This only bites during a churn (repeated stops the same way), not on a normal re-entry after a target.
Variants: K = 2 / 3, reset = "signal flip" or "flip or new day".  Baseline = live (no block).
Measured on Bot 1's live rule, verified data, FundedNext costs, crypto 0.30 % others 0.35 %, from 2018, with Bot 2 held
as today -- the real question is whether blocking the churn trades keeps the challenge safer WITHOUT cutting profit.
Read-only.
"""
from __future__ import annotations

import sys
import warnings

import numpy as np
import pandas as pd

from backtest import addon_cap_sim as acs
from backtest import next_account_sim as nas
from backtest import book_test as bt
from backtest import reentry_age_study as ra
from backtest import tp_weekday_study as tw

warnings.filterwarnings("ignore")
FROM = pd.Timestamp("2018-01-01", tz="UTC")


def tag(t: pd.DataFrame, k: int, reset: str) -> pd.DataFrame:
    """Per market in time order: mark trades the churn rule would BLOCK.  A same-direction entry is blocked once there
    have already been k consecutive stops in that direction since the last reset."""
    t = t.sort_values("entry").reset_index(drop=True)
    blocked = np.zeros(len(t), bool)
    streak_dir, streak_n = 0, 0
    last_day = None
    for i, r in enumerate(t.itertuples()):
        day = r.entry.tz_convert("America/New_York").date()
        if reset == "flip_or_day" and day != last_day:
            streak_dir, streak_n = 0, 0
        last_day = day
        if streak_n >= k and r.dir == streak_dir:          # same direction as a k-stop streak -> block
            blocked[i] = True
            continue                                        # a blocked trade never happens, so it can't extend the streak
        if r.dir != streak_dir:                             # signal flipped -> reset, then count this trade
            streak_dir, streak_n = r.dir, 0
        if r.why == "stop" if hasattr(r, "why") else (r.reason == "stop"):
            streak_n += 1
        else:
            streak_n = 0
    return t.assign(blocked=blocked)


def stream():
    parts = [ra.trades(s).rename(columns={"why": "reason"}) if "why" in ra.trades(s) else ra.trades(s) for s in tw.SYMS]
    # ra.trades returns columns entry,exit,dir,R,why,age,cls,sym -> normalise 'why'->reason
    out = []
    for s in tw.SYMS:
        t = ra.trades(s)
        t = t.rename(columns={"why": "reason"})
        out.append(t)
    return out


def main() -> int:
    per_sym = stream()
    all_t = pd.concat(per_sym, ignore_index=True)
    x = all_t[all_t.entry >= FROM]
    print("1) the churn in the data: consecutive same-direction STOPS before a trade, and that trade's avg R")
    rows = []
    for s, t in zip(tw.SYMS, per_sym):
        t = t.sort_values("entry").reset_index(drop=True)
        t = t[t.entry >= FROM].reset_index(drop=True)
        sd, sn, depth = 0, 0, np.zeros(len(t), int)
        for i, r in enumerate(t.itertuples()):
            depth[i] = sn if r.dir == sd else 0
            if r.dir != sd:
                sd, sn = r.dir, 0
            sn = sn + 1 if r.reason == "stop" else 0
        t = t.assign(depth=depth)
        for d in (0, 1, 2, 3):
            g = t[t.depth == d] if d < 3 else t[t.depth >= 3]
            if len(g) >= 10:
                rows.append({"market": s, "prior same-dir stops": (">=3" if d == 3 else d), "trades": len(g),
                             "avg R": round(g.R.mean(), 3), "win %": round(100 * (g.R > 0).mean(), 1)})
    print(pd.DataFrame(rows).to_string(index=False))

    print("\n2) blocking the churn: FundedNext sim, both bots (Bot 2 as live), crypto 0.30 %")
    acs.gc.COMP["G_dc"] = ("XAUUSD", "D1", "donchian55_breakout", 1.0, 3.0)
    b2x, nm, wl = acs.bot2_now(), acs.n_macd(), acs.wyckoff_live()
    res = []
    variants = [("live (no block)", None, None)]
    for k in (1, 2, 3):
        variants.append((f"block after {k} same-dir stops (reset on flip_or_day)", k, "flip_or_day"))
    variants.append(("block 1st re-entry after a stop, CRYPTO only", 1, "crypto"))
    for label, k, reset in variants:
        kept = []
        for s, t in zip(tw.SYMS, per_sym):
            tt = t[t.entry >= FROM - pd.Timedelta(days=30)].copy()
            if k is not None:
                rs = "flip_or_day" if reset == "crypto" else reset
                tt = tag(tt, k, rs)
                if reset == "crypto" and s not in ("BTCUSD", "ETHUSD"):
                    tt["blocked"] = False
                tt = tt[~tt.blocked]
            kept.append(tt.assign(sym=s))
        live = pd.concat(kept, ignore_index=True).sort_values(["entry", "sym"]).reset_index(drop=True)
        live = nas.capped(live, crypto=2)
        live = live.assign(R=live.R.where(~live.sym.isin(["BTCUSD", "ETHUSD"]), live.R * 0.30 / 0.35))
        live = live.rename(columns={})
        b1 = live.assign(usd=np.where(live.sym.isin(["BTCUSD", "ETHUSD"]), 0.0030, 0.0035) * acs.EQ,
                         comp="B1_" + live.sym, slot="B1_" + live.sym, bot=1)[
            ["entry", "exit", "dir", "R", "usd", "sym", "comp", "slot", "bot"]]
        kept_sim = acs.simulate(pd.concat([b1, b2x, nm, wl], ignore_index=True))
        e = acs.evaluate(kept_sim, label)
        x2 = live[live.entry >= FROM]
        blk = 0
        if k:
            for s2, t in zip(tw.SYMS, per_sym):
                rs = "flip_or_day" if reset == "crypto" else reset
                bb = tag(t[t.entry >= FROM], k, rs)
                if reset == "crypto" and s2 not in ("BTCUSD", "ETHUSD"):
                    continue
                blk += int(bb.blocked.sum())
        res.append({"setup": label, "$/yr": e["$/yr"], "last 12 m $": e["last 12 m $"], "max drop $": e["max drop $"],
                    "worst day $": e["worst day $"], "pass %": e["pass %"], "fail %": e["fail %"], "blocked trades": blk})
    with pd.option_context("display.width", 230, "display.max_columns", 20):
        print(pd.DataFrame(res).to_string(index=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
