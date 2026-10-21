"""
Daily history (Yahoo, as far back as it goes) for the FundedNext stocks, indices and commodities that are not in the live set
(owner 2026-10-22: "stocks, indices, commodities we need to check").

    python -m tools.fetch_yahoo_fn_d1

Writes data/fn_d1/<FundedNext symbol>.csv (time UTC, open, high, low, close).  Stocks are dividend / split adjusted.
SPCX is left out (listed 2026-06, too short).
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import pandas as pd
import yfinance as yf

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "fn_d1"
TICKERS = {
    # indices
    "SPX500": "^GSPC", "US30": "^DJI", "US2000": "^RUT", "GER30": "^GDAXI", "UK100": "^FTSE", "FRA40": "^FCHI",
    "EUSTX50": "^STOXX50E", "JP225": "^N225", "HK50": "^HSI", "AUS200": "^AXJO", "SWI20": "^SSMI", "NTH25": "^AEX",
    # commodities
    "XAGUSD": "SI=F", "XPTUSD": "PL=F", "USOUSD": "CL=F", "UKOUSD": "BZ=F",
    # stocks
    "AAPL": "AAPL", "AMD": "AMD", "AMZN": "AMZN", "BABA": "BABA", "GOOG": "GOOG", "INTC": "INTC", "KO": "KO", "META": "META",
    "MSFT": "MSFT", "NFLX": "NFLX", "NKE": "NKE", "NVDA": "NVDA", "TSLA": "TSLA",
    "ADS": "ADS.DE", "BAYN": "BAYN.DE", "BMW": "BMW.DE", "MBG": "MBG.DE", "VOW3": "VOW3.DE", "MC": "MC.PA",
}


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    for sym, t in TICKERS.items():
        df = yf.download(t, period="max", interval="1d", auto_adjust=True, progress=False)
        if df is None or df.empty:
            print(f"{sym:8} {t:10} NO DATA", flush=True)
            continue
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        df = df.rename(columns=str.lower)[["open", "high", "low", "close"]].dropna()
        df = df[(df.high > df.low) & (df.close > 0) & (df.open > 0)]          # drops close-only rows of old index history
        df.index = pd.to_datetime(df.index).tz_localize(None).tz_localize("UTC") + pd.Timedelta(hours=21)
        df.rename_axis("time").reset_index().to_csv(OUT / f"{sym}.csv", index=False)
        print(f"{sym:8} {t:10} {len(df):6} days from {df.index[0]:%Y-%m-%d}", flush=True)
        time.sleep(0.4)
    return 0


if __name__ == "__main__":
    sys.exit(main())
