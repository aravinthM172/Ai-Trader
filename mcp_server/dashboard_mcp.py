"""
READ-ONLY MCP server for the manual-trading dashboard.  No VPS, no bots, no MT5, no network.

It reads files on this PC: state/live/*.json (written by the desktop widgets) and
data/dashboard/journal_src/ (trades and payouts).  It never writes anything.

    venv/Scripts/python -m mcp_server.dashboard_mcp       # stdio, registered in .mcp.json
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mcp.server.mcpserver import MCPServer

LIVE_DIR = ROOT / "state" / "live"
SRC = ROOT / "data" / "dashboard" / "journal_src"

server = MCPServer(
    name="trading-dashboard",
    instructions="""Read-only view of the owner's MANUAL trading. Nothing here can trade.
- "What is open / my live P/L?"   -> live_accounts (check age_s: over 20 s means the widget is not running)
- "What did I close?"             -> live_closed_trades (from MT5 via the widgets)
- "How have I done?"              -> journal_summary, journal_trades (snapshot uploaded to the journal)
- "What would I get / lot size?"    -> payout_estimate, trade_plan (computed from the live files)
- "Payouts?"                      -> payouts (snapshot with its "checked" date; use the FundedNext tools for live)""",
)


def _read(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def _live() -> list[dict]:
    out = []
    for p in sorted(LIVE_DIR.glob("*.json")):
        d = _read(p)
        if isinstance(d, dict):
            out.append({"widget": p.stem, "age_s": round(time.time() - d.get("time", 0)), **d})
    return out


@server.tool()
def live_accounts() -> dict:
    """Each MT5 account the desktop widgets see: equity, balance, open trades, rule meters and alerts."""
    acc = [{k: v for k, v in a.items() if k not in ("history", "specs")} for a in _live()]
    return {"accounts": acc} if acc else {"error": "no live data -- run start_mt5_widgets_two.bat"}


@server.tool()
def live_closed_trades(n: int = 20) -> dict:
    """Last n closed trades per live account, newest first (max 200)."""
    n = max(1, min(int(n), 200))
    return {"accounts": [{"login": a.get("login"), "firm": a.get("firm"), "age_s": a["age_s"],
                          "trades": (a.get("history") or [])[:n]} for a in _live()]}


def _journal(account: str) -> list[dict]:
    t = _read(SRC / "final.json") or []
    return [x for x in t if not account or x.get("acct", "").lower() == account.lower()]


@server.tool()
def journal_summary(account: str = "") -> dict:
    """Trades, net P/L, win rate and profit factor per journal account (or one account)."""
    trades = _journal(account)
    if not trades:
        return {"error": "no journal trades for that account"}

    def stats(q):
        win = sum(x["net"] for x in q if x["net"] > 0)
        loss = -sum(x["net"] for x in q if x["net"] < 0)
        return {"trades": len(q), "net_usd": round(win - loss, 2),
                "win_rate_pct": round(100 * sum(x["net"] > 0 for x in q) / len(q), 1),
                "profit_factor": round(win / loss, 2) if loss else None}
    return {"all": stats(trades),
            "accounts": {a: stats([x for x in trades if x["acct"] == a]) for a in dict.fromkeys(x["acct"] for x in trades)}}


@server.tool()
def journal_trades(account: str = "", n: int = 20) -> dict:
    """Last n journal trades (max 200), newest first.  Account ids are left out."""
    keep = ("ticket", "acct", "symbol", "type", "lot", "o", "c", "open_price", "close_price", "net", "sl", "tp")
    rows = sorted(_journal(account), key=lambda x: x["c"], reverse=True)[:max(1, min(int(n), 200))]
    return {"trades": [{k: x.get(k) for k in keep} for x in rows]}


# ---- computed from the live files (the widgets rewrite them every 3 s) ------------------------------------
def _account(login: str) -> dict | None:
    accounts = _live()
    return next((a for a in accounts if str(a.get("login")) == str(login)), None) if login else (accounts[0] if len(accounts) == 1 else None)


def _need_login() -> dict:
    return {"error": "give the login of a live account", "live_logins": [str(a.get("login")) for a in _live()]}


def _is_ftmo(a: dict) -> bool:
    return "ftmo" in f"{a.get('firm', '')} {a.get('server', '')}".lower()


@server.tool()
def payout_estimate(login: str = "", profit: float = -1.0, share_pct: float = 80.0, fee_pct: float = -1.0,
                    withdrawal_fee: float = -1.0, news_profit: float = 0.0) -> dict:
    """What would arrive from a withdrawal, and what still blocks it. Without profit, uses the live closed balance
    minus the starting balance. Fees default to 3.5 % + $10 (FundedNext, owner's figures) and 0 (FTMO)."""
    a = _account(login)
    if a is None and (login or profit < 0):
        return _need_login()
    ftmo = bool(a) and _is_ftmo(a)
    if profit < 0:
        if not a.get("initial"):
            return {"error": "starting balance unknown; give profit"}
        profit = max(0.0, a["balance"] - a["initial"])
    fee_pct = (0.0 if ftmo else 3.5) if fee_pct < 0 else fee_pct
    withdrawal_fee = (0.0 if ftmo else 10.0) if withdrawal_fee < 0 else withdrawal_fee
    counted = max(0.0, profit - (0.0 if ftmo else 0.6 * min(max(news_profit, 0.0), profit)))
    mine = counted * share_pct / 100
    fee, flat = mine * fee_pct / 100, withdrawal_fee if mine > 0 else 0.0
    blockers = []
    if a:
        if ftmo and any(w in str(a.get("firm", "")).lower() for w in ("challenge", "verification")):
            blockers.append("evaluation account: FTMO pays only on the funded FTMO Account")
        if ftmo and (a.get("positions") or a.get("orders")):
            blockers.append("FTMO needs all positions and pending orders closed before a request")
    terms = (_read(SRC / "payouts.json") or {}).get("accounts", [])
    due = next((t.get("eligible_date") for t in terms if a and str(t.get("login")) == str(a.get("login"))), None)
    if due and due > time.strftime("%Y-%m-%d"):
        blockers.append(f"payout date is {due}")
    if mine <= 0:
        blockers.append("no profit to withdraw")
    return {"login": str(a.get("login")) if a else None, "data_age_s": a["age_s"] if a else None,
            "profit": round(profit, 2), "profit_counted": round(counted, 2), "your_share": round(mine, 2),
            "processing_fee": round(fee, 2), "withdrawal_fee": round(flat, 2), "you_receive": round(max(0.0, mine - fee - flat), 2),
            "payout_date": due, "blockers": blockers, "note": "estimate; method limits and the firm's dashboard decide"}


@server.tool()
def trade_plan(symbol: str, side: str, entry: float, stop: float, target: float = 0.0, risk_pct: float = 0.5,
               login: str = "") -> dict:
    """Lot size for a chosen risk, plus profit at the target, using the broker's contract values from a live account
    and today's remaining daily-loss room. Calculation only: nothing is sent to MT5."""
    a = _account(login)
    if a is None:
        return _need_login()
    spec = (a.get("specs") or {}).get(symbol)
    if not spec or not spec.get("tick_size"):
        return {"error": f"no contract values for {symbol}", "available": sorted(a.get("specs") or {})}
    d = {"buy": 1, "sell": -1}.get(side.strip().lower())
    if d is None or entry <= 0 or risk_pct <= 0:
        return {"error": "side must be buy or sell; entry and risk_pct must be positive"}
    move = lambda p: d * (p - entry) / spec["tick_size"] * spec["tick_value"]
    if move(stop) >= 0:
        return {"error": "the stop is on the winning side of the entry"}
    base = a.get("initial") or a["balance"]
    per_lot, step = -move(stop), spec.get("vol_step") or 0.01
    lots = round(int(base * risk_pct / 100 / per_lot / step + 1e-9) * step, 3)
    if lots < (spec.get("vol_min") or step):
        return {"lots": 0, "error": "even the minimum lot risks more than that"}
    loss = per_lot * lots
    out = {"login": str(a.get("login")), "data_age_s": a["age_s"], "lots": lots, "loss_at_stop": round(loss, 2),
           "risk_pct_of_start": round(100 * loss / base, 2), "commission_and_swap": "not included"}
    if target:
        gain = move(target) * lots
        out.update(profit_at_target=round(gain, 2), reward_to_risk=round(gain / loss, 2))
    meters = a.get("meters") or []
    if meters:
        limit = float("".join(c for c in str(meters[0].get("text", "")).split("/")[-1] if c.isdigit() or c == ".") or 0)
        if limit:
            room = limit * max(0.0, 1 - meters[0]["fraction"])
            out.update(daily_room_left=round(room, 2), fits_daily_room=loss < room)
    return out


@server.tool()
def payouts() -> dict:
    """Payout terms and history saved with the journal (see its "checked" date)."""
    return _read(SRC / "payouts.json") or {"error": "no payouts.json in journal_src"}


if __name__ == "__main__":
    server.run("stdio")
