"""
S&P 500 stocks from Yahoo's free chart endpoint, exactly what github Jakeschincariol/day-trader-skill uses:
5-minute bars for the last 60 days + 1 year of daily bars (for its scanner setups).
    python -m tools.fetch_us_stocks_5m
Writes data/us_stocks/5m/<TICKER>.pkl and data/us_stocks/1d/<TICKER>.pkl (UTC index; open high low close volume).
Ticker list: github datasets/s-and-p-500-companies constituents.csv.  ~0.4 s between requests.
"""
import io
import json
import time
import urllib.request
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1] / "data" / "us_stocks"
LIST = "https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv"
URL = "https://query1.finance.yahoo.com/v8/finance/chart/{t}?interval={i}&range={r}"


def get(t, interval, rng):
    req = urllib.request.Request(URL.format(t=t, i=interval, r=rng), headers={"User-Agent": "Mozilla/5.0"})
    j = json.loads(urllib.request.urlopen(req, timeout=30).read())["chart"]["result"][0]
    q = j["indicators"]["quote"][0]
    d = pd.DataFrame({k: q[k] for k in ("open", "high", "low", "close", "volume")},
                     index=pd.to_datetime(j["timestamp"], unit="s", utc=True)).dropna()
    return d


def main():
    tick = pd.read_csv(io.BytesIO(urllib.request.urlopen(LIST, timeout=30).read()))["Symbol"].str.replace(".", "-")
    for k in ("5m", "1d"):
        (ROOT / k).mkdir(parents=True, exist_ok=True)
    ok = 0
    for t in tick:
        for k, rng in (("5m", "60d"), ("1d", "1y")):
            p = ROOT / k / f"{t}.pkl"
            if p.exists():
                continue
            for _ in range(3):
                try:
                    get(t, k, rng).to_pickle(p)
                    break
                except Exception:  # noqa: BLE001
                    time.sleep(2)
            time.sleep(0.4)
        ok += (ROOT / "5m" / f"{t}.pkl").exists()
    print("stocks with 5m data:", ok, "of", len(tick))


if __name__ == "__main__":
    main()
