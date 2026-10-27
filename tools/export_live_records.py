"""READ-ONLY export of the live bot's evidence for the pre-registered forward test (owner 2026-10-26).
Run it ON THE VPS, inside the project folder, by the owner:

    venv\\Scripts\\python.exe -m tools.export_live_records [--since 2026-09-01]

It never places, modifies or closes orders, never changes settings, and never exports secrets:
  * state DB tables 'trades' and 'events' (opened read-only)                    -> trades.csv, events.csv
  * MT5 deal and order history of the logged-in account since --since          -> mt5_deals.csv, mt5_orders.csv
    (attaches to the already running terminal; no login / password is used or written)
  * account snapshot: balance, equity, margin, currency, server, account MODE (demo / real) -- NOT the login number
  * the bot's NON-SECRET runtime settings: environment / .env keys starting with MULTI_, SWING_, PROP_, LIVE_ACCOUNT_MODE,
    ACCOUNT_RISK_BASE, with any key containing PASS, SECRET, TOKEN, KEY, LOGIN, PW, USER, CHAT dropped
  * state/bot_settings.json, git commit, SHA-256 of strategy/, risk/, execution/live_multi.py, execution/swing_bot.py
  * manifest.json with the SHA-256 of every exported file
Output: exports/live_records_<UTC stamp>.zip -- copy that ONE file to the laptop (RDP drive / clipboard).
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import sqlite3
import subprocess
import zipfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ALLOW_PREFIX = ("MULTI_", "SWING_", "PROP_", "LIVE_ACCOUNT_MODE", "ACCOUNT_RISK_BASE")
DENY_PART = ("PASS", "SECRET", "TOKEN", "KEY", "LOGIN", "PW", "USER", "CHAT")


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def safe_env() -> dict:
    vals = {}
    env_file = ROOT / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                vals[k.strip()] = v.strip()
    vals.update({k: v for k, v in os.environ.items()})
    return {k: v for k, v in sorted(vals.items())
            if k.startswith(ALLOW_PREFIX) and not any(d in k.upper() for d in DENY_PART)}


def dump_table(db: Path, table: str, out: Path) -> int:
    c = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        cur = c.execute(f"SELECT * FROM {table}")
        cols = [d[0] for d in cur.description]
        rows = cur.fetchall()
    finally:
        c.close()
    with out.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(cols)
        w.writerows(rows)
    return len(rows)


def mt5_history(since: datetime, outdir: Path) -> dict:
    import MetaTrader5 as mt5
    if not mt5.initialize():                     # attach to the running, already logged-in terminal
        return {"mt5": f"not available: {mt5.last_error()}"}
    try:
        now = datetime.now(timezone.utc)
        info = {}
        for name, fn in (("mt5_deals.csv", mt5.history_deals_get), ("mt5_orders.csv", mt5.history_orders_get)):
            rows = fn(since, now) or []
            with (outdir / name).open("w", newline="", encoding="utf-8") as f:
                w = None
                for r in rows:
                    d = r._asdict()
                    if w is None:
                        w = csv.DictWriter(f, fieldnames=list(d))
                        w.writeheader()
                    w.writerow(d)
            info[name] = len(rows)
        syms = sorted({r.symbol for r in (mt5.history_deals_get(since, now) or []) if r.symbol})
        for s in syms:                           # broker M15 bars for the baseline replays (read-only)
            rates = mt5.copy_rates_range(s, mt5.TIMEFRAME_M15, since, now)
            if rates is not None and len(rates):
                with (outdir / f"bars_M15_{s}.csv").open("w", newline="", encoding="utf-8") as f:
                    w = csv.writer(f)
                    w.writerow(rates.dtype.names)
                    w.writerows(rates.tolist())
        info["bars_symbols"] = syms
        a = mt5.account_info()
        info["account"] = dict(balance=a.balance, equity=a.equity, margin=a.margin, currency=a.currency, server=a.server,
                               leverage=a.leverage, mode={0: "demo", 1: "contest", 2: "real"}.get(a.trade_mode, a.trade_mode),
                               snapshot_utc=now.isoformat())
        return info
    finally:
        mt5.shutdown()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2026-09-01")
    ap.add_argument("--root", help="project folder (default: this file's parent's parent)")
    ap.add_argument("--out", help="where to write the export (default: <root>/exports)")
    args = ap.parse_args()
    global ROOT
    ROOT = Path(args.root).resolve() if args.root else ROOT
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    work = (Path(args.out) if args.out else ROOT / "exports") / f"live_records_{stamp}"
    work.mkdir(parents=True, exist_ok=True)
    meta = {"exported_utc": stamp, "since": args.since}
    for db in sorted([*(ROOT / "state").glob("*.db"), *(ROOT / "state").glob("*.sqlite")]):
        for table in ("trades", "events"):
            try:
                meta[f"{db.stem}.{table}"] = dump_table(db, table, work / f"{db.stem}_{table}.csv")
            except sqlite3.Error as e:
                meta[f"{db.stem}.{table}"] = f"skipped: {e}"
    meta.update(mt5_history(datetime.fromisoformat(args.since).replace(tzinfo=timezone.utc), work))
    (work / "runtime_settings.json").write_text(json.dumps(safe_env(), indent=1))
    bs = ROOT / "state" / "bot_settings.json"
    if bs.exists():
        (work / "bot_settings.json").write_bytes(bs.read_bytes())
    try:
        meta["git_commit"] = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
        meta["git_dirty_files"] = subprocess.run(["git", "status", "--short"], cwd=ROOT, capture_output=True, text=True).stdout.splitlines()
    except OSError:
        meta["git_commit"] = "git not available"
    files = [*sorted((ROOT / "strategy").glob("*.py")), *sorted((ROOT / "risk").glob("*.py")),
             ROOT / "execution" / "live_multi.py", ROOT / "execution" / "swing_bot.py"]
    meta["code_sha256"] = {str(p.relative_to(ROOT)): sha(p) for p in files if p.exists()}
    meta["file_sha256"] = {p.name: sha(p) for p in sorted(work.iterdir())}
    (work / "manifest.json").write_text(json.dumps(meta, indent=1, default=str))
    z = work.with_suffix(".zip")
    with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in sorted(work.iterdir()):
            zf.write(p, p.name)
    print(f"wrote {z}  ({z.stat().st_size // 1024} KB) -- copy this one file to the laptop")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
