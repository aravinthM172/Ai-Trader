"""FundedNext Futures Rapid Pro 50K challenge + funded-stage simulator (rules in config.toml [prop], verified 2026-10-25).

Account logic, trade by trade (each trade = net $, worst open loss $):
  breach   balance - worst open loss <= floor during a trade (intraday floating breach), or closed balance <= floor
  floor    start - max_loss; at each END OF DAY floor = max(floor, min(highest EOD balance - max_loss, lock floor))
  pass     closed balance >= start + profit target (challenge)
  funded   fresh $50,000 account, same floor rules.  A payout is taken at the end of a day when the cycle profit
           >= $500, the cycle has >= 3 trading days and its best day <= 40 % of the cycle profit; amount =
           min(cycle profit, $1,200) if >= $250; the trader receives 90 %; the balance drops by the amount; a new cycle
           starts; the account ends after the 5th payout.
  daily    optional internal stop (config risk.internal_daily_stop_usd > 0): no more trades that day after that loss
Paths      historical = start on every trading day of the period and walk forward through the real trade sequence
           (paths that reach the end of the data are reported as censored); bootstrap = 10-day blocks of whole trading
           days drawn with replacement (fixed seed), challenge horizon + funded horizon days.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
from numba import njit


@njit(cache=True)
def _path(days, off, net, mae, start, target, mll, lock, horizon, f_horizon, cons, pmin, pdays, preq, pmax, split,
          maxpay, dstop):
    """days = sequence of day indices.  Returns (challenge code, days to pass, funded code, payouts, paid, funded days).
    challenge code 0 still running, 1 passed, 2 breached; funded code 0 running, 1 completed, 2 breached, -1 n/a."""
    bal, hi, floor = start, start, start - mll
    n = len(days)
    i = 0
    passed_at = -1
    while i < n and i < horizon:
        d = days[i]
        dpl = 0.0
        for j in range(off[d], off[d + 1]):
            if dstop > 0 and dpl <= -dstop:
                break
            if bal - mae[j] <= floor:
                return 2, i + 1, -1, 0, 0.0, 0
            bal += net[j]
            dpl += net[j]
            if bal <= floor:
                return 2, i + 1, -1, 0, 0.0, 0
            if bal >= start + target:
                passed_at = i + 1
                break
        if passed_at > 0:
            break
        hi = max(hi, bal)
        floor = max(floor, min(hi - mll, lock))
        i += 1
    if passed_at < 0:
        return 0, i, -1, 0, 0.0, 0
    # funded stage on the following days
    bal, hi, floor = start, start, start - mll
    cyc0, cdays, best, npay, paid = start, 0, 0.0, 0, 0.0
    k = passed_at
    fd = 0
    while k < n and fd < f_horizon:
        d = days[k]
        dpl = 0.0
        traded = False
        for j in range(off[d], off[d + 1]):
            if dstop > 0 and dpl <= -dstop:
                break
            traded = True
            if bal - mae[j] <= floor:
                return 1, passed_at, 2, npay, paid, fd + 1
            bal += net[j]
            dpl += net[j]
            if bal <= floor:
                return 1, passed_at, 2, npay, paid, fd + 1
        if traded:
            cdays += 1
            best = max(best, dpl)
        hi = max(hi, bal)
        floor = max(floor, min(hi - mll, lock))
        prof = bal - cyc0
        if prof >= pmin and cdays >= pdays and best <= cons * prof:
            amt = min(prof, pmax)
            if amt >= preq:
                paid += amt * split
                bal -= amt
                npay += 1
                cyc0, cdays, best = bal, 0, 0.0
                if npay >= maxpay:
                    return 1, passed_at, 1, npay, paid, fd + 1
        k += 1
        fd += 1
    return 1, passed_at, 0, npay, paid, fd


def day_arrays(t: pd.DataFrame, sessions: pd.Index):
    """Trades grouped by session in time order -> CSR arrays (offsets per session index)."""
    t = t.sort_values("entry_time")
    pos = pd.Series(np.arange(len(sessions)), index=sessions)
    di = pos.reindex(t.session).to_numpy()
    order = np.argsort(di, kind="stable")
    di = di[order]
    net, mae = t.net_usd.to_numpy(float)[order], t.mae_usd.to_numpy(float)[order]
    off = np.searchsorted(di, np.arange(len(sessions) + 1)).astype(np.int64)
    return off, net, mae


def _params(cfg):
    p = cfg["prop"]
    return (p["start_balance"], p["profit_target"], p["max_loss"], p["mll_lock_floor"], p["horizon_days"],
            p["horizon_days"], p["funded_consistency"], p["payout_min_cycle_profit"], p["payout_min_days"],
            p["payout_min_request"], p["payout_max_request"], p["payout_split"], p["max_payouts"],
            cfg["risk"]["internal_daily_stop_usd"])


def run_paths(off, net, mae, paths: list[np.ndarray], cfg) -> pd.DataFrame:
    prm = _params(cfg)
    rows = [_path(p.astype(np.int64), off, net, mae, *prm) for p in paths]
    return pd.DataFrame(rows, columns=["challenge", "days_to_pass", "funded", "payouts", "paid", "funded_days"])


def historical_paths(n_days: int, need: int) -> list[np.ndarray]:
    return [np.arange(s, n_days) for s in range(n_days)]


def bootstrap_paths(n_days: int, length: int, block: int, n_paths: int, seed: int) -> list[np.ndarray]:
    rng = np.random.default_rng(seed)
    starts = np.arange(max(1, n_days - block + 1))
    nb = length // block + 1
    return [np.concatenate([np.arange(s, s + block) for s in rng.choice(starts, nb)])[:length] for _ in range(n_paths)]


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (np.nan, np.nan)
    p = k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    h = z * np.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return (round(100 * (c - h), 1), round(100 * (c + h), 1))


def summarise(r: pd.DataFrame, cfg: dict, label: str, censored: np.ndarray | None = None) -> dict:
    """Probabilities with 95 % Wilson intervals, time to pass, funded outcomes, expected net payout per purchase."""
    fee = cfg["prop"]["challenge_fee"]
    if censored is not None:
        r = r[~censored]
    n = len(r)
    k_pass, k_br = int((r.challenge == 1).sum()), int((r.challenge == 2).sum())
    passed = r[r.challenge == 1]
    out = {"paths": label, "n": n,
           "pass %": round(100 * k_pass / n, 1) if n else np.nan, "pass 95% CI": wilson(k_pass, n),
           "breach %": round(100 * k_br / n, 1) if n else np.nan, "breach 95% CI": wilson(k_br, n),
           "still running %": round(100 * float((r.challenge == 0).mean()), 1) if n else np.nan,
           "median days to pass": float(passed.days_to_pass.median()) if len(passed) else np.nan,
           "median months to pass": round(float(passed.days_to_pass.median()) / 21, 1) if len(passed) else np.nan}
    for h in (30, 60, 90, 180, 252):
        out[f"pass within {h}d %"] = round(100 * float(((r.challenge == 1) & (r.days_to_pass <= h)).mean()), 1) if n else np.nan
    if len(passed):
        out["funded breach % (of passed)"] = round(100 * float((passed.funded == 2).mean()), 1)
        out["funded >=1 payout % (of passed)"] = round(100 * float((passed.payouts >= 1).mean()), 1)
        out["funded all 5 payouts % (of passed)"] = round(100 * float((passed.funded == 1).mean()), 1)
        out["avg paid to trader | passed $"] = round(float(passed.paid.mean()), 0)
    paid = r.paid.to_numpy()
    ev = paid.mean() - fee if n else np.nan
    se = paid.std(ddof=1) / np.sqrt(n) if n > 1 else np.nan
    out["expected net payout per purchase $"] = round(float(ev), 0)
    out["EV 95% CI $"] = (round(float(ev - 1.96 * se), 0), round(float(ev + 1.96 * se), 0)) if n > 1 else (np.nan, np.nan)
    out["P(any payout) %"] = round(100 * float((r.payouts >= 1).mean()), 1) if n else np.nan
    out["fee per funded account $"] = round(fee / (k_pass / n), 0) if k_pass else np.inf
    return out
