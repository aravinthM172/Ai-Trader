"""
Gamma exposure (GEX) and dark-pool index (DIX) study on SPX / NDX (owner 2026-10-24: "gamma exposure").
    python -m backtest.gex_dix_study
Data   SqueezeMetrics free daily history data/gex/DIX.csv (2011-05 on; date, SPX close, dix, gex in $ per 1 % move).
       A value dated d is known after d's close and only used from d + 1.
Tests
  1 volatility   next-day SPX RTH range and |close-to-close| by GEX regime (low = below its trailing 252-day median).
  2 conditional  the orderflow_amt_study --futures intraday trades on SPX500 / NDX100 split by the previous day's GEX
                 regime.  Pre-set idea: breakout rules (orb15, ib_break, amt_accept, vwap_mid) should do better on LOW
                 GEX days, fade rules (vwap_band, poc_fade, amt_80, of_sweep, hvn_lvn) on HIGH GEX days.
                 Pass = the predicted regime is > 0 in both the first 60 % and last 40 % of days, last-40 % t >= 2.
  3 DIX          SqueezeMetrics' claim: high DIX -> higher SPX returns.  DIX rank vs its trailing 252 days; long SPX at
                 the next close when the rank >= 80 %, hold 20 days (no overlap), vs every-day 20-day drift; first 60 % /
                 last 40 %; and the same for low GEX (rank <= 20 %).
"""
import numpy as np
import pandas as pd

BREAK = ("orb15_skill_1R", "orb15_skill_2R", "ib_break_1R", "ib_break_2R", "amt_accept_2R", "vwap_mid_2R")
FADE = ("vwap_band", "poc_fade_1R", "poc_fade_2R", "amt_80", "of_sweep_poc", "of_sweep_2R", "hvn_lvn")


def load():
    g = pd.read_csv("data/gex/DIX.csv", parse_dates=["date"]).set_index("date").sort_index()
    g["gex_med"] = g["gex"].rolling(252, min_periods=120).median()
    g["low_gex"] = g["gex"] < g["gex_med"]
    g["dix_rank"] = g["dix"].rolling(252, min_periods=120).apply(lambda x: (x[:-1] < x[-1]).mean(), raw=True)
    g["gex_rank"] = g["gex"].rolling(252, min_periods=120).apply(lambda x: (x[:-1] < x[-1]).mean(), raw=True)
    # known after the close of d -> applies to the next trading day
    g["next_day"] = list(g.index[1:]) + [g.index[-1] + pd.offsets.BDay(1)]
    return g


def tstat(x):
    x = pd.Series(x).dropna()
    return x.mean() / x.std(ddof=1) * np.sqrt(len(x)) if len(x) > 2 and x.std() > 0 else 0.0


def vol_test(g):
    d = pd.read_pickle("data/zips/m1_SPX500.pkl")
    et = d["time"].dt.tz_convert("America/New_York")
    m = et.dt.hour * 60 + et.dt.minute
    r = d[(m >= 570) & (m < 960)].assign(date=et.dt.normalize().dt.tz_localize(None))
    day = r.groupby("date").agg(hi=("high", "max"), lo=("low", "min"), op=("open", "first"), cl=("close", "last"))
    day["range %"] = 100 * (day.hi - day.lo) / day.op
    day["|ret| %"] = 100 * day.cl.pct_change().abs()
    reg = g.set_index("next_day")[["low_gex", "gex_rank"]]
    j = day.join(reg, how="inner").dropna()
    j["gex quintile"] = pd.cut(j.gex_rank, [-0.01, 0.2, 0.4, 0.6, 0.8, 1.0], labels=["Q1 low", "Q2", "Q3", "Q4", "Q5 high"])
    print("1) next-day SPX RTH range by previous-day GEX (rank vs trailing year)")
    print(j.groupby("gex quintile", observed=True)[["range %", "|ret| %"]].mean().round(3).assign(days=j.groupby("gex quintile", observed=True).size()).to_string())
    return j


def cond_test(g):
    reg = g.set_index("next_day")["low_gex"]
    out = []
    for sym in ("SPX500", "NDX100"):
        T = pd.read_csv(f"reports/orderflow_amt_trades_fut_{sym}.csv", parse_dates=["date"])
        T = T.join(reg, on="date", how="inner").dropna(subset=["low_gex"])
        for rule, b in T.groupby("rule"):
            want_low = rule in BREAK
            b = b.sort_values("date")
            cut = b.date.iloc[int(len(b) * 0.6)]
            for regime, s in ((True, b[b.low_gex]), (False, b[~b.low_gex])):
                f, u = s[s.date < cut].R, s[s.date >= cut].R
                out.append({"symbol": sym, "rule": rule, "GEX": "low" if regime else "high",
                            "predicted": regime == want_low, "trades": len(s), "avg R": round(s.R.mean(), 3),
                            "first60 R": round(f.mean(), 3), "unseen R": round(u.mean(), 3), "unseen t": round(tstat(u), 2),
                            "2x cost unseen R": round((u - s[s.date >= cut].cost_R).mean(), 3)})
    O = pd.DataFrame(out)
    O["PASS"] = O.predicted & (O["first60 R"] > 0) & (O["unseen R"] > 0) & (O["unseen t"] >= 2) & (O["2x cost unseen R"] > 0)
    print("\n2) intraday rules split by previous-day GEX regime (predicted = the regime the idea says should work)")
    print(O[O.predicted].sort_values("unseen t", ascending=False).to_string(index=False))
    print("PASS:", int(O.PASS.sum()), "of", int(O.predicted.sum()))
    O.to_csv("reports/gex_conditional.csv", index=False)


def dix_test(g):
    px = g["price"]
    fwd = px.shift(-21) / px.shift(-1) - 1           # enter next close, hold 20 days
    print("\n3) SPX 20-day return after the signal (enter next close)")
    rows = []
    for name, sig in (("all days (drift)", pd.Series(True, index=g.index)), ("DIX rank >= 80 %", g.dix_rank >= 0.8),
                      ("DIX rank <= 20 %", g.dix_rank <= 0.2), ("GEX rank <= 20 %", g.gex_rank <= 0.2),
                      ("GEX rank >= 80 %", g.gex_rank >= 0.8)):
        idx, last = [], None
        for i, (dt, s) in enumerate(sig.items()):
            if s and (last is None or i - last >= 21) and not np.isnan(fwd.iloc[i]) and not np.isnan(g.dix_rank.iloc[i]):
                idx.append(i)
                last = i
        r = fwd.iloc[idx] * 100
        cut = int(len(g) * 0.6)
        f, u = r[np.array(idx) < cut], r[np.array(idx) >= cut]
        rows.append({"signal": name, "trades": len(r), "avg 20d %": round(r.mean(), 2), "first60 %": round(f.mean(), 2),
                     "unseen %": round(u.mean(), 2), "unseen t": round(tstat(u), 2), "win %": round(100 * (r > 0).mean(), 1)})
    print(pd.DataFrame(rows).to_string(index=False))


if __name__ == "__main__":
    pd.set_option("display.width", 220)
    G = load()
    vol_test(G)
    cond_test(G)
    dix_test(G)
