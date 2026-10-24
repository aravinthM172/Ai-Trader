"""
Binance USD-M futures order-book depth snapshots (every ~30 s, cumulative bid / ask notional within 1-5 % of price) ->
5-minute "heat map" features (owner 2026-10-24: heat maps).
    python -m tools.build_bookdepth BTCUSDT 2023-01-01 2026-09-30
Writes data/bookdepth/<SYM>.pkl, one row per 5-min bar (UTC, last snapshot in the bar):
  bid1..bid5 / ask1..ask5   notional within -k % / +k %
  imb1, imb2, imb5          (bid - ask) / (bid + ask) within 1 / 2 / 5 %
Daily zips cached in data/bookdepth/raw/<SYM>/.
"""
from __future__ import annotations

import io
import sys
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
URL = "https://data.binance.vision/data/futures/um/daily/bookDepth/{s}/{s}-bookDepth-{d}.zip"


def get(sym: str, day: str) -> pd.DataFrame | None:
    p = ROOT / "data" / "bookdepth" / "raw" / sym / f"{day}.zip"
    if not p.exists():
        try:
            raw = urllib.request.urlopen(URL.format(s=sym, d=day), timeout=60).read()
        except Exception:  # noqa: BLE001 - missing day
            return None
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(raw)
    with zipfile.ZipFile(p) as zf:
        d = pd.read_csv(io.BytesIO(zf.read(zf.namelist()[0])))
    d = d[pd.to_numeric(d["percentage"], errors="coerce").notna()]
    d["timestamp"] = pd.to_datetime(d["timestamp"], utc=True)
    w = d.pivot_table(index="timestamp", columns="percentage", values="notional", aggfunc="last")
    w.columns = [f"{'bid' if float(c) < 0 else 'ask'}{abs(int(float(c)))}" for c in w.columns]
    return w.resample("5min").last()


def main() -> None:
    sym, a, b = sys.argv[1], sys.argv[2], sys.argv[3]
    days = [str(x.date()) for x in pd.date_range(a, b)]
    with ThreadPoolExecutor(8) as ex:
        parts = [x for x in ex.map(lambda d: get(sym, d), days) if x is not None]
    D = pd.concat(parts).sort_index()
    D = D[~D.index.duplicated()]
    for k in (1, 2, 5):
        D[f"imb{k}"] = (D[f"bid{k}"] - D[f"ask{k}"]) / (D[f"bid{k}"] + D[f"ask{k}"])
    out = ROOT / "data" / "bookdepth" / f"{sym}.pkl"
    D.to_pickle(out)
    print(sym, len(parts), "days", len(D), "bars", D.index[0], "->", D.index[-1], flush=True)


if __name__ == "__main__":
    main()
