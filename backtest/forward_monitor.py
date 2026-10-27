"""Forward-test monitor for Bot 1 (Phase 6, 2026-10-27).  Read-only: reads the newest exports/live_records_*.zip and
the frozen manifest, never touches the bot or its settings.
    python -m backtest.forward_monitor [--bot bot1|bot2]   -> reports/forward/<bot>_status.md + <bot>_trades.csv
Eligible = closed trades opened at/after the registered start (first H1 bar after manifest frozen_utc).
Net R = (MT5 deal profit + commission + swap for the position) / risk_usd (falls back to the bot's pnl_usd).
Baselines on the same entries, SL/TP distances and broker M15 bars: random direction (mean of long/short replays,
1,000 coin-flip draws) and EMA50-slope trend side; no-trade = 0.  Looks / bounds from the registered design.
"""
from __future__ import annotations

import argparse
import glob
import io
import json
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
MAN = ROOT / "research" / "preregistration" / "2026-10-27_bot1_forward" / "manifest.json"
LOOKS = [289, 577, 865, 1153]


def load_zip():
    z = sorted(glob.glob(str(ROOT / "exports" / "live_records_*.zip")))
    if not z:
        raise SystemExit("no export yet: run tools.vps_export_records")
    zf = zipfile.ZipFile(z[-1])
    rd = lambda n: pd.read_csv(io.BytesIO(zf.read(n))) if n in zf.namelist() else pd.DataFrame()
    return z[-1], zf, rd


def replay(bars: pd.DataFrame, t0, side, entry, risk, reward, max_h=96):
    """R of a trade from t0 with the given side and SL / TP distances on M15 bars (SL first if both in a bar)."""
    b = bars[(bars.index >= t0) & (bars.index < t0 + pd.Timedelta(hours=max_h))]
    for _, x in b.iterrows():
        if (x.low <= entry - risk) if side > 0 else (x.high >= entry + risk):
            return -1.0
        if (x.high >= entry + reward) if side > 0 else (x.low <= entry - reward):
            return reward / risk
    return side * (b.close.iloc[-1] - entry) / risk if len(b) else np.nan


def block_ci(r: pd.Series, days: pd.Series, n=2000, seed=7):
    g = r.groupby(days.values).agg(["sum", "count"])
    if len(g) < 5:
        return np.nan, np.nan
    rng = np.random.default_rng(seed)
    s, c = g["sum"].to_numpy(), g["count"].to_numpy()
    k = max(1, len(s) // 5)
    m = []
    for _ in range(n):
        st = rng.integers(0, max(1, len(s) - 5), k)
        i = (st[:, None] + np.arange(5)).ravel() % len(s)
        m.append(s[i].sum() / c[i].sum())
    return np.percentile(m, [2.5, 97.5])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bot", default="bot1", choices=["bot1", "bot2"])
    a = ap.parse_args()
    man = json.loads(MAN.read_text()) if MAN.exists() else {}
    start = (pd.Timestamp(man["frozen_utc"]).ceil("h") if man else None)
    path, zf, rd = load_zip()
    meta = json.loads(zf.read("manifest.json"))
    T = rd("multi_live_trades.csv" if a.bot == "bot1" else "swing_bot_trades.csv")
    deals = rd("mt5_deals.csv")
    T["opened"] = pd.to_datetime(T.opened_utc, utc=True, format="mixed")
    T = T[(T.status == "CLOSED")]
    if start is not None:
        T = T[T.opened >= start]
    if len(deals):
        net = deals.groupby("position_id")[["profit", "commission", "swap"]].sum()
        T = T.join(net, on="ticket")
        T["net_usd"] = T[["profit", "commission", "swap"]].sum(axis=1, min_count=1).fillna(T.pnl_usd)
        T["cost_usd"] = (T.commission.fillna(0) + T.swap.fillna(0))
    else:
        T["net_usd"], T["cost_usd"] = T.pnl_usd, np.nan
    T["R"] = T.net_usd / T.risk_usd
    T = T.sort_values("opened").reset_index(drop=True)
    # baselines on broker bars (server time -> aligned by the median deal / DB time offset)
    off = pd.Timedelta(0)
    if len(deals) and "time" in deals:
        d0 = deals.assign(t=pd.to_datetime(deals.time, unit="s", utc=True)).groupby("position_id").t.min()
        dd = (d0.reindex(T.ticket).values - T.opened.values)
        dd = pd.Series(dd).dropna()
        off = pd.Timedelta(hours=round(dd.median() / pd.Timedelta(hours=1))) if len(dd) else off
    rl, rs, tr = [], [], []
    for r in T.itertuples():
        nm = f"bars_M15_{r.symbol}.csv"
        if nm not in zf.namelist() or not r.sl or not r.tp:
            rl.append(np.nan), rs.append(np.nan), tr.append(np.nan)
            continue
        b = rd(nm)
        b.index = pd.to_datetime(b.time, unit="s", utc=True) - off
        risk, reward = abs(r.entry - r.sl), abs(r.tp - r.entry)
        cost = abs(r.cost_usd) / r.risk_usd if r.cost_usd == r.cost_usd and r.risk_usd else 0.0
        long_, short_ = replay(b, r.opened, 1, r.entry, risk, reward) - cost, replay(b, r.opened, -1, r.entry, risk, reward) - cost
        ema = b.close.resample("1h").last().dropna().ewm(span=50).mean()
        ema = ema[ema.index < r.opened]
        side = np.sign(ema.iloc[-1] - ema.iloc[-4]) if len(ema) > 4 else np.nan
        rl.append(long_), rs.append(short_), tr.append(long_ if side > 0 else short_ if side < 0 else np.nan)
    T["R_long"], T["R_short"], T["R_trend"] = rl, rs, tr
    rng = np.random.default_rng(11)
    both = T[["R_long", "R_short"]].dropna().to_numpy()
    rnd = [np.where(rng.random(len(both)) < 0.5, both[:, 0], both[:, 1]).mean() for _ in range(1000)] if len(both) else [np.nan]
    n = len(T)
    cum = T.R.cumsum()
    dd = (cum - cum.cummax()).min() if n else np.nan
    lo, hi = block_ci(T.R, T.opened.dt.normalize()) if n else (np.nan, np.nan)
    pf = T.R[T.R > 0].sum() / -T.R[T.R < 0].sum() if (T.R < 0).any() else np.nan
    look = next((L for L in LOOKS if n < L), LOOKS[-1])
    out = ROOT / "reports" / "forward"
    out.mkdir(parents=True, exist_ok=True)
    T.to_csv(out / f"{a.bot}_trades.csv", index=False)
    by = T.groupby("symbol").agg(trades=("R", "size"), net_R=("R", "sum"), avg_R=("R", "mean"), win=("R", lambda x: (x > 0).mean()),
                                 cost_R=("cost_usd", lambda x: (x / T.loc[x.index, "risk_usd"]).mean())).round(3)
    md = [f"# Forward test status: {a.bot}", "",
          f"- Export: `{Path(path).name}` (exported {meta.get('exported_utc')}); account mode {meta.get('account', {}).get('mode')}",
          f"- Registered start: {start}; frozen manifest: `{MAN.relative_to(ROOT)}`" if man else "- Manifest NOT frozen yet",
          f"- Live code at export vs freeze: " + ("same" if man and meta.get("code_sha256", {}).get("execution/live_multi.py")
                                                  == man.get("code_sha256", {}).get("execution/live_multi.py") else "DIFFERENT or unknown -> trades after the change do not count"),
          "", f"**Eligible trades: {n} / next look at {look} (max {LOOKS[-1]})**", "",
          "| metric | value |", "|---|---|",
          f"| cumulative net R | {cum.iloc[-1]:+.2f} |" if n else "| cumulative net R | 0 |",
          f"| mean R (95 % block CI) | {T.R.mean():+.3f} ({lo:+.3f} .. {hi:+.3f}) |" if n else "| mean R | n/a |",
          f"| rolling 50-trade mean R | {T.R.tail(50).mean():+.3f} |" if n else "",
          f"| profit factor | {pf:.2f} |", f"| win rate | {(T.R > 0).mean():.0%} |" if n else "",
          f"| max drawdown | {dd:.2f} R |", f"| avg cost (commission + swap) | {(T.cost_usd / T.risk_usd).mean():+.3f} R |" if n else "",
          f"| baseline random direction | {np.nanmean(rnd):+.3f} R (95 % {np.nanpercentile(rnd, 2.5):+.3f} .. {np.nanpercentile(rnd, 97.5):+.3f}) |",
          f"| baseline EMA50 trend side | {T.R_trend.mean():+.3f} R |", "| baseline no trade | 0 R |", "",
          "## By instrument", "", ("```\n" + by.to_string() + "\n```") if n else "none yet", "",
          "Verdict rules: PROTOCOL_ADDENDUM.md section E. Interim numbers are NOT a verdict."]
    (out / f"{a.bot}_status.md").write_text("\n".join(x for x in md if x is not None), encoding="utf-8")
    print("\n".join(md))


if __name__ == "__main__":
    main()
