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
PROMPT = {"master": "prompts/forex_master_prompt.md", "teach": "prompts/teach_trader_prompt.md",
          "teach_data": "prompts/teach_trader_prompt.md"}[VARIANT]
DATA = VARIANT == "teach_data"                                       # + indicator / level table as text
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
                 "take_profit", "reason"] + (["lean"] if VARIANT.startswith("teach") else []),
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


def ind_table(B, s, T) -> str:
    """Indicator values per timeframe + key levels, all from bars closed before T."""
    lines = ["TF   | close | EMA20 | EMA50 | EMA200 | RSI14 | MACD hist | ADX14 | ATR14 | Boll %B | 20-bar high | 20-bar low | pos in 20-bar range"]
    for tf in ("D1", "H4", "H1", "M15"):
        d = B[s, tf]
        d = d[d.index + DUR[tf] <= T]
        c, h, l = d.close, d.high, d.low
        ema = lambda n: c.ewm(span=n, adjust=False).mean().iloc[-1] if len(c) >= n else float("nan")
        dl = c.diff()
        rs = dl.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean() / (-dl.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
        rsi = 100 - 100 / (1 + rs.iloc[-1])
        macd = c.ewm(span=12, adjust=False).mean() - c.ewm(span=26, adjust=False).mean()
        mh = (macd - macd.ewm(span=9, adjust=False).mean()).iloc[-1]
        tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
        up, dn = h.diff(), -l.diff()
        pdm = pd.Series(np.where((up > dn) & (up > 0), up, 0.0), index=d.index)
        mdm = pd.Series(np.where((dn > up) & (dn > 0), dn, 0.0), index=d.index)
        atr_ = tr.ewm(alpha=1 / 14, adjust=False).mean()
        pdi = 100 * pdm.ewm(alpha=1 / 14, adjust=False).mean() / atr_
        mdi = 100 * mdm.ewm(alpha=1 / 14, adjust=False).mean() / atr_
        adx = (100 * (pdi - mdi).abs() / (pdi + mdi)).ewm(alpha=1 / 14, adjust=False).mean().iloc[-1]
        m20, sd = c.rolling(20).mean().iloc[-1], c.rolling(20).std().iloc[-1]
        bb = (c.iloc[-1] - (m20 - 2 * sd)) / (4 * sd) if sd > 0 else float("nan")
        hi, lo = h.tail(20).max(), l.tail(20).min()
        f = lambda x: f"{x:.5g}"
        lines.append(f"{tf:4} | {f(c.iloc[-1])} | {f(ema(20))} | {f(ema(50))} | {f(ema(200))} | {rsi:.1f} | {f(mh)} | {adx:.1f} | "
                     f"{f(atr_.iloc[-1])} | {bb:.2f} | {f(hi)} | {f(lo)} | {(c.iloc[-1] - lo) / (hi - lo):.0%}")
    m = B[s, "M15"]
    m = m[m.index < T]
    day0 = T.normalize()
    prev_day = m[(m.index >= day0 - pd.Timedelta(days=1)) & (m.index < day0)]
    wk0 = day0 - pd.Timedelta(days=T.weekday())
    prev_wk = m[(m.index >= wk0 - pd.Timedelta(days=7)) & (m.index < wk0)]
    asia = m[(m.index >= day0) & (m.index < day0 + pd.Timedelta(hours=7))]
    lv = lambda x, n: f"{n} high {x.high.max():.5g} / low {x.low.min():.5g}" if len(x) else f"{n} UNKNOWN"
    h1 = B[s, "H1"]
    h1 = h1[h1.index + DUR["H1"] <= T].tail(10)
    last = "; ".join(f"O {r.open:.5g} H {r.high:.5g} L {r.low:.5g} C {r.close:.5g}" for r in h1.itertuples())
    return ("\nINDICATORS (bars closed before now):\n" + "\n".join(lines) + "\nLEVELS: " + lv(prev_day, "previous day") + "; "
            + lv(prev_wk, "previous week") + "; " + lv(asia, "today's Asian session (00-07 UTC)")
            + "\nLAST 10 H1 CANDLES (oldest first): " + last + "\n" + ict_block(B, s, T, prev_day, prev_wk))


def swings(d, k=2):
    """Fractal swing highs / lows (k bars each side), only ones confirmed before the last bar."""
    h, l = d.high.to_numpy(), d.low.to_numpy()
    sh = [i for i in range(k, len(d) - k) if h[i] == h[i - k:i + k + 1].max()]
    sl = [i for i in range(k, len(d) - k) if l[i] == l[i - k:i + k + 1].min()]
    return sh, sl


def ict_block(B, s, T, prev_day, prev_wk) -> str:
    """ICT / SMC reading as numbers: structure (BOS / CHoCH), unfilled FVGs, order blocks, premium / discount,
    equal highs / lows, liquidity sweeps, killzone - all from bars closed before T."""
    out = ["ICT / SMC (computed, bars closed before now):"]
    px = None
    for tf in ("H4", "H1", "M15"):
        d = B[s, tf]
        d = d[d.index + DUR[tf] <= T].tail(150).reset_index()
        o, h, l, c = (d[k].to_numpy() for k in ("open", "high", "low", "close"))
        px = c[-1] if tf == "M15" else px
        a = atr(d.set_index("time"))
        sh, sl = swings(d)
        # structure: walk closes through swing levels in time order
        trend, events = 0, []
        for i in range(len(d)):
            hs = [j for j in sh if j + 2 < i]
            ls = [j for j in sl if j + 2 < i]
            if hs and c[i] > h[hs[-1]] and (i == 0 or c[i - 1] <= h[hs[-1]]):
                events.append(("CHoCH up" if trend < 0 else "BOS up", i, h[hs[-1]]))
                trend = 1
            if ls and c[i] < l[ls[-1]] and (i == 0 or c[i - 1] >= l[ls[-1]]):
                events.append(("CHoCH down" if trend > 0 else "BOS down", i, l[ls[-1]]))
                trend = -1
        ev = events[-1] if events else None
        st = f"last {ev[0]} at {ev[2]:.5g}, {len(d) - 1 - ev[1]} bars ago" if ev else "no break"
        # unfilled fair value gaps (last 60 bars), nearest above / below price
        gaps = []
        for i in range(max(2, len(d) - 60), len(d)):
            if l[i] > h[i - 2] and l[i + 1:].min(initial=np.inf) > h[i - 2]:
                gaps.append(("bull", h[i - 2], l[i]))
            if h[i] < l[i - 2] and h[i + 1:].max(initial=-np.inf) < l[i - 2]:
                gaps.append(("bear", h[i], l[i - 2]))
        last = c[-1]
        above = sorted([g for g in gaps if g[1] > last], key=lambda g: g[1])[:1]
        below = sorted([g for g in gaps if g[2] < last], key=lambda g: -g[2])[:1]
        fv = ", ".join(f"{g[0]} FVG {g[1]:.5g}-{g[2]:.5g} ({'above' if g in above else 'below'})" for g in above + below) or "none unfilled"
        # order blocks: last opposite candle before the latest displacement (body > 1.5 ATR)
        ob = []
        for side in (1, -1):
            idx = [i for i in range(1, len(d)) if side * (c[i] - o[i]) > 1.5 * a]
            if idx:
                j = idx[-1] - 1
                while j > 0 and side * (c[j] - o[j]) > 0:
                    j -= 1
                ob.append(f"{'bullish' if side > 0 else 'bearish'} OB {l[j]:.5g}-{h[j]:.5g} ({len(d) - 1 - j} bars ago)")
        # equal highs / lows among the last swings
        eqh = [h[a_] for a_, b_ in zip(sh[-6:], sh[-5:]) if abs(h[a_] - h[b_]) < 0.1 * a]
        eql = [l[a_] for a_, b_ in zip(sl[-6:], sl[-5:]) if abs(l[a_] - l[b_]) < 0.1 * a]
        rng_hi, rng_lo = (h[sh[-1]] if sh else h.max()), (l[sl[-1]] if sl else l.min())
        hi_, lo_ = max(rng_hi, h[-20:].max()), min(rng_lo, l[-20:].min())
        pd_ = (last - lo_) / (hi_ - lo_) if hi_ > lo_ else 0.5
        out.append(f"{tf}: structure {st}; {fv}; {'; '.join(ob) or 'no displacement OB'}; "
                   f"dealing range {lo_:.5g}-{hi_:.5g}, price at {pd_:.0%} ({'premium' if pd_ > 0.5 else 'discount'}, equilibrium {(hi_ + lo_) / 2:.5g}); "
                   f"equal highs {', '.join(f'{x:.5g}' for x in eqh) or 'none'}; equal lows {', '.join(f'{x:.5g}' for x in eql) or 'none'}")
    # liquidity sweeps of the previous day / week high-low in the last 4 hours
    m = B[s, "M15"]
    m = m[(m.index < T) & (m.index >= T - pd.Timedelta(hours=4))]
    sw = []
    for nm, x in (("previous day", prev_day), ("previous week", prev_wk)):
        if len(x) and len(m):
            if m.high.max() > x.high.max() and m.close.iloc[-1] < x.high.max():
                sw.append(f"buy-side liquidity above the {nm} high {x.high.max():.5g} swept and price back below")
            if m.low.min() < x.low.min() and m.close.iloc[-1] > x.low.min():
                sw.append(f"sell-side liquidity below the {nm} low {x.low.min():.5g} swept and price back above")
    hr = T.hour + T.minute / 60
    kz = "London killzone" if 7 <= hr < 10 else "New York killzone" if 12 <= hr < 15 else "London close" if 15 <= hr < 16 else "outside killzones"
    out.append("Liquidity (last 4 h): " + ("; ".join(sw) or "no sweep of previous day/week high or low") + f". Session: {kz}.")
    return "\n".join(out)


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
        if DATA:
            text += ind_table(B, s, T)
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
