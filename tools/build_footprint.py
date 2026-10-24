"""
Binance spot aggTrades (every trade, with the aggressor side) -> 5-minute footprint bars (owner 2026-10-24: footprint,
time and sales, imbalance levels, absorption).
    python -m tools.build_footprint BTCUSDT 2024-10 2026-09
One monthly zip at a time from data.binance.vision (SHA-256 checked), streamed in chunks, deleted after the month is
written to data/footprint/<SYM>/<YYYY-MM>.pkl.  Per 5-min bar (UTC):
  open high low close, vol, buy (aggressor buy volume), delta = buy - sell, trades,
  big_buy / big_sell   volume of single prints >= BIG (time and sales "large lots"),
  stk_buy / stk_sell   longest run of stacked diagonal imbalances (ask volume at level p >= 3x bid volume at p-1, and
                       the mirror), stk_buy_lo / stk_sell_hi = edge of the longest stack (the "imbalance level"),
  low_sell / low_buy   sell / buy volume in the two lowest price levels; high_buy / high_sell the same at the top,
  lvl_avg              average volume per level in the bar,
  poc                  price level with the most volume in the bar.
Level size TICK per symbol (~0.01 % of price).
"""
from __future__ import annotations

import hashlib
import io
import sys
import urllib.request
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
URL = "https://data.binance.vision/data/spot/monthly/aggTrades/{s}/{s}-aggTrades-{m}.zip"
TICK = {"BTCUSDT": 10.0, "ETHUSDT": 0.5}
BIG = {"BTCUSDT": 2.0, "ETHUSDT": 50.0}
RATIO = 3.0


def fetch(sym: str, month: str) -> Path | None:
    tmp = ROOT / "data" / "footprint" / "_tmp" / f"{sym}-{month}.zip"
    tmp.parent.mkdir(parents=True, exist_ok=True)
    url = URL.format(s=sym, m=month)
    for _ in range(3):
        try:
            urllib.request.urlretrieve(url, tmp)
            want = urllib.request.urlopen(url + ".CHECKSUM", timeout=60).read().decode().split()[0]
            h = hashlib.sha256()
            with open(tmp, "rb") as f:
                for blk in iter(lambda: f.read(1 << 24), b""):
                    h.update(blk)
            if h.hexdigest() == want:
                return tmp
            print(sym, month, "checksum mismatch, retry", flush=True)
        except Exception as e:  # noqa: BLE001
            print(sym, month, "download error", e, flush=True)
    return None


def longest_run(mask: np.ndarray) -> tuple[int, int]:
    """Length and end index of the longest run of True."""
    best = cur = 0
    end = -1
    for i, v in enumerate(mask):
        cur = cur + 1 if v else 0
        if cur > best:
            best, end = cur, i
    return best, end


def bars(trades: pd.DataFrame, sym: str) -> pd.DataFrame:
    tick = TICK[sym]
    t = trades
    t["bar"] = t["time"].dt.floor("5min")
    t["lvl"] = np.floor(t["price"] / tick).astype(np.int64)
    t["buyq"] = np.where(t["sell_aggr"], 0.0, t["qty"])
    t["sellq"] = np.where(t["sell_aggr"], t["qty"], 0.0)
    big = t["qty"] >= BIG[sym]
    t["bigb"] = np.where(big, t["buyq"], 0.0)
    t["bigs"] = np.where(big, t["sellq"], 0.0)
    g = t.groupby("bar", sort=True)
    out = g.agg(open=("price", "first"), high=("price", "max"), low=("price", "min"), close=("price", "last"),
                vol=("qty", "sum"), buy=("buyq", "sum"), trades=("qty", "size"),
                big_buy=("bigb", "sum"), big_sell=("bigs", "sum"))
    out["delta"] = 2 * out["buy"] - out["vol"]
    L = t.groupby(["bar", "lvl"], sort=True)[["buyq", "sellq"]].sum().reset_index()
    rows = []
    for bar, b in L.groupby("bar", sort=True):
        lv = b["lvl"].to_numpy()
        full = np.arange(lv.min(), lv.max() + 1)
        bq = np.zeros(len(full))
        sq = np.zeros(len(full))
        bq[lv - lv.min()] = b["buyq"].to_numpy()
        sq[lv - lv.min()] = b["sellq"].to_numpy()
        n = len(full)
        if n >= 2:
            bi = np.zeros(n, bool)
            si = np.zeros(n, bool)
            bi[1:] = (bq[1:] >= RATIO * np.maximum(sq[:-1], 1e-12)) & (bq[1:] > 0)
            si[:-1] = (sq[:-1] >= RATIO * np.maximum(bq[1:], 1e-12)) & (sq[:-1] > 0)
            kb, eb = longest_run(bi)
            ks, es = longest_run(si)
        else:
            kb = ks = 0
            eb = es = -1
        tot = bq + sq
        rows.append((bar, kb, (full[eb - kb + 1] * tick) if kb else np.nan, ks, (full[es] * tick + tick) if ks else np.nan,
                     sq[:2].sum(), bq[:2].sum(), bq[-2:].sum(), sq[-2:].sum(), tot.sum() / n,
                     (full[tot.argmax()] + 0.5) * tick))
    F = pd.DataFrame(rows, columns=["bar", "stk_buy", "stk_buy_lo", "stk_sell", "stk_sell_hi", "low_sell", "low_buy",
                                    "high_buy", "high_sell", "lvl_avg", "poc"]).set_index("bar")
    return out.join(F)


def month(sym: str, m: str) -> None:
    dst = ROOT / "data" / "footprint" / sym / f"{m}.pkl"
    if dst.exists():
        return
    z = fetch(sym, m)
    if z is None:
        print(sym, m, "SKIPPED", flush=True)
        return
    parts = []
    with zipfile.ZipFile(z) as zf, zf.open(zf.namelist()[0]) as f:
        for ch in pd.read_csv(io.TextIOWrapper(f), header=None, usecols=[1, 2, 5, 6], chunksize=8_000_000,
                              names=["id", "price", "qty", "f", "l", "ts", "bm", "best"]):
            ch = ch[pd.to_numeric(ch["ts"], errors="coerce").notna()]
            ts = ch["ts"].astype("int64")
            unit = "us" if ts.iloc[0] > 1e14 else "ms"
            tr = pd.DataFrame({"time": pd.to_datetime(ts, unit=unit, utc=True), "price": ch["price"].astype(float),
                               "qty": ch["qty"].astype(float),
                               "sell_aggr": ch["bm"].astype(str).str.lower().eq("true").to_numpy()})
            # bars cut at chunk edges are rebuilt below from the trades of the edge bar
            parts.append(tr)
            if sum(len(p) for p in parts) > 16_000_000:
                allt = pd.concat(parts, ignore_index=True)
                last = allt["time"].iloc[-1].floor("5min")
                done = allt[allt["time"] < last]
                parts = [allt[allt["time"] >= last]]
                _save_part(sym, m, bars(done.copy(), sym))
    if parts:
        _save_part(sym, m, bars(pd.concat(parts, ignore_index=True), sym))
    P = sorted((ROOT / "data" / "footprint" / sym).glob(f"{m}.part*.pkl"))
    D = pd.concat([pd.read_pickle(p) for p in P]).sort_index()
    D.to_pickle(dst)
    for p in P:
        p.unlink()
    z.unlink()
    print(sym, m, len(D), "bars", flush=True)


def _save_part(sym, m, df):
    d = ROOT / "data" / "footprint" / sym
    d.mkdir(parents=True, exist_ok=True)
    k = len(list(d.glob(f"{m}.part*.pkl")))
    df.to_pickle(d / f"{m}.part{k:03d}.pkl")


if __name__ == "__main__":
    sym, a, b = sys.argv[1], sys.argv[2], sys.argv[3]
    for p in pd.period_range(a, b, freq="M")[::-1]:          # newest first: partial runs are still usable
        month(sym, str(p))
