"""Run the full MNQ research protocol and write every artifact to research/mnq/output/.

    python -m research.mnq.run_research            (about 10-15 min; signal cache in output/cache)

Protocol per strategy (PRE-REGISTERED, strategies.py docstring):
  1 every declared configuration (baseline + variants) is evaluated on the DEVELOPMENT sessions only
  2 selection: the configuration with the best development expectancy (R, >= 50 trades) is adopted only if it ALSO
    beats the baseline on VALIDATION; otherwise the baseline is kept -> frozen specification
  3 the frozen specification is run ONCE on the locked TEST sessions (last 20 %); no change after that
  4 anchored walk-forward: each calendar year from 2019 re-selects with data before that year only; stitched OOS years
Strategy evaluation trades 1 MNQ per signal (no budget rejections).  The prop simulation uses the risk engine
(risk budget per trade, whole micros, max 40).
Screening for a PASS (all required, on the locked test): expectancy > 0 with p < 0.01 (Bonferroni 0.05 / 5 strategies),
profit factor >= 1.20, still positive at 1.5x and 2x costs, positive without its top 5 % trades, positive in
development and validation too, and bootstrap 95th-percentile drawdown at the $200 risk budget below 50 % of the $2,000
drawdown limit.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

from research.mnq import data as D
from research.mnq import metrics as MT
from research.mnq import prop as PR
from research.mnq import simulator as SM
from research.mnq import strategies as ST

OUT = Path(__file__).resolve().parent / "output"
CACHE = OUT / "cache"


def cfg_name(s: str, p: dict) -> str:
    return s + "_" + "_".join(f"{k}{v:g}" for k, v in sorted(p.items()))


def get_signals(s, p, m):
    CACHE.mkdir(parents=True, exist_ok=True)
    f = CACHE / f"sig_{cfg_name(s, p)}.pkl"
    if f.exists():
        return pd.read_pickle(f)
    sig = ST.signals(s, p, m.bars5, m.sessions)
    sig.to_pickle(f)
    return sig


def run_cfg(s, p, m, cfg, cost=1.0, risk=None, fixed=1, tweak=None):
    sig = get_signals(s, p, m)
    o = SM.orders(sig, m.bars5, m.minutes, m.sessions)
    if tweak:
        o = tweak(o)
    r = SM.simulate(o, m.minutes, cfg, cost_mult=cost, risk_usd=risk, fixed_contracts=fixed)
    return r


def period_of(sess: pd.Series, splits: dict) -> pd.Series:
    lab = pd.Series("", index=sess.index, dtype=object)
    for k, v in splits.items():
        lab[sess.isin(v)] = k
    return lab


def md_table(df: pd.DataFrame, floatfmt: int = 3) -> str:
    cols = list(df.columns)
    fmt = lambda v: (f"{v:,.{floatfmt}f}".rstrip("0").rstrip(".") if isinstance(v, (float, np.floating)) and np.isfinite(v)
                     else str(v))
    lines = ["| " + " | ".join(map(str, cols)) + " |", "|" + "---|" * len(cols)]
    lines += ["| " + " | ".join(fmt(v) for v in row) + " |" for row in df.itertuples(index=False)]
    return "\n".join(lines)


def main() -> int:
    t0 = time.time()
    OUT.mkdir(parents=True, exist_ok=True)
    cfg = D.load_config()
    m = D.build(cfg)
    splits = D.split_sessions(m.sessions, cfg)
    rth = m.sessions.close_mos.groupby(period_of(pd.Series(m.sessions.index, index=m.sessions.index), splits)).sum()
    D.quality_report(m, cfg).to_csv(OUT / "data_quality.csv", index=False)
    print("data ready", round(time.time() - t0), "s", flush=True)
    log = {"configurations_tried": {}, "frozen": {}, "selection_notes": {}}
    all_rows, frozen_trades, robust_rows, wf_rows, prop_rows, regime_rows, year_rows = [], {}, [], [], [], [], []

    for s in "ABCDE":
        configs = [ST.BASE[s]] + ST.VARIANTS[s]
        log["configurations_tried"][s] = len(configs)
        res = {}
        for p in configs:
            t = SM.trades(run_cfg(s, p, m, cfg))
            t["period"] = period_of(t.session, splits)
            res[cfg_name(s, p)] = (p, t)
        # 1-2 development -> validation selection
        dev = {k: MT.summary(t[t.period == "development"], splits["development"], rth["development"])
               for k, (p, t) in res.items()}
        val = {k: MT.summary(t[t.period == "validation"], splits["validation"], rth["validation"])
               for k, (p, t) in res.items()}
        base_k = cfg_name(s, ST.BASE[s])
        elig = {k: v for k, v in dev.items() if v.get("trades", 0) >= 50}
        best_k = max(elig, key=lambda k: elig[k]["expectancy R"]) if elig else base_k
        if best_k != base_k and val[best_k].get("expectancy R", -9) > val[base_k].get("expectancy R", -9):
            frozen_k, note = best_k, f"adopted {best_k}: best development R and beats the baseline on validation"
        else:
            frozen_k, note = base_k, (f"kept baseline ({best_k} best on development but not better on validation)"
                                      if best_k != base_k else "kept baseline (best on development)")
        log["frozen"][s], log["selection_notes"][s] = res[frozen_k][0], note
        for k, (p, t) in res.items():
            for per in ("development", "validation"):
                row = {"strategy": s, "config": k, "frozen": k == frozen_k, "period": per,
                       **(dev[k] if per == "development" else val[k])}
                all_rows.append(row)
        # 3 the locked test, once, frozen spec only
        p, t = res[frozen_k]
        test = MT.summary(t[t.period == "test"], splits["test"], rth["test"])
        all_rows.append({"strategy": s, "config": frozen_k, "frozen": True, "period": "test", **test})
        frozen_trades[s] = t
        # trade log with equity / drawdown (1 MNQ)
        tl = t.sort_values("entry_time").copy()
        tl["equity_usd"] = tl.net_usd.cumsum()
        tl["drawdown_usd"] = tl.equity_usd.cummax().clip(lower=0) - tl.equity_usd
        tl["contract"] = "MNQ (cash-index proxy)"
        tl[["period", "session", "entry_time", "exit_time", "contract", "dir", "entry", "exit", "contracts", "stop",
            "target_px", "gross_usd", "commission_usd", "slippage_usd", "net_usd", "R", "reason", "mae_usd", "hold_min",
            "equity_usd", "drawdown_usd"]].to_csv(OUT / f"trades_{s}_frozen.csv", index=False)
        # robustness on the frozen spec (reported, never used for selection)
        alts = [("costs x1.5", dict(cost=1.5)), ("costs x2.0", dict(cost=2.0))]
        if s != "E":
            alts += [("target 1.0 R", dict(tweak=lambda o: o.assign(rmult=1.0))),
                     ("target 2.0 R", dict(tweak=lambda o: o.assign(rmult=2.0)))]
        alts += [("stop +1 tick wider", dict(tweak=lambda o: o.assign(stop=o.stop - o.dir * ST.TICK)))]
        for lab, kw in alts:
            tt = SM.trades(run_cfg(s, p, m, cfg, **kw))
            tt["period"] = period_of(tt.session, splits)
            for per in ("development", "validation", "test"):
                x = MT.summary(tt[tt.period == per], splits[per], rth[per])
                robust_rows.append({"strategy": s, "variation": lab, "period": per, "trades": x.get("trades"),
                                    "expectancy R": x.get("expectancy R"), "net profit $": x.get("net profit $"),
                                    "profit factor": x.get("profit factor")})
        for k, (pp, tt) in res.items():                                    # neighbouring declared settings
            if k == frozen_k:
                continue
            x = MT.summary(tt[tt.period == "test"], splits["test"], rth["test"])
            robust_rows.append({"strategy": s, "variation": "neighbour " + k, "period": "test (report only)",
                                "trades": x.get("trades"), "expectancy R": x.get("expectancy R"),
                                "net profit $": x.get("net profit $"), "profit factor": x.get("profit factor")})
        # by year + regimes (frozen, all periods)
        yr = MT.by_group(t, pd.Series(pd.to_datetime(t.session).dt.year, index=t.index)).reset_index()
        year_rows.append(yr.rename(columns={"session": "year"}).assign(strategy=s))
        regime_rows.append(MT.regimes(t, m.sessions).assign(strategy=s))
        # 4 anchored walk-forward re-selection
        for y in range(2019, 2027):
            before = {k: tt[pd.to_datetime(tt.session).dt.year < y] for k, (pp, tt) in res.items()}
            ok = {k: v for k, v in before.items() if len(v) >= 50}
            if not ok:
                continue
            kk = max(ok, key=lambda k: ok[k].R.mean())
            ty = res[kk][1][pd.to_datetime(res[kk][1].session).dt.year == y]
            wf_rows.append({"strategy": s, "year": y, "chosen": kk, "trades": len(ty), "net $": round(ty.net_usd.sum(), 0),
                            "avg R": round(ty.R.mean(), 4) if len(ty) else np.nan})
        print(s, "evaluated:", note, "| test R", test.get("expectancy R"), round(time.time() - t0), "s", flush=True)

    S = pd.DataFrame(all_rows)
    S.to_csv(OUT / "results_by_period.csv", index=False)
    R = pd.DataFrame(robust_rows)
    R.to_csv(OUT / "robustness.csv", index=False)
    W = pd.DataFrame(wf_rows)
    W.to_csv(OUT / "walk_forward.csv", index=False)
    pd.concat(year_rows).to_csv(OUT / "by_year.csv", index=False)
    pd.concat(regime_rows).to_csv(OUT / "by_regime.csv", index=False)

    # monthly returns + bootstrap drawdowns (frozen, 1 MNQ)
    mon, boot = [], []
    for s, t in frozen_trades.items():
        mm = MT.monthly(t, m.sessions.index)
        mon.append(mm.rename(s))
        for per in ("development", "validation", "test"):
            b = MT.block_bootstrap_dd(t[t.period == per], splits[per], cfg["montecarlo"]["seed"])
            boot.append({"strategy": s, "period": per, **b})
    pd.concat(mon, axis=1).to_csv(OUT / "monthly_net_1mnq.csv")
    pd.DataFrame(boot).to_csv(OUT / "bootstrap_drawdown_1mnq.csv", index=False)

    # prop simulation: risk engine, test sessions (primary) and full sample (context)
    mc = cfg["montecarlo"]
    for s in "ABCDE":
        p = log["frozen"][s]
        for risk in cfg["risk"]["risk_grid_usd"]:
            rr = run_cfg(s, p, m, cfg, risk=risk, fixed=None)
            tr = rr[rr.status == "traded"]
            rej = int((rr.status == "rejected").sum())
            for scope, sess in (("test", splits["test"]), ("full", m.sessions.index)):
                t = tr[tr.session.isin(sess)]
                off, net, mae = PR.day_arrays(t, sess)
                n = len(sess)
                hist = PR.run_paths(off, net, mae, PR.historical_paths(n, 0), cfg)
                hz = cfg["prop"]["horizon_days"]
                cens = (((hist.challenge == 0) & (hist.days_to_pass < hz)) |
                        ((hist.challenge == 1) & (hist.funded == 0) & (hist.funded_days < hz))).to_numpy()
                boot_p = PR.run_paths(off, net, mae, PR.bootstrap_paths(n, 2 * hz, mc["block_days"], mc["paths"],
                                                                        mc["seed"]), cfg)
                for lab, res_, cz in (("historical starts", hist, cens), ("block bootstrap", boot_p, None)):
                    prop_rows.append({"strategy": s, "risk $": risk, "scope": scope, "rejected (budget) %": round(
                        100 * rej / max(1, len(rr)), 1), **PR.summarise(res_, cfg, lab, cz)})
        print(s, "prop simulated", round(time.time() - t0), "s", flush=True)
    P = pd.DataFrame(prop_rows)
    P.to_csv(OUT / "prop_challenge_sim.csv", index=False)

    # screening verdicts on the locked test
    verdict = []
    for s in "ABCDE":
        te = S[(S.strategy == s) & (S.period == "test") & S.frozen].iloc[0]
        dv = S[(S.strategy == s) & (S.period == "development") & S.frozen].iloc[0]
        va = S[(S.strategy == s) & (S.period == "validation") & S.frozen].iloc[0]
        c15 = R[(R.strategy == s) & (R.variation == "costs x1.5") & (R.period == "test")].iloc[0]
        c20 = R[(R.strategy == s) & (R.variation == "costs x2.0") & (R.period == "test")].iloc[0]
        pt = P[(P.strategy == s) & (P["risk $"] == cfg["risk"]["base_risk_usd"]) & (P.scope == "test") &
               (P.paths == "block bootstrap")].iloc[0]
        b200 = run_cfg(s, log["frozen"][s], m, cfg, risk=cfg["risk"]["base_risk_usd"], fixed=None)
        b200 = b200[(b200.status == "traded") & b200.session.isin(splits["test"])]
        bdd = MT.block_bootstrap_dd(b200, splits["test"], cfg["montecarlo"]["seed"]).get("bootstrap max DD $ p95", np.inf)
        checks = {"test expectancy > 0": te["expectancy R"] > 0,
                  "test p < 0.01 (Bonferroni)": te["p (mean R>0)"] < 0.01,
                  "test PF >= 1.20": te["profit factor"] >= 1.20,
                  "test > 0 at 1.5x costs": c15["net profit $"] > 0, "test > 0 at 2x costs": c20["net profit $"] > 0,
                  "test > 0 without top 5 % trades": te["net without top 5 % $"] > 0,
                  "development > 0": dv["expectancy R"] > 0, "validation > 0": va["expectancy R"] > 0,
                  "bootstrap p95 DD @$200 < $1,000": bdd < 1000}
        verdict.append({"strategy": s, "name": ST.NAMES[s], "frozen spec": json.dumps(log["frozen"][s]),
                        **{k: bool(v) for k, v in checks.items()}, "PASS": bool(all(checks.values())),
                        "test R": te["expectancy R"], "test PF": te["profit factor"], "test p": te["p (mean R>0)"],
                        "bootstrap p95 DD @$200 (test)": bdd, "prop pass % @$200 (test bootstrap)": pt["pass %"],
                        "EV per purchase @$200 $": pt["expected net payout per purchase $"]})
    V = pd.DataFrame(verdict)
    V.to_csv(OUT / "verdict.csv", index=False)
    log["runtime_s"] = round(time.time() - t0)
    log["total_configurations"] = int(sum(log["configurations_tried"].values()))
    (OUT / "protocol_log.json").write_text(json.dumps(log, indent=2, default=str), encoding="utf-8")
    plots(frozen_trades, splits, S, P, cfg)
    write_report(S, R, W, P, V, log, m, splits, cfg)
    print("done", round(time.time() - t0), "s")
    return 0


def plots(frozen, splits, S, P, cfg):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, axes = plt.subplots(5, 1, figsize=(11, 17), sharex=True)
    for ax, (s, t) in zip(axes, frozen.items()):
        t = t.sort_values("entry_time")
        x = pd.to_datetime(t.session)
        eq = t.net_usd.cumsum().to_numpy()
        dd = np.maximum.accumulate(np.r_[0, eq])[1:] - eq
        ax.plot(x, eq, lw=1.2, color="#2563eb", label="equity, 1 MNQ ($)")
        ax.fill_between(x, -dd, 0, color="#dc2626", alpha=0.25, label="drawdown ($)")
        for per, col in (("validation", "#f59e0b"), ("test", "#10b981")):
            ax.axvspan(splits[per][0], splits[per][-1], color=col, alpha=0.08)
        ax.set_title(f"{s} - {ST.NAMES[s]}  (shaded: validation amber, locked test green)", fontsize=10)
        ax.axhline(0, color="grey", lw=0.6)
        ax.legend(loc="upper left", fontsize=8)
    fig.tight_layout()
    fig.savefig(OUT / "equity_drawdown.png", dpi=110)
    plt.close(fig)
    fig, ax = plt.subplots(figsize=(9, 4))
    te = S[(S.period == "test") & S.frozen].set_index("strategy")["expectancy R"]
    dv = S[(S.period == "development") & S.frozen].set_index("strategy")["expectancy R"]
    va = S[(S.period == "validation") & S.frozen].set_index("strategy")["expectancy R"]
    w = 0.27
    xs = np.arange(len(te))
    ax.bar(xs - w, dv.reindex(te.index), w, label="development", color="#94a3b8")
    ax.bar(xs, va.reindex(te.index), w, label="validation", color="#f59e0b")
    ax.bar(xs + w, te, w, label="locked test", color="#10b981")
    ax.set_xticks(xs, [f"{s}\n{ST.NAMES[s]}" for s in te.index], fontsize=8)
    ax.axhline(0, color="black", lw=0.8)
    ax.set_ylabel("expectancy (R per trade, after costs)")
    ax.legend(fontsize=8)
    fig.tight_layout()
    fig.savefig(OUT / "expectancy_by_period.png", dpi=110)
    plt.close(fig)


def write_report(S, R, W, P, V, log, m, splits, cfg):
    cols = ["strategy", "period", "trades", "long", "short", "win %", "net profit $", "profit factor", "avg trade $",
            "expectancy R", "p (mean R>0)", "max drawdown $", "longest losing streak", "trades / month", "worst day $",
            "worst month $", "top 5 % trades share of net %"]
    fr = S[S.frozen][cols]
    pv = P[(P.scope == "test") & (P.paths == "block bootstrap")][
        ["strategy", "risk $", "pass %", "pass 95% CI", "breach %", "median days to pass", "pass within 90d %",
         "pass within 252d %", "funded breach % (of passed)", "P(any payout) %", "expected net payout per purchase $"]]
    q = D.quality_report(m, cfg)
    txt = [f"# MNQ strategy research -- final report (generated {pd.Timestamp.now():%Y-%m-%d %H:%M})", "",
           "All numbers below were produced by `python -m research.mnq.run_research`; nothing is estimated by hand.", "",
           "## Data", md_table(q), "",
           f"Split by trading day: development {splits['development'][0].date()} - {splits['development'][-1].date()} "
           f"({len(splits['development'])}), validation {splits['validation'][0].date()} - "
           f"{splits['validation'][-1].date()} ({len(splits['validation'])}), locked test "
           f"{splits['test'][0].date()} - {splits['test'][-1].date()} ({len(splits['test'])}).", "",
           "## Selection log", md_table(pd.DataFrame([{"strategy": s, "configurations tried": log["configurations_tried"][s],
                                                       "frozen spec": json.dumps(log["frozen"][s]),
                                                       "decision": log["selection_notes"][s]} for s in "ABCDE"])), "",
           f"Total configurations evaluated for selection: {log['total_configurations']}.", "",
           "## Frozen specifications by period (1 MNQ per trade, after base costs)", md_table(fr), "",
           "## Screening verdict (locked test)", md_table(V.drop(columns=["frozen spec"])), "",
           "## Cost stress and stop / target variations (frozen spec)", md_table(R), "",
           "## Anchored walk-forward (re-selected each year from earlier data only)", md_table(W), "",
           "## FundedNext Futures Rapid Pro 50K -- block bootstrap of the locked-test days", md_table(pv), "",
           "Full prop tables (historical starts, full-sample scope, confidence intervals): prop_challenge_sim.csv.", ""]
    (OUT / "final_report.md").write_text("\n".join(txt), encoding="utf-8")


if __name__ == "__main__":
    sys.exit(main())
