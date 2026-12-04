"""
Upload the trading journal (trades + charts) from this PC to the cloud journal page (/journal).

Reads data/dashboard/journal_src/ (git-ignored): final.json, charts/*.png, about.json and payouts.json (optional).
Account ids are left out.  Notes live on the server and an upload never changes them.  Does not touch MT5.

Same settings as dashboard/publisher.py: DASHBOARD_URL and DASHBOARD_PUSH_TOKEN in .env or .env.dashboard.

    venv\\Scripts\\python tools\\push_journal.py --dry-run     # counts and size only, nothing is sent
    venv\\Scripts\\python tools\\push_journal.py
"""
from __future__ import annotations

import argparse
import base64
import gzip
import io
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

from dotenv import load_dotenv
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "data" / "dashboard" / "journal_src"
MAX_BODY, MAX_UNPACKED = 8 * 1024 * 1024, 16 * 1024 * 1024      # the server's limits (dashboard/cloud_app.py)


def jpeg_uri(path: Path) -> str:
    buf = io.BytesIO()
    with Image.open(path) as im:
        im.convert("RGB").save(buf, "JPEG", quality=85)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def build(src: Path = SRC) -> dict:
    """Same mapping as the local version's page builder; only these fields leave the PC."""
    raw = json.loads((src / "final.json").read_text(encoding="utf-8"))
    trades = [{"id": t["ticket"], "n": t["n"], "a": t["acct"], "y": t["symbol"], "s": "Buy" if t["type"] == 0 else "Sell",
               "l": t["lot"], "o": t["o"], "c": t["c"], "e": t["open_price"], "x": t["close_price"], "sl": t.get("sl"),
               "tp": t.get("tp"), "g": t["profit"], "k": t["commission"], "w": t["swap"], "net": t["net"], "i": t["img"]}
              for t in raw]
    used = sorted({t["i"] for t in trades if t["i"]})
    images = {name: jpeg_uri(src / "charts" / Path(name).name) for name in used}
    about_p = src / "about.json"
    about = json.loads(about_p.read_text(encoding="utf-8")) if about_p.exists() else {}
    money_p = src / "payouts.json"
    money = json.loads(money_p.read_text(encoding="utf-8")) if money_p.exists() else {}
    return {"trades": trades, "images": images, "about": about, "money": money}


def pack(journal: dict) -> tuple[bytes, int]:
    plain = json.dumps(journal).encode()
    return gzip.compress(plain), len(plain)


def upload(body: bytes, *, url: str, token: str, timeout: float = 60.0) -> dict:
    req = urllib.request.Request(url.rstrip("/") + "/api/journal", data=body, method="POST", headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json", "Content-Encoding": "gzip"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="show counts and size, send nothing")
    ap.add_argument("--src", type=Path, default=SRC)
    a = ap.parse_args(argv)
    journal = build(a.src)
    body, plain = pack(journal)
    with_chart = sum(1 for t in journal["trades"] if t["i"])
    print(f"trades: {len(journal['trades'])}   charts: {len(journal['images'])} images covering {with_chart} trades")
    print(f"size: {plain / 1e6:.2f} MB, {len(body) / 1e6:.2f} MB gzipped (limits {MAX_UNPACKED / 2**20:.0f} / {MAX_BODY / 2**20:.0f} MiB)")
    if len(body) > MAX_BODY or plain > MAX_UNPACKED:
        print("too large for the server")
        return 1
    if a.dry_run:
        print("dry run: nothing sent")
        return 0
    load_dotenv(ROOT / ".env")
    load_dotenv(ROOT / ".env.dashboard")
    url, token = os.getenv("DASHBOARD_URL", "").strip(), os.getenv("DASHBOARD_PUSH_TOKEN", "").strip()
    if not (url and token):
        print("set DASHBOARD_URL and DASHBOARD_PUSH_TOKEN in .env or .env.dashboard")
        return 1
    try:
        reply = upload(body, url=url, token=token)
    except urllib.error.HTTPError as e:
        print(f"upload failed: HTTP {e.code} {e.read()[:200].decode(errors='replace')}")
        return 1
    except Exception as e:
        print(f"upload failed: {e}")
        return 1
    print(f"uploaded: {reply.get('trades')} trades, {reply.get('images')} charts")
    return 0


if __name__ == "__main__":
    sys.exit(main())
