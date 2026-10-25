"""Execution simulator on 1-min bars + whole-contract risk engine.

Order life (per strategy, one position at a time):
  fill     open of the entry minute (first minute of the 5-min bar after the signal) + entry slippage; missing entry
           minute -> "missed"; fill already at / beyond the stop -> "invalid" (gap through the stop); fixed target already
           reached at the fill -> "invalid"
  target   R targets are measured from the FILL: target = fill + dir x rmult x (fill - stop)
  minutes  from the entry minute on: at each later minute's open a gap through the stop exits at that open (- slippage),
           a gap through the target exits AT the target (conservative); inside a minute, stop is checked before target
           (stop-first when both are touched); stop fills at the stop - slippage, target at the target (limit)
  flatten  open of the session's flatten minute (15:55 / 12:55 on early closes) - slippage
  mae      worst open loss in points over the trade (minute lows / highs), for the intraday drawdown breach rule
Sizing     contracts = floor(risk budget / (risk per contract)), risk per contract = (|fill - stop| + stop slippage) x $2
           + 2 x commission; capped at max_contracts; 0 -> "rejected" (budget smaller than one contract's risk).
"""
from __future__ import annotations

import numpy as np
import pandas as pd
from numba import njit

REASONS = np.array(["stop", "target", "flatten", "stop_gap", "target_gap"])


@njit(cache=True)
def _run(o, h, l, c, entry_gi, flat_gi, dirs, stops, targets, rmult, e_slip, s_slip):
    n = len(entry_gi)
    out_exit_gi = np.full(n, -1, np.int64)
    out_entry = np.full(n, np.nan)
    out_exit = np.full(n, np.nan)
    out_target = np.full(n, np.nan)
    out_reason = np.full(n, -1, np.int64)
    out_mae = np.full(n, np.nan)
    status = np.zeros(n, np.int64)          # 0 traded, 1 missed, 2 invalid, 3 skipped (in a trade)
    busy = -1
    for i in range(n):
        e, f, d, st = entry_gi[i], flat_gi[i], dirs[i], stops[i]
        if e < 0:
            status[i] = 1
            continue
        if e <= busy:
            status[i] = 3
            continue
        if e >= f:
            status[i] = 1
            continue
        fill = o[e] + d * e_slip
        risk = d * (fill - st)
        if risk <= 0:
            status[i] = 2
            continue
        tg = targets[i]
        if np.isnan(tg):
            tg = fill + d * rmult[i] * risk
        elif d * (tg - fill) <= 0:
            status[i] = 2
            continue
        mae, x, xp, why = 0.0, -1, 0.0, -1
        for m in range(e, f):
            if m > e:
                if d * (o[m] - st) <= 0:
                    x, xp, why = m, o[m] - d * s_slip, 3
                    mae = max(mae, d * (fill - o[m]))
                    break
                if d * (o[m] - tg) >= 0:
                    x, xp, why = m, tg, 4
                    break
            adverse = (fill - l[m]) if d > 0 else (h[m] - fill)
            mae = max(mae, adverse)
            if (d > 0 and l[m] <= st) or (d < 0 and h[m] >= st):
                x, xp, why = m, st - d * s_slip, 0
                break
            if (d > 0 and h[m] >= tg) or (d < 0 and l[m] <= tg):
                x, xp, why = m, tg, 1
                break
        if x < 0:
            x, xp, why = f, o[f] - d * s_slip, 2
        out_exit_gi[i], out_entry[i], out_exit[i], out_target[i], out_reason[i], out_mae[i] = x, fill, xp, tg, why, mae
        busy = x
    return status, out_exit_gi, out_entry, out_exit, out_target, out_reason, out_mae


def orders(sig: pd.DataFrame, bars5: pd.DataFrame, minutes: pd.DataFrame, sessions: pd.DataFrame,
           flatten_before_close: int = 5) -> pd.DataFrame:
    """Signals -> order rows with global minute indices of the entry minute and the session's flatten minute."""
    if sig.empty:
        return sig.assign(entry_gi=[], flat_gi=[])
    key = minutes.set_index(["session", "mos"]).gi
    entry_mos = (sig.k + 1) * 5
    eg = key.reindex(pd.MultiIndex.from_arrays([sig.session, entry_mos])).to_numpy()
    sess_first_gi = minutes.groupby("session").gi.first()
    sess_last_gi = minutes.groupby("session").gi.last()
    flat_mos = sig.session.map(sessions.close_mos) - flatten_before_close
    fg = key.reindex(pd.MultiIndex.from_arrays([sig.session, flat_mos])).to_numpy()
    # flatten minute missing -> first present minute after it, else the session's last minute
    fg = np.where(np.isnan(fg), sig.session.map(sess_last_gi).to_numpy(), fg)
    out = sig.copy()
    out["entry_gi"] = np.where(np.isnan(eg), -1, eg).astype(np.int64)
    out["flat_gi"] = fg.astype(np.int64)
    out["entry_mos"] = entry_mos
    return out.sort_values(["session", "k"]).reset_index(drop=True)


def simulate(ords: pd.DataFrame, minutes: pd.DataFrame, cfg: dict, cost_mult: float = 1.0,
             risk_usd: float | None = None, fixed_contracts: int | None = None) -> pd.DataFrame:
    """Run the orders; returns one row per order with status, fills, contracts, gross / costs / net $ and R.
    fixed_contracts=1 -> every trade is 1 MNQ (strategy evaluation, no budget rejections); otherwise the risk engine
    sizes from risk_usd (default config.risk.base_risk_usd)."""
    co, ct, rk = cfg["costs"], cfg["contract"], cfg["risk"]
    tick, pv = ct["tick_size"], ct["point_value"]
    e_slip, s_slip = co["entry_slippage_ticks"] * tick * cost_mult, co["stop_slippage_ticks"] * tick * cost_mult
    comm = co["commission_per_side"] * cost_mult
    o = ords[ords.dir != 0].reset_index(drop=True)
    if o.empty:
        return o
    st, xg, en, ex, tg, why, mae = _run(minutes.o.to_numpy(), minutes.h.to_numpy(), minutes.l.to_numpy(),
                                        minutes.c.to_numpy(), o.entry_gi.to_numpy(np.int64),
                                        o.flat_gi.to_numpy(np.int64), o.dir.to_numpy(np.int64),
                                        o.stop.to_numpy(float), o.target.to_numpy(float),
                                        np.nan_to_num(o.rmult.to_numpy(float)), e_slip, s_slip)
    o["status"] = np.array(["traded", "missed", "invalid", "busy"])[st]
    o["entry"], o["exit"], o["target_px"], o["mae_pts"] = en, ex, tg, mae
    o["exit_gi"] = xg
    o["reason"] = np.where(why >= 0, REASONS[np.clip(why, 0, 4)], "")
    t = o[o.status == "traded"].copy()
    risk_pts = (t.dir * (t.entry - t.stop)).abs() + s_slip
    per_contract = risk_pts * pv + 2 * comm
    budget = rk["base_risk_usd"] if risk_usd is None else risk_usd
    n = np.minimum(np.floor(budget / per_contract), rk["max_contracts"])
    if fixed_contracts is not None:
        n = pd.Series(float(fixed_contracts), index=t.index)
    t["contracts"] = n.astype(int)
    t["planned_risk_usd"] = n * per_contract
    t["risk_per_contract_usd"] = per_contract
    t["commission_usd"] = 2 * comm * n
    slip_ticks = (co["entry_slippage_ticks"] + np.where(t.reason.isin(["stop", "flatten", "stop_gap"]),
                                                       co["stop_slippage_ticks"], 0)) * cost_mult
    t["slippage_usd"] = slip_ticks * ct["tick_value"] * n
    t["net_usd"] = t.dir * (t.exit - t.entry) * pv * n - t.commission_usd
    t["gross_usd"] = t.net_usd + t.commission_usd + t.slippage_usd                      # before any trading cost
    t["R"] = np.where(t.planned_risk_usd > 0, t.net_usd / t.planned_risk_usd.where(t.planned_risk_usd > 0), np.nan)
    t["mae_usd"] = t.mae_pts * pv * n + t.commission_usd / 2                           # worst open loss incl. entry fee
    t["entry_time"] = minutes.t.to_numpy()[t.entry_gi.to_numpy()]
    t["exit_time"] = minutes.t.to_numpy()[t.exit_gi.to_numpy()]
    t["hold_min"] = (pd.to_datetime(t.exit_time) - pd.to_datetime(t.entry_time)).dt.total_seconds() / 60
    t.loc[n <= 0, "status"] = "rejected"
    o = o.drop(columns=[c for c in ("exit_gi",) if c in o]).merge(
        t[["session", "k", "contracts", "planned_risk_usd", "commission_usd", "slippage_usd", "net_usd", "gross_usd",
           "R", "mae_usd", "entry_time", "exit_time", "hold_min", "risk_per_contract_usd", "status"]].rename(columns={"status": "status2"}),
        on=["session", "k"], how="left")
    o["status"] = o.status2.fillna(o.status)
    return o.drop(columns="status2")


def trades(res: pd.DataFrame) -> pd.DataFrame:
    return res[res.status == "traded"].reset_index(drop=True)
