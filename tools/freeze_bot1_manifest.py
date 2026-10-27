"""Freeze Bot 1 for the forward test (Phase 6, 2026-10-27): an immutable manifest of the exact code, rules, settings
and evaluation thresholds.  Does not touch the live bot.
    python -m tools.freeze_bot1_manifest [--vps research/forward/vps_inspection_<date>.json]
-> research/preregistration/2026-10-27_bot1_forward/manifest.json (+ manifest.sha256).  Refuses to overwrite.
"""
import argparse
import glob
import hashlib
import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "research" / "preregistration" / "2026-10-27_bot1_forward"
PREV = ROOT / "research" / "preregistration" / "2026-10-26_swing_forward"
CODE = ["execution/live_multi.py", "strategy/fvg_filter.py", "strategy/btc_h1_signal.py", *sorted(
    str(Path(p).relative_to(ROOT)).replace("\\", "/") for p in glob.glob(str(ROOT / "risk" / "*.py")))]


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--vps", help="vps_inspection json (live settings + VPS code hashes)")
    a = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    if (OUT / "manifest.json").exists():
        raise SystemExit("manifest already frozen -- a change needs a new dated folder")
    git = lambda *x: subprocess.run(["git", *x], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    prev_rules = json.loads((PREV / "frozen_rules.json").read_text())
    m = {
        "experiment": "Bot 1 forward validation (shadow of the live H1 momentum bot), Phase 6",
        "frozen_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "registered_start_utc": "first H1 bar opening after frozen_utc; trades opened earlier are NOT forward evidence",
        "laptop_commit": git("rev-parse", "HEAD"),
        "laptop_uncommitted_files": git("status", "--short", "--", *CODE).splitlines(),
        "code_sha256": {c: sha(ROOT / c) for c in CODE if (ROOT / c).exists()},
        "rules": {**prev_rules["signal"],
                  "fvg_filter": "entry allowed only if a 3-bar FVG in the trade direction is in the last 5 completed H1 "
                                "bars; on MULTI_FVG_SYMBOLS (BTCUSD, ETHUSD, XAUUSD, USDJPY); NDX100 excluded",
                  "instruments": ["BTCUSD", "ETHUSD", "XAUUSD", "USDJPY", "NDX100"], "timeframe": "H1",
                  "sessions": "all hours; crypto Mon-Fri, closed Fri 20:00 UTC (weekend-flat)",
                  "long_only": ["NDX100", "USDJPY"], "regime_filter": ["XAUUSD", "NDX100", "USDJPY"],
                  "strong_signal_rsi": {"XAUUSD": [65, 35], "NDX100": [65, 35]}},
        "risk": {"per_trade": "0.30 % BTC / ETH, 0.35 % others (live .env at freeze; see vps settings)",
                 "account_open_risk_cap": "2.5 % of $15,000 shared with Bot 2 + hand trades", "position_sizing": "risk_usd / (stop distance x value per unit)"},
        "costs_expected": prev_rules.get("cost_model_historical"),
        "evaluation": json.loads((PREV / "validation_option_b.json").read_text())["design"],
        "addendum": "PROTOCOL_ADDENDUM.md (baselines, power at small effects, verdict classes)",
        "bot2": "evaluated separately, never pooled with Bot 1",
    }
    if a.vps:
        v = json.loads(Path(a.vps).read_text())
        m["vps"] = {"inspected_utc": v.get("inspected_utc"), "git_commit": v.get("git_commit"), "git_dirty": v.get("git_dirty"),
                    "settings": v.get("env"), "code_sha256": v.get("sha"),
                    "code_matches_laptop": {k: x for k, x in v.get("sha_vs_laptop", {}).items() if x != "same"} or "all same"}
    else:
        m["vps"] = "PENDING: run tools.vps_inspect_readonly, then re-freeze in a new folder with --vps"
    txt = json.dumps(m, indent=1, default=str)
    (OUT / "manifest.json").write_text(txt)
    (OUT / "manifest.sha256").write_text(hashlib.sha256(txt.encode()).hexdigest() + "  manifest.json\n")
    print("frozen", OUT / "manifest.json", hashlib.sha256(txt.encode()).hexdigest())


if __name__ == "__main__":
    main()
