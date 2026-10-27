"""
Surprise test of the owner's "master prompt" trader (prompts/forex_master_prompt.md) with Claude Haiku 5.5
(owner 2026-10-27: hide the outcome, the AI picks BUY / SELL / NO TRADE with SL and TP, then check which was hit).

Data: FundedNext MT5 broker bars pulled from the VPS (reports/live_pull/bars_6mkts_2026-10-27.json), 6 markets
XAUUSD ETHUSD BTCUSD NDX100 SPX500 USDJPY.  17 random moments per market, weekdays 07-20 UTC, 2026-09-15 .. 10-23.
At each moment T the model gets one image with D1 (60) / H4 (60) / H1 (80) / M15 (96) candles that CLOSED before T
(price axis shown, no dates), the current price, ATRs, hour/weekday, and "news: UNKNOWN".  Market fill at T's M15
open with the model's SL / TP prices; walk M15 bars: SL first if both in one bar; 5-day time-out at the close.
Costs = FundedNext round trip (session_open_ict_all.COST).  Decisions are saved before any outcome is computed.
    python -m backtest.master_prompt_test run      (resumable; ANTHROPIC_API_KEY in the environment)
    python -m backtest.master_prompt_test score
"""
from __future__ import annotations

import base64
import io
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

from backtest.session_open_ict_all import COST

BARS = Path("reports/live_pull/bars_6mkts_2026-10-27.json")
VARIANT = sys.argv[2] if len(sys.argv) > 2 else "master"          # master | teach (prompts/teach_trader_prompt.md)
PROMPT = {"master": "prompts/forex_master_prompt.md", "teach": "prompts/teach_trader_prompt.md"}[VARIANT]
OUT = Path("reports/master_prompt_test" + ("" if VARIANT == "master" else f"_{VARIANT}"))
DEC = OUT / "decisions.jsonl"
MODEL = "claude-haiku-5-5"
SYMS = ("XAUUSD", "ETHUSD", "BTCUSD", "NDX100", "SPX500", "USDJPY")
PER, SEED = 17, 27
WIN = (pd.Timestamp("2026-09-15", tz="UTC"), pd.Timestamp("2026-10-23 20:00", tz="UTC"))
DUR = {"M15": pd.Timedelta(minutes=15), "H1": pd.Timedelta(hours=1), "H4": pd.Timedelta(hours=4), "D1": pd.Timedelta(days=1)}
SHOW = {"D1": 60, "H4": 60, "H1": 80, "M15": 96}
SCHEMA = {
    "type": "object",
    "properties": {
        "market_regime": {"type": "string"},
        "higher_timeframe_bias": {"type": "string"},
        "selected_strategy": {"type": "string"},
        "lean": {"type": "string", "enum": ["BUY", "SELL"]},
        "decision": {"type": "string", "enum": ["BUY", "SELL", "NO_TRADE"]},
        "entry": {"type": "number"},
        "stop_loss": {"type": "number"},
        "take_profit": {"type": "number"},
        "reason": {"type": "string"},
    },
    "required": ["market_regime", "higher_timeframe_bias", "selected_strategy", "decision", "entry", "stop_loss",
                 "take_profit", "reason"] + (["lean"] if VARIANT == "teach" else []),
    "additionalProperties": False,
}
TEST_NOTE = (
    "\n\n## TEST MODE (this session)\nANALYSIS ONLY. You receive one image with four panels (D1, H4, H1, M15 candles, "
    "price on the right axis, dates hidden) plus the current price. No news feed, volume, order book or backtest "
    "statistics are available: treat them as UNKNOWN and do not invent them. If you trade, the order is filled at the "
    "current price at market; give stop_loss and take_profit as exact prices. If NO_TRADE, set entry, stop_loss and "
    "take_profit to 0. Keep reason under 80 words."
)


def load():
    D = json.loads(BARS.read_text())
    out = {}
    for s in SYMS:
        for tf in DUR:
            d = pd.DataFrame(D[f"{s}_{tf}"])
            d["time"] = pd.to_datetime(d.time, utc=True)
            out[s, tf] = d.set_index("time")
    return out


def moments(B):
    rng = np.random.default_rng(SEED)
    rows = []
    for s in SYMS:
        m = B[s, "M15"].index
        ok = m[(m >= WIN[0]) & (m <= WIN[1]) & (m.weekday < 5) & (m.hour >= 7) & (m.hour < 20)]
        for t in np.sort(rng.choice(ok, PER, replace=False)):
            rows.append((s, pd.Timestamp(t)))
    return rows


def atr(d, n=14):
    tr = pd.concat([d.high - d.low, (d.high - d.close.shift()).abs(), (d.low - d.close.shift()).abs()], axis=1).max(axis=1)
    return tr.rolling(n).mean().iloc[-1]


def chart(B, s, T):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, axes = plt.subplots(2, 2, figsize=(14, 9), dpi=72)
    info = {}
    for ax, tf in zip(axes.flat, ("D1", "H4", "H1", "M15")):
        d = B[s, tf]
        d = d[d.index + DUR[tf] <= T].tail(SHOW[tf])                        # only bars CLOSED before T
        o, h, l, c = (d[k].to_numpy() for k in ("open", "high", "low", "close"))
        x = np.arange(len(d))
        col = np.where(c >= o, "#26a69a", "#ef5350")
        ax.vlines(x, l, h, color=col, linewidth=1)
        ax.bar(x, np.maximum(abs(c - o), (h.max() - l.min()) * 0.002), bottom=np.minimum(o, c), color=col, width=0.7)
        ax.set_title(tf, loc="left", fontsize=12)
        ax.set_xticks([])
        ax.yaxis.tick_right()
        ax.grid(alpha=0.2)
        info[tf] = atr(B[s, tf][B[s, tf].index + DUR[tf] <= T])
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png")
    plt.close(fig)
    return buf.getvalue(), info


def run():
    from backtest.vision_chart_study import client
    OUT.mkdir(parents=True, exist_ok=True)
    B = load()
    system = Path(PROMPT).read_text(encoding="utf-8") + TEST_NOTE
    done = {json.loads(l)["id"] for l in DEC.open()} if DEC.exists() else set()
    cl = client()
    for s, T in moments(B):
        cid = f"{s}_{T:%Y%m%d%H%M}"
        if cid in done:
            continue
        png, a = chart(B, s, T)
        (OUT / f"{cid}.png").write_bytes(png)
        px = float(B[s, "M15"].loc[T, "open"])
        text = (f"INSTRUMENT: {s} (FundedNext CFD, MT5 broker data). Current price: {px}. "
                f"Time now: {T:%A} {T:%H:%M} UTC (date hidden). ATR(14): D1 {a['D1']:.5g}, H4 {a['H4']:.5g}, "
                f"H1 {a['H1']:.5g}, M15 {a['M15']:.5g}. Round-trip cost about {COST[s] * px:.5g} price units. "
                f"Account $15,000, risk 0.25 % per trade. Macro / news: UNKNOWN. Decide now: BUY, SELL or NO_TRADE.")
        m = cl.messages.create(
            model=MODEL, max_tokens=8000,
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            output_config={"format": {"type": "json_schema", "schema": SCHEMA}},
            messages=[{"role": "user", "content": [
                {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": base64.standard_b64encode(png).decode()}},
                {"type": "text", "text": text}]}])
        txt = next((b.text for b in m.content if b.type == "text"), "{}")
        try:
            d = json.loads(txt)
        except json.JSONDecodeError:
            d = {"decision": None, "reason": txt[:300]}
        u = m.usage
        rec = {"id": cid, "sym": s, "T": str(T), "price": px, **d, "in": u.input_tokens, "out": u.output_tokens,
               "cache_r": u.cache_read_input_tokens, "cache_w": u.cache_creation_input_tokens}
        with DEC.open("a") as f:
            f.write(json.dumps(rec) + "\n")
        print(cid, d.get("decision"), d.get("entry"), d.get("stop_loss"), d.get("take_profit"), flush=True)


def outcome(B, r):
    s, T, d = r.sym, pd.Timestamp(r.T), 1 if r.decision == "BUY" else -1
    e, sl, tp = r.price, r.stop_loss, r.take_profit
    if not (d * (tp - e) > 0 and d * (e - sl) > 0):
        return "invalid", np.nan, None
    m = B[s, "M15"]
    m = m[(m.index >= T) & (m.index < T + pd.Timedelta(days=5))]
    risk = abs(e - sl)
    for t, b in m.iterrows():
        hit_sl = b.low <= sl if d > 0 else b.high >= sl
        hit_tp = b.high >= tp if d > 0 else b.low <= tp
        if hit_sl:
            return "SL", -1 - COST[s] * e / risk, t
        if hit_tp:
            return "TP", abs(tp - e) / risk - COST[s] * e / risk, t
    x = m.close.iloc[-1]
    return "time", d * (x - e) / risk - COST[s] * e / risk, m.index[-1]


def lean_hit(B, r, k=2.0):
    """Does price move k x H1 ATR in the leaned direction before k x H1 ATR against (5 days, M15 bars)?"""
    s, T, d = r.sym, pd.Timestamp(r.T), 1 if r.lean == "BUY" else -1
    h1 = B[s, "H1"]
    a = atr(h1[h1.index + DUR["H1"] <= T])
    m = B[s, "M15"]
    m = m[(m.index >= T) & (m.index < T + pd.Timedelta(days=5))]
    for _, b in m.iterrows():
        up, dn = b.high >= r.price + k * a, b.low <= r.price - k * a
        if up and dn:
            return np.nan
        if up or dn:
            return float((up and d > 0) or (dn and d < 0))
    return np.nan


def score():
    B = load()
    D = pd.DataFrame([json.loads(l) for l in DEC.open()])
    if "lean" in D:
        D["lean_ok"] = [lean_hit(B, r) if r.lean in ("BUY", "SELL") else np.nan for r in D.itertuples()]
        ok = D.lean_ok.dropna()
        print(f"LEAN (2 H1-ATR up vs down first): {int(ok.sum())} right of {len(ok)} = {100 * ok.mean():.0f} % "
              f"(coin flip 50 %, z {(ok.mean() - 0.5) / np.sqrt(0.25 / len(ok)):.2f}) | BUY leans {(D.lean == 'BUY').sum()}")
        print(D.groupby("sym").lean_ok.mean().round(2).to_dict())
    res = [outcome(B, r) if r.decision in ("BUY", "SELL") else ("no trade", np.nan, None) for r in D.itertuples()]
    D["result"], D["R"], D["exit_t"] = zip(*res)
    D["rr"] = np.where(D.decision.isin(["BUY", "SELL"]), (D.take_profit - D.price).abs() / (D.price - D.stop_loss).abs(), np.nan)
    D.to_csv(OUT / "results.csv", index=False)
    tr = D[D.result.isin(["TP", "SL", "time"])]
    t = tr.R.mean() / tr.R.std(ddof=1) * np.sqrt(len(tr)) if len(tr) > 2 else np.nan
    print(f"{len(D)} moments | BUY {(D.decision == 'BUY').sum()} SELL {(D.decision == 'SELL').sum()} "
          f"NO_TRADE {(D.decision == 'NO_TRADE').sum()} invalid {(D.result == 'invalid').sum()}")
    print(f"trades {len(tr)} | TP {(tr.result == 'TP').sum()} SL {(tr.result == 'SL').sum()} time-out {(tr.result == 'time').sum()} | "
          f"win {100 * (tr.R > 0).mean():.0f} % | avg R {tr.R.mean():+.3f} (t {t:.2f}) | total {tr.R.sum():+.1f} R "
          f"= ${tr.R.sum() * 37.5:+,.0f} at 0.25 % of $15k | median planned RR {tr.rr.median():.2f}")
    with pd.option_context("display.width", 220, "display.max_rows", 200, "display.max_colwidth", 70):
        print(tr.groupby("sym").agg(n=("R", "size"), win=("R", lambda x: (x > 0).mean()), avgR=("R", "mean"), totR=("R", "sum")).round(2).to_string())
        print(tr.groupby("decision").R.agg(["count", "mean"]).round(3).to_string())
        print(D[["id", "decision", "price", "stop_loss", "take_profit", "result", "R"]].round(3).to_string(index=False))
    usage = D[["in", "out", "cache_r", "cache_w"]].sum()
    print("tokens", usage.to_dict(), "| est. cost $%.2f" % ((usage["in"] * 0.10 + usage["cache_r"] * 0.01
                                                          + usage["cache_w"] * 0.125 + usage["out"] * 0.50) / 1e6))


if __name__ == "__main__":
    {"run": run, "score": score}[sys.argv[1]]()
