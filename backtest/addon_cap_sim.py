"""
Owner 2026-10-25 "yes start 1 and 2": add the two candidates to Bot 2 and test them with EVERY live limit, which the earlier
simulations (candidates_check / wyckoff_check) left out:

    python -m backtest.addon_cap_sim

  N_macd   NDX100 H1 macd_zero_trend, stop 1 / target 6 ATR, max 96 bars (candidates_check)       both sides | buy-only
  Wyckoff  D1 LONG spring -> test entry, 30-day range <= 8 ATR, stop spring low - 0.1 ATR, target range high, max 90 days,
           18 verified FundedNext markets (wyckoff_check)
Live limits, applied trade by trade in time order (a trade that does not fit is skipped, as the bots do):
  account   all open risk (Bot 1 + Bot 2) + the new trade <= 2.5 % of $15,000 = $375  (risk/account_risk)
  Bot 1     one trade per market, BTC + ETH both allowed, own open risk <= 1.4 % ($210); risk 0.35 %, BTC / ETH 0.30 %
  Bot 2     one trade per component (NDX + SPX RSI-2 share a slot), no trade OPPOSITE an open position on the same
            market (either bot), own open risk <= 1.5 % ($225); risk 0.25 % at REAL lot sizes (0.01-lot steps, today's
            price and $ per point; min lot allowed up to 0.5 %, above = skipped)
FundedNext 2-step challenge started every month (next_account_sim), 2018+, verified data, FundedNext costs.  Read-only.
"""
from __future__ import annotations

import sys
import warnings

import numpy as np
import pandas as pd

from backtest import all_pairs_verified as ap
from backtest import book_test as bt
from backtest import bot2_golive_check as gc
from backtest import fn_other_markets as fom
from backtest import tool_filters_study as tf
from backtest import wyckoff_all as wy
from backtest import wyckoff_check as wc
from backtest.session_open_ict_all import COST, SESSION

warnings.filterwarnings("ignore")
FROM, EQ, B = pd.Timestamp("2018-01-01", tz="UTC"), 15000.0, 0.0035
# $ per 1.0 price move per 1.0 lot and price, FundedNext MT5 2026-10-25 (EU indices / UK100: contract 10 x EURUSD / GBPUSD)
USD = {"NDX100": 10.0, "SPX500": 10.0, "XAUUSD": 100.0, "XAGUSD": 5000.0, "EURUSD": 100000.0, "GBPUSD": 100000.0,
       "USDJPY": 633.22, "UKOUSD": 100.0, "USOUSD": 100.0, "BTCUSD": 1.0, "ETHUSD": 1.0, "GER30": 11.2, "FRA40": 11.2,
       "EUSTX50": 11.2, "UK100": 13.38, "JP225": 0.06, "HK50": 1.28, "AUS200": 7.03}
PX = {"NDX100": 28994.6, "SPX500": 7636.1, "XAUUSD": 3997.2, "XAGUSD": 53.97, "EURUSD": 1.1204, "GBPUSD": 1.3383,
      "USDJPY": 156.92, "UKOUSD": 117.78, "USOUSD": 104.39, "BTCUSD": 81422.0, "ETHUSD": 2401.9, "GER30": 25600.0,
      "FRA40": 7895.0, "EUSTX50": 6192.0, "UK100": 10731.0, "JP225": 62532.0, "HK50": 23117.0, "AUS200": 8745.8}


def real_risk(t: pd.DataFrame, sym: str, want: float = 0.0025, cap: float = 0.005) -> pd.Series:
    """$ really risked per trade at 0.01-lot steps (NaN = the min lot is above the cap -> no trade)."""
    per_lot = t.risk_frac_px * PX[sym] * USD[sym]
    lots = np.floor(EQ * want / per_lot / 0.01 + 1e-9) * 0.01
    lots = np.where(lots < 0.01, 0.01, lots)
    usd = lots * per_lot
    return pd.Series(np.where(usd <= EQ * cap + 1e-9, usd, np.nan), index=t.index)


def bot1() -> pd.DataFrame:
    t = tf.bot1()
    cost = t.sym.map(ap.COST) * t.ep / t.risk
    t["R"] = t.dir * (t.xp - t.ep) / t.risk - cost
    t["usd"] = np.where(t.sym.isin(["BTCUSD", "ETHUSD"]), 0.0030, 0.0035) * EQ
    return t.assign(bot=1, comp="B1_" + t.sym, slot="B1_" + t.sym)[["entry", "exit", "dir", "R", "usd", "sym", "bot", "comp", "slot"]]


def bot2_now() -> pd.DataFrame:
    gc.COMP["G_dc"] = ("XAUUSD", "D1", "donchian55_breakout", 1.0, 3.0)
    out = []
    for nm, (sym, tf_, rule, sl, tp) in gc.COMP.items():
        t = gc.trades(gc.data(sym, tf_), tf_, rule, sl, tp, ap.COST.get(sym, fom.COST.get(sym)))
        t["usd"] = real_risk(t, sym)
        out.append(t.assign(sym=sym, comp=nm, slot="us_dip" if nm in ("N_rsi2", "S_rsi2") else nm))
    return pd.concat(out, ignore_index=True).assign(bot=2)


def n_macd() -> pd.DataFrame:
    gc.b2.HOLD["H1"] = 96
    t = gc.trades(ap.data("NDX100", "H1"), "H1", "macd_zero_trend", 1.0, 6.0, ap.COST["NDX100"])
    t["usd"] = real_risk(t, "NDX100")
    return t.assign(sym="NDX100", comp="N_macd", slot="N_macd", bot=2)


def wyckoff() -> pd.DataFrame:
    out = []
    for s in SESSION:
        t = wc.longs(wy.bars(s, "D1"), s)
        if t.empty:
            continue
        t["entry"] = pd.to_datetime(t.date, utc=True) + pd.Timedelta(days=1)       # buys at the next day's open
        t["exit"] = pd.to_datetime(t.exit, utc=True) + pd.Timedelta(days=1)
        t["risk_frac_px"] = COST[s] / t.cost_R
        t["usd"] = real_risk(t, s)
        out.append(t.assign(dir=1, comp="W_" + s, slot="W_" + s))
    return pd.concat(out, ignore_index=True).assign(bot=2)


def wyckoff_live() -> pd.DataFrame:
    """Wyckoff trades the way Bot 2 takes them: strategy/swing_book signals, entry at the NEXT day's open, plain entry
    filter, one trade per market (a new setup waits until the last one has closed), stop first when both are hit in one
    bar (a gap through the stop fills at the open, a target fills at the target), time exit at the close 90 bars after the signal bar."""
    from strategy import swing_book as sb
    out = []
    for s in SESSION:
        d = wy.bars(s, "D1").rename_axis("time").reset_index()
        comp = next(c for c in sb.COMPONENTS if c.name == f"W_{s}")
        pl = sb.plans(d, comp)
        pos = {t: i for i, t in enumerate(d.time)}
        o, h, l, c = (d[k].to_numpy(float) for k in ("open", "high", "low", "close"))
        busy = -1
        for r in pl.itertuples():
            k = pos[r.time]
            if k + 1 >= len(d) or k + 1 <= busy:
                continue
            ent = o[k + 1]
            if not sb.entry_ok(1, ent, r.stop, r.target, r.atr, plain=True)[0]:
                continue
            risk, e, ex = ent - r.stop, min(k + sb.hold_of(comp), len(d) - 1), None
            for i in range(k + 1, e + 1):
                if l[i] <= r.stop:
                    ex, e = (min(o[i], r.stop) if i > k + 1 else r.stop), i
                    break
                if h[i] >= r.target:
                    ex, e = r.target, i                      # target fills AT the target (one bad EU50 open gave +77R)
                    break
            ex = c[e] if ex is None else ex
            busy = e
            cost = COST[s] * ent
            out.append({"entry": d.time.iloc[k + 1], "exit": d.time.iloc[e], "R": (ex - ent - cost) / risk,
                        "risk_frac_px": risk / ent, "sym": s})
    t = pd.DataFrame(out)
    t["usd"] = np.nan
    for s, g in t.groupby("sym"):
        t.loc[g.index, "usd"] = real_risk(g, s)
    return t.assign(dir=1, comp="W_" + t.sym, slot="W_" + t.sym, bot=2)


def simulate(T: pd.DataFrame, bot2_cap: float = 0.015) -> pd.DataFrame:
    T = T[(T.entry >= FROM) & T.usd.notna()].sort_values(["entry", "bot"]).reset_index(drop=True)
    open_, keep = [], []
    for r in T.itertuples():
        open_ = [o for o in open_ if o.exit > r.entry]
        risk_all = sum(o.usd for o in open_)
        if risk_all + r.usd > 0.025 * EQ + 1e-9:
            continue
        if any(o.slot == r.slot for o in open_):
            continue
        if r.bot == 1:
            if sum(o.usd for o in open_ if o.bot == 1) + r.usd > 0.014 * EQ + 1e-9:
                continue
        else:
            if any(o.sym == r.sym and o.dir == -r.dir for o in open_):
                continue
            if sum(o.usd for o in open_ if o.bot == 2) + r.usd > bot2_cap * EQ + 1e-9:
                continue
        keep.append(r.Index)
        open_.append(r)
    return T.loc[keep]


def evaluate(t: pd.DataFrame, label: str) -> dict:
    t = t.assign(R=t.R * t.usd / (B * EQ))                     # bt.evaluate sizes at B: scale R to the $ really risked
    e = bt.evaluate(t[["entry", "exit", "R"]].copy(), B, label)
    e.pop("risk", None)
    by = t.groupby(t.comp.str.split("_").str[0].where(t.bot == 2, "Bot1")).R.sum() * B * EQ
    yrs = (t.exit.max() - FROM).days / 365.25
    e["Bot1 $/yr"] = round(float(by.get("Bot1", 0)) / yrs)
    e["N_macd $/yr"] = round(float(by.get("N", 0) - t[(t.comp.str.startswith("N_rsi2"))].pipe(
        lambda x: (x.R * B * EQ).sum())) / yrs) if (t.comp == "N_macd").any() else 0
    e["Wyckoff $/yr"] = round(float(by.get("W", 0)) / yrs)
    return e


def main() -> int:
    b1, b2 = bot1(), bot2_now()
    nm, wk, wl = n_macd(), wyckoff(), wyckoff_live()
    for lab, w in (("backtest rule", wk), ("as the bot trades it", wl)):
        x = w[w.entry >= FROM]
        print(f"Wyckoff {lab}: {len(x)} trades since 2018, avg R {x.R.mean():+.3f}, capped at 5R {x.R.clip(upper=5).mean():+.3f}")
    nm_buy = nm[nm.dir > 0]
    print(f"candidates since 2018: N_macd {int((nm.entry >= FROM).sum())} trades ({int(nm.usd.isna().sum())} too big at min lot), "
          f"Wyckoff {int((wk.entry >= FROM).sum())} ({int(wk[wk.entry >= FROM].usd.isna().sum())} too big at min lot)", flush=True)
    runs = [("live now (Bot 1 + Bot 2)", [b1, b2], 0.015),
            ("+ NDX H1 MACD (both sides)", [b1, b2, nm], 0.015),
            ("+ NDX H1 MACD (buy only)", [b1, b2, nm_buy], 0.015),
            ("+ Wyckoff D1", [b1, b2, wk], 0.015),
            ("+ both (MACD both sides)", [b1, b2, nm, wk], 0.015),
            ("+ both (MACD buy only)", [b1, b2, nm_buy, wk], 0.015),
            ("+ both, Bot 2 own cap 2.5 %", [b1, b2, nm, wk], 0.025),
            ("+ both, Wyckoff AS THE BOT TRADES IT", [b1, b2, nm, wl], 0.015)]
    rows = []
    for label, parts, cap in runs:
        T = pd.concat(parts, ignore_index=True)
        kept = simulate(T, cap)
        e = evaluate(kept, label)
        cand = T[(T.entry >= FROM) & T.usd.notna()]
        e["skipped %"] = round(100 * (1 - len(kept) / len(cand)), 1)
        rows.append(e)
        print(label, "done", flush=True)
    P = pd.DataFrame(rows)
    cols = ["setup", "trades/yr", "$/yr", "last 12 m $", "max drop $", "worst day $", "pass %", "fail %", "median days",
            "first 60 % R", "last 40 % R", "skipped %", "Bot1 $/yr", "Wyckoff $/yr"]
    with pd.option_context("display.width", 300, "display.max_columns", 30):
        print(P[[c for c in cols if c in P]].to_string(index=False))
    P.to_csv(ap.ROOT / "reports" / "addon_cap_sim.csv", index=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
