"""
Live feed from the desktop widget to the dashboard.  Plain data handling only: this file never talks to MT5.

The widget (tools/mt5_widget.py) hands over what it already read.  LiveFeed saves it to state/live/<name>.json
on this PC (read by mcp_server/dashboard_mcp.py) and, with --publish, sends it to the dashboard's /api/live
with the same DASHBOARD_URL / DASHBOARD_PUSH_TOKEN as tools/push_journal.py.
"""
from __future__ import annotations

import gzip
import json
import os
import re
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LIVE_DIR = ROOT / "state" / "live"
EVERY_S = 3.0
HISTORY = 200
TIMEFRAMES = ("M1", "M5", "M15", "H1", "H4", "D1")
BARS, BAR_SYMBOLS, BARS_EVERY_S = 300, 6, 30.0   # candles per timeframe, markets, seconds between uploads


def setting(key: str, root: Path = ROOT) -> str:
    """One setting from the environment, .env.dashboard or .env (only that line is used)."""
    if os.getenv(key):
        return os.getenv(key, "").strip()
    for name in (".env.dashboard", ".env"):
        try:
            lines = (root / name).read_text(encoding="utf-8-sig").splitlines()
        except Exception:
            continue
        for line in lines:
            k, _, v = line.partition("=")
            if k.strip() == key:
                return v.strip().strip("\"'")
    return ""


def closed_trades(deals, offset: float = 0.0, limit: int = HISTORY) -> list[dict]:
    """MT5 deals -> fully closed positions, newest first.  `offset` = server clock - UTC in seconds."""
    by_pos: dict[int, list] = {}
    for d in deals:
        if d.type in (0, 1) and d.position_id:
            by_pos.setdefault(d.position_id, []).append(d)
    out = []
    for pid, ds in by_pos.items():
        ds.sort(key=lambda d: d.time)
        ins = [d for d in ds if d.entry == 0]
        outs = [d for d in ds if d.entry in (1, 2, 3)]
        vin, vout = sum(d.volume for d in ins), sum(d.volume for d in outs)
        if not ins or not outs or vout < vin - 1e-9:
            continue                                                # still (partly) open
        profit = sum(d.profit for d in ds)
        commission = sum(d.commission + getattr(d, "fee", 0.0) for d in ds)
        swap = sum(d.swap for d in ds)
        out.append({"ticket": pid, "symbol": ins[0].symbol, "type": "BUY" if ins[0].type == 0 else "SELL",
                    "volume": round(vin, 4), "time_open": ins[0].time - offset, "time_close": outs[-1].time - offset,
                    "price_open": round(sum(d.price * d.volume for d in ins) / vin, 5),
                    "price_close": round(sum(d.price * d.volume for d in outs) / vout, 5),
                    "profit": round(profit, 2), "commission": round(commission, 2), "swap": round(swap, 2),
                    "net": round(profit + commission + swap, 2)})
    out.sort(key=lambda t: t["time_close"], reverse=True)
    return out[:limit]


def snapshot(data: dict, firm: str, alerts: list, meters: dict) -> dict:
    """What leaves the widget for one account."""
    keys = ("login", "server", "currency", "time", "equity", "balance", "margin", "initial", "closed_today",
            "trades_today", "day_start_balance", "trading_days", "orders", "positions", "history", "specs")
    return {**{k: data[k] for k in keys if k in data}, "firm": firm,
            "alerts": [[lv, txt] for lv, txt in alerts],
            "meters": [{"fraction": round(float(f), 4), "text": txt, "kind": kind}
                       for k in ("daily", "max", "third") if k in meters for f, txt, kind in [meters[k]]]}


class LiveFeed:
    """Keeps only the newest snapshot and ships it from its own thread, so the widget never waits on the network."""

    def __init__(self, name: str, publish: bool, *, live_dir: Path = LIVE_DIR, root: Path = ROOT, start: bool = True) -> None:
        self.name = re.sub(r"[^\w-]", "_", name or "main")
        self.publish, self.dir, self.root = publish, live_dir, root
        self.latest: dict | None = None
        self.note = ""                                              # shown in the widget footer
        self._sent = None
        self._bars: dict | None = None
        if start:
            threading.Thread(target=self._loop, daemon=True).start()

    def offer(self, snap: dict) -> None:
        self.latest = snap

    def offer_bars(self, login, symbols: dict) -> None:
        self._bars = {"login": login, "symbols": symbols}

    def _post(self, url: str, token: str, path: str, body: bytes) -> None:
        req = urllib.request.Request(url.rstrip("/") + path, data=gzip.compress(body), method="POST", headers={
            "Authorization": f"Bearer {token}", "Content-Type": "application/json", "Content-Encoding": "gzip"})
        with urllib.request.urlopen(req, timeout=10):
            pass

    def _loop(self) -> None:
        while True:
            time.sleep(EVERY_S)
            self.step()

    def step(self) -> None:
        snap = self.latest
        if snap is None or snap.get("time") == self._sent:
            return
        self._sent = snap.get("time")
        try:
            body = json.dumps(snap).encode()
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp = self.dir / f"{self.name}.tmp"
            tmp.write_bytes(body)
            os.replace(tmp, self.dir / f"{self.name}.json")
        except Exception:
            self.note = "could not save locally"
            return
        if not self.publish:
            return
        url, token = setting("DASHBOARD_URL", self.root), setting("DASHBOARD_PUSH_TOKEN", self.root)
        if not (url.startswith(("https://", "http://127.0.0.1")) and token):
            self.note = "web: set DASHBOARD_URL / TOKEN"
            return
        try:
            self._post(url, token, "/api/live", body)
            bars, self._bars = self._bars, None
            if bars:
                self._post(url, token, "/api/bars", json.dumps(bars).encode())
            self.note = "web ✓"
        except Exception as e:
            self.note = f"web ✕ {getattr(e, 'code', '') or 'offline'}"
