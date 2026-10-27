"""
AI chart reading on the live bot's own signals (owner 2026-10-27: "AI screenshots the chart and finds candle
confirmation and all" -> Claude Haiku 5.5 vision, Batch API).

1,000 past Bot 1 signals (2018+, 250 each BTC / ETH / gold / NDX; FVG filter applied as live), each drawn as a plain
candlestick chart of the 80 H1 bars BEFORE the entry - no prices, no dates, no future.  The model is told the bot's
proposed side and answers TAKE / SKIP + confidence + reason.  It never sees the outcome; scoring happens only after
every decision is saved.
    python -m backtest.vision_chart_study render         -> reports/vision_charts/*.png + signals.csv
    python -m backtest.vision_chart_study test 5          one synchronous call per chart (prompt / format check)
    python -m backtest.vision_chart_study submit          Message Batches API (50 % price)
    python -m backtest.vision_chart_study collect         polls, writes reports/vision_chart_decisions.csv
    python -m backtest.vision_chart_study score           TAKE vs SKIP, both halves, vs random picks
Key: ANTHROPIC_API_KEY in the environment (never written to disk).
"""
from __future__ import annotations

import base64
import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

OUT = Path("reports/vision_charts")
SIG = OUT / "signals.csv"
DEC = Path("reports/vision_chart_decisions.csv")
BATCH = OUT / "batch_id.txt"
MODEL = "claude-haiku-5-5"
N_BARS, PER_SYM = 80, 250

SYSTEM = (
    "You are an experienced discretionary price-action trader reviewing trade proposals from a trend-following bot "
    "on 1-hour charts. You judge only from the chart: candle confirmation (engulfing, pin bars, strong closes, inside "
    "bars), chart patterns (channels, ranges, triangles, flags, double tops/bottoms), support and resistance, trend "
    "structure and momentum. The bot's stop is about 2 ATR from entry and its target several times further away, so "
    "it wins less than half the time and relies on a few large winners. Approve trades that a skilled chart reader "
    "would take and skip ones a skilled chart reader would avoid."
)
SCHEMA = {
    "type": "object",
    "properties": {
        "decision": {"type": "string", "enum": ["TAKE", "SKIP"]},
        "confidence": {"type": "integer", "enum": [1, 2, 3, 4, 5]},
        "reason": {"type": "string"},
    },
    "required": ["decision", "confidence", "reason"],
    "additionalProperties": False,
}


def client():
    from pip._vendor import truststore      # pip_system_certs' truststore injection breaks httpx2 TLS (RecursionError)
    truststore.extract_from_ssl()
    import anthropic
    return anthropic.Anthropic()


def render():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from backtest import candle_confirm_study as cc

    OUT.mkdir(parents=True, exist_ok=True)
    rows = []
    rng = np.random.default_rng(19)
    for sym, _, g, C in cc.bot1():
        g = g[(g.entry >= cc.FROM) & (g.k > N_BARS)]
        g = g.iloc[np.sort(rng.choice(len(g), min(PER_SYM, len(g)), replace=False))]
        for r in g.itertuples():
            a, b = r.k - N_BARS, r.k                                   # bars [a, b) = all completed before entry
            o, h, l, c = C["o"][a:b], C["h"][a:b], C["l"][a:b], C["c"][a:b]
            fig, ax = plt.subplots(figsize=(10, 5.6), dpi=80)
            x = np.arange(len(o))
            col = np.where(c >= o, "#26a69a", "#ef5350")
            ax.vlines(x, l, h, color=col, linewidth=1)
            ax.bar(x, np.maximum(abs(c - o), (h.max() - l.min()) * 0.002), bottom=np.minimum(o, c), color=col, width=0.7)
            ax.set_xticks([]), ax.set_yticks([])
            ax.set_xlim(-1, len(o) + 3)
            ax.axvline(len(o) - 0.5, color="#888", linestyle=":", linewidth=1)
            for s_ in ax.spines.values():
                s_.set_visible(False)
            fig.tight_layout()
            cid = f"{sym}_{r.k}"
            fig.savefig(OUT / f"{cid}.png")
            plt.close(fig)
            R = r.dir * (r.xp - r.ep) / r.risk - cc.COST[sym] * r.ep / r.risk
            rows.append({"id": cid, "sym": sym, "entry": r.entry, "dir": int(r.dir), "R": R})
    pd.DataFrame(rows).to_csv(SIG, index=False)
    print("rendered", len(rows), "charts ->", OUT)


def params(row):
    img = base64.standard_b64encode((OUT / f"{row.id}.png").read_bytes()).decode()
    side = "BUY (long)" if row.dir > 0 else "SELL (short)"
    return {
        "model": MODEL,
        "max_tokens": 4000,
        "system": SYSTEM,
        "output_config": {"format": {"type": "json_schema", "schema": SCHEMA}},
        "messages": [{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": img}},
            {"type": "text", "text": f"The chart shows the last 80 one-hour candles; the dotted line is now. "
                                     f"The bot proposes to {side} at the open of the next candle. TAKE or SKIP?"},
        ]}],
    }


def parse(msg) -> dict:
    txt = next((b.text for b in msg.content if b.type == "text"), "")
    try:
        d = json.loads(txt)
    except json.JSONDecodeError:
        return {"decision": None, "confidence": None, "reason": txt[:200]}
    return {k: d.get(k) for k in ("decision", "confidence", "reason")}


def test(n):
    S = pd.read_csv(SIG).sample(n, random_state=1)
    cl = client()
    for r in S.itertuples():
        m = cl.messages.create(**params(r))
        print(r.id, r.dir, parse(m), m.usage.input_tokens, m.usage.output_tokens)


def submit():
    from anthropic.types.message_create_params import MessageCreateParamsNonStreaming
    from anthropic.types.messages.batch_create_params import Request
    S = pd.read_csv(SIG)
    done = set(pd.read_csv(DEC).id) if DEC.exists() else set()
    reqs = [Request(custom_id=r.id, params=MessageCreateParamsNonStreaming(**params(r))) for r in S.itertuples() if r.id not in done]
    b = client().messages.batches.create(requests=reqs)
    BATCH.write_text(b.id)
    print("batch", b.id, len(reqs), "requests", b.processing_status)


def collect():
    cl = client()
    bid = BATCH.read_text().strip()
    while True:
        b = cl.messages.batches.retrieve(bid)
        print(time.strftime("%H:%M:%S"), b.processing_status, b.request_counts, flush=True)
        if b.processing_status == "ended":
            break
        time.sleep(60)
    rows, tin, tout = [], 0, 0
    for res in cl.messages.batches.results(bid):
        if res.result.type == "succeeded":
            m = res.result.message
            tin, tout = tin + m.usage.input_tokens, tout + m.usage.output_tokens
            rows.append({"id": res.custom_id, **parse(m)})
        else:
            rows.append({"id": res.custom_id, "decision": None, "confidence": None, "reason": res.result.type})
    D = pd.DataFrame(rows)
    if DEC.exists():
        D = pd.concat([pd.read_csv(DEC), D]).drop_duplicates("id", keep="last")
    D.to_csv(DEC, index=False)
    print("saved", len(D), "decisions | tokens in", tin, "out", tout,
          "| est. cost $%.2f (batch 50 %%)" % ((tin * 0.10 + tout * 0.50) / 1e6 * 0.5))


def score():
    S = pd.read_csv(SIG, parse_dates=["entry"]).merge(pd.read_csv(DEC), on="id")
    S = S[S.decision.isin(["TAKE", "SKIP"])].sort_values("entry").reset_index(drop=True)
    S["half"] = np.where(S.index < int(len(S) * 0.6), "first60", "last40")
    t = lambda x: x.mean() / x.std(ddof=1) * np.sqrt(len(x)) if len(x) > 2 else np.nan
    print(f"{len(S)} decisions, TAKE {100 * (S.decision == 'TAKE').mean():.0f} %, all signals avg R {S.R.mean():+.3f}")
    print(S.pivot_table(index="decision", columns="half", values="R", aggfunc=["count", "mean"]).round(3).to_string())
    tk, sk = S[S.decision == "TAKE"].R, S[S.decision == "SKIP"].R
    print(f"TAKE {tk.mean():+.3f} (n {len(tk)})  SKIP {sk.mean():+.3f} (n {len(sk)}, t {t(sk):.2f})  "
          f"diff t {(tk.mean() - sk.mean()) / np.sqrt(tk.var() / len(tk) + sk.var() / len(sk)):.2f}")
    rng = np.random.default_rng(7)
    rnd = np.array([S.R.values[rng.choice(len(S), len(tk), replace=False)].mean() for _ in range(9999)])
    print(f"TAKE beats {100 * (tk.mean() > rnd).mean():.1f} % of random picks of the same size")
    print("\nby confidence:\n", S.groupby(["decision", "confidence"]).R.agg(["count", "mean"]).round(3).to_string())
    print("\nby market:\n", S.pivot_table(index="sym", columns="decision", values="R", aggfunc="mean").round(3).to_string())
    print("\n$R/yr if SKIPs were skipped: %+.1f R per year" % (-sk.sum() / ((S.entry.max() - S.entry.min()).days / 365.25)
                                                              * (1 / (len(S) / len(pd.read_csv(SIG))))))


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    {"render": render, "submit": submit, "collect": collect, "score": score}.get(cmd, lambda: None)() if cmd != "test" \
        else test(int(sys.argv[2]) if len(sys.argv) > 2 else 3)
