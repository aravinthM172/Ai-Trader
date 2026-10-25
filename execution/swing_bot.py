"""
BOT 2 -- the swing book (strategy/swing_book.py) on the same FundedNext account as the live H1 bot (execution/live_multi.py).
Separate process, separate magic numbers (27_100_001..6), trade DB, state and log; the H1 bot only manages positions with
its own magics, so the two never touch each other's trades.

    python -m execution.swing_bot              # one pass
    python -m execution.swing_bot --loop 60    # production loop (start_swing_bot.bat)

Entries: when an H4 / D1 bar (UTC) has closed and the next bar has started, inside the entry window (H4 60 min, D1 120 min
after the first H1 bar of the new bar -- so a Friday signal waits for the Sunday open), the component's rule is evaluated on
the completed bars.  Per entry, in order (any failure = no order):
  kill switch (state/KILL_SWITCH, shared) / BOT2_KILL_SWITCH, prop controls (risk/prop_controls on the shared challenge
  state; the H1 bot's daily halt also stops Bot 2), slot free (NDX + SPX share one), no open position on the symbol in the
  OPPOSITE direction (either bot -- no hedging), news filter (news/filter.py, same as the H1 bot: no entry from 15 min
  before to 30 min after a high-impact event in the symbol's currencies; retried inside the entry window), fresh tick, spread <= BOT2_MAX_SPREAD_ATR x ATR, the backtest's entry filter
  at the real price, size = BOT2_RISK_PER_TRADE of equity (min lot allowed up to BOT2_MAX_RISK_PER_TRADE), Bot 2 open risk
  <= BOT2_MAX_TOTAL_OPEN_RISK, account open risk of ALL positions (both bots + hand trades) <= ACCOUNT_MAX_OPEN_RISK
  (risk/account_risk.py), broker order_check.
Stop / target are the signal bar's price levels (as in the backtest), set on the broker order; time exit after 96 H1 /
48 H4 / 20 D1 bars (Wyckoff: 90 weekday D1 bars).  Emergency stop (state/EMERGENCY_FLATTEN, or the H1 bot closing for "emergency" in the last 15 min, or
state/BOT2_FLATTEN) and a prop-control flatten close Bot 2's positions too.
Sends ONLY if BOT2_LIVE_TRADING=true AND LIVE_TRADING=true AND the account type matches LIVE_ACCOUNT_MODE; otherwise dry run
(logged as WOULD SEND).

State: state/swing_bot.sqlite, state/swing_bot_state.json   Status: reports/swing_bot_status.json   Log: logs/swing_bot.log
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
from dotenv import load_dotenv

from common.logging_setup import get_logger
from execution import safety
from execution.live_multi import loss_value_per_unit, size_volume
from risk import account_risk
from execution.order_validator import build_request
from news.filter import NewsFilter
from risk import prop_controls
from strategy import swing_book as sb

load_dotenv()
log = get_logger("swing.bot", filename="swing_bot.log")

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / "state"
REPORTS = ROOT / "reports"
DB = STATE / "swing_bot.sqlite"
LS = STATE / "swing_bot_state.json"
BOT1_LS = STATE / "multi_live_state.json"
BOT1_DB = STATE / "multi_live.sqlite"
FLATTEN = STATE / "EMERGENCY_FLATTEN"
OWN_FLATTEN = STATE / "BOT2_FLATTEN"
OWN_KILL = STATE / "BOT2_KILL_SWITCH"
COMMENT = "swing-book"
DEVIATION = 50
_DONE = {10008, 10009, 10010}
_RETRY = {10004, 10020, 10021}
_ACCOUNT_MODES = {0: "demo", 1: "contest", 2: "real"}


def _env_f(name, default):
    try:
        return float(os.getenv(name, default))
    except ValueError:
        return default


def _env_b(name, default="false"):
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes", "on")


RISK = _env_f("BOT2_RISK_PER_TRADE", 0.0025)
MAX_RISK = _env_f("BOT2_MAX_RISK_PER_TRADE", 0.005)
MAX_OPEN_RISK = _env_f("BOT2_MAX_TOTAL_OPEN_RISK", 0.015)
MAX_SPREAD_ATR = _env_f("BOT2_MAX_SPREAD_ATR", 0.25)
MAX_TICK_AGE_S = _env_f("BOT2_MAX_TICK_AGE_S", 120)
H1_BARS = int(_env_f("BOT2_H1_BARS", 20000))
WINDOW_MIN = {"H1": _env_f("BOT2_ENTRY_WINDOW_H1_MIN", 20), "H4": _env_f("BOT2_ENTRY_WINDOW_H4_MIN", 60),
              "D1": _env_f("BOT2_ENTRY_WINDOW_D1_MIN", 120)}
KEY_BARS = 1200                         # H1 bars fetched every pass to see whether a new bar closed (the full history only then)
EMERGENCY_LOOKBACK = timedelta(minutes=15)


def components() -> list[sb.Component]:
    """All, or BOT2_COMPONENTS=G_pb,E_rr (names) to run a subset."""
    want = [x.strip() for x in os.getenv("BOT2_COMPONENTS", "").split(",") if x.strip()]
    return [c for c in sb.COMPONENTS if not want or c.name in want]


def live_send_allowed(account: dict) -> tuple[bool, str]:
    if not _env_b("BOT2_LIVE_TRADING"):
        return False, "BOT2_LIVE_TRADING is off"
    if not safety.live_trading_enabled():
        return False, "LIVE_TRADING is off"
    mode = _ACCOUNT_MODES.get(int(account.get("trade_mode", -1)), "unknown")
    allowed = os.getenv("LIVE_ACCOUNT_MODE", "demo").strip().lower()
    if mode != allowed:
        return False, f"account is {mode}, LIVE_ACCOUNT_MODE={allowed}"
    return True, "ok"


def kill_active() -> bool:
    return safety.kill_switch_active() or OWN_KILL.exists()


# -- persistence ---------------------------------------------------------------------------------
def _conn(path: Path = DB) -> sqlite3.Connection:
    STATE.mkdir(exist_ok=True)
    c = sqlite3.connect(path)
    c.execute("""CREATE TABLE IF NOT EXISTS trades(
        ticket INTEGER PRIMARY KEY, component TEXT, symbol TEXT, tf TEXT, opened_utc TEXT, signal_bar_utc TEXT,
        direction TEXT, volume REAL, entry REAL, sl REAL, tp REAL, atr REAL, risk_usd REAL,
        status TEXT DEFAULT 'OPEN', closed_utc TEXT, exit REAL, exit_reason TEXT, pnl_usd REAL, r_multiple REAL)""")
    c.execute("""CREATE TABLE IF NOT EXISTS events(
        id INTEGER PRIMARY KEY AUTOINCREMENT, ts_utc TEXT, kind TEXT, payload TEXT)""")
    return c


def _event(c, kind: str, payload: dict) -> None:
    c.execute("INSERT INTO events(ts_utc,kind,payload) VALUES(?,?,?)",
              (datetime.now(timezone.utc).isoformat(), kind, json.dumps(payload, default=str)))
    c.commit()


def _load(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_ls(s: dict) -> None:
    LS.write_text(json.dumps(s, indent=2, default=str), encoding="utf-8")


# -- pure helpers (unit-tested) ------------------------------------------------------------------------
def entry_window_open(h1: pd.DataFrame, forming_start: pd.Timestamp, now: datetime, tf: str) -> tuple[bool, str]:
    """True while `now` is within the window after the FIRST H1 bar of the forming H4 / D1 bar (a bar can start late:
    a Sunday-evening open, or after a market break)."""
    t = pd.to_datetime(h1["time"], utc=True)
    inside = t[t.dt.floor(sb.FREQ[tf]) == forming_start]
    if inside.empty:
        return False, "no H1 bar in the new bar yet"
    mins = (pd.Timestamp(now) - inside.min()).total_seconds() / 60
    return (mins <= WINDOW_MIN[tf]), f"{mins:.0f} min after the bar opened (window {WINDOW_MIN[tf]:.0f})"


def slot_busy(comp: sb.Component, mine: list[dict]) -> bool:
    slot_magics = {c.magic for c in sb.COMPONENTS if c.slot == comp.slot}
    return any(p["magic"] in slot_magics for p in mine)


def opposite_open(symbol: str, direction: int, all_positions: list[dict]) -> bool:
    side = "SELL" if direction > 0 else "BUY"
    return any(p["symbol"] == symbol and p["type"] == side for p in all_positions)


def emergency_recent(now: datetime, db: Path = BOT1_DB) -> bool:
    """The H1 bot closed something for 'emergency' in the last 15 minutes (it deletes EMERGENCY_FLATTEN as soon as ITS
    positions are gone, which can be before this bot sees the file)."""
    if not db.exists():
        return False
    try:
        c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        rows = c.execute("SELECT ts_utc, payload FROM events WHERE kind='close_send' ORDER BY id DESC LIMIT 50").fetchall()
        c.close()
    except Exception:                                                                    # noqa: BLE001
        return False
    since = now - EMERGENCY_LOOKBACK
    for ts, payload in rows:
        try:
            if datetime.fromisoformat(ts) >= since and json.loads(payload).get("reason") == "emergency":
                return True
        except Exception:                                                                # noqa: BLE001
            continue
    return False


# -- broker actions ------------------------------------------------------------------------------------------
def _close(gw, spec, p, reason, c) -> bool:
    mt5 = gw.raw()
    rc = -1
    for _ in range(3):
        tick = gw.get_tick(spec.symbol)
        r = mt5.order_send({
            "action": mt5.TRADE_ACTION_DEAL, "symbol": spec.symbol, "volume": p["volume"],
            "type": mt5.ORDER_TYPE_SELL if p["type"] == "BUY" else mt5.ORDER_TYPE_BUY,
            "position": p["ticket"], "price": tick["bid"] if p["type"] == "BUY" else tick["ask"],
            "deviation": DEVIATION, "magic": p["magic"], "comment": f"close:{reason}"[:31],
            "type_time": mt5.ORDER_TIME_GTC, "type_filling": gw.preferred_filling(spec)})
        rc = int(getattr(r, "retcode", -1)) if r is not None else -1
        _event(c, "close_send", {"ticket": p["ticket"], "symbol": spec.symbol, "reason": reason, "retcode": rc})
        if rc in _DONE:
            log.warning("CLOSED #%s %s (%s)", p["ticket"], spec.symbol, reason)
            return True
        if rc not in _RETRY:
            break
    log.error("FAILED to close #%s %s (%s) retcode %s", p["ticket"], spec.symbol, reason, rc)
    return False


def _ensure_sl(gw, spec, p, sl, tp, c) -> bool:
    if p["sl"] > 0 and p["tp"] > 0:
        return True
    mt5 = gw.raw()
    r = mt5.order_send({"action": mt5.TRADE_ACTION_SLTP, "symbol": spec.symbol, "position": p["ticket"],
                        "sl": round(sl, spec.digits), "tp": round(tp, spec.digits), "magic": p["magic"]})
    ok = (int(getattr(r, "retcode", -1)) if r is not None else -1) in _DONE
    _event(c, "sltp_repair", {"ticket": p["ticket"], "symbol": spec.symbol, "ok": ok})
    return ok


def _find_position(gw, symbol, magic, order=0, wait_s=10.0, step_s=0.5):
    deadline = time.monotonic() + wait_s
    while True:
        mine = [p for p in gw.positions(symbol) if p["magic"] == magic]
        if mine:
            return next((p for p in mine if order and p["ticket"] == order), max(mine, key=lambda p: p["time"]))
        if time.monotonic() >= deadline:
            return None
        time.sleep(step_s)


def _send(gw, spec, direction: str, volume: float, sl: float, tp: float, magic: int, c) -> dict:
    """Market order with the signal's stop / target LEVELS (not re-anchored at the fill)."""
    mt5 = gw.raw()
    rc, r = -1, None
    for attempt in range(3):
        tick = gw.get_tick(spec.symbol)
        px = tick["ask"] if direction == "BUY" else tick["bid"]
        req = build_request(gateway=gw, spec=spec, direction=direction, entry=px, volume=volume, sl=sl, tp=tp, magic=magic,
                            comment=COMMENT, deviation=DEVIATION)
        chk = gw.order_check(req)
        if not chk or chk.get("retcode") != 0:
            return {"ok": False, "retcode": (chk or {}).get("retcode"), "error": f"order_check failed: {chk}"}
        r = mt5.order_send(req)
        rc = int(getattr(r, "retcode", -1)) if r is not None else -1
        _event(c, "order_send", {"symbol": spec.symbol, "attempt": attempt, "retcode": rc, "request": req})
        if rc in _DONE or rc not in _RETRY:
            break
    if rc not in _DONE:
        return {"ok": False, "retcode": rc}
    pos = _find_position(gw, spec.symbol, magic, int(getattr(r, "order", 0) or 0))
    if pos is None:
        return {"ok": True, "warning": "filled but position not found"}
    if not _ensure_sl(gw, spec, pos, sl, tp, c):
        _close(gw, spec, pos, "no_sl", c)
        return {"ok": False, "error": "SL could not be set -- closed"}
    return {"ok": True, "ticket": pos["ticket"], "fill": pos["price_open"], "sl": pos["sl"], "tp": pos["tp"]}


def _sync_closed(gw, c) -> None:
    """Mark OPEN trades whose position is gone as CLOSED, from the position's closing deal."""
    mt5 = gw.raw()
    open_now = {p["ticket"] for p in gw.positions()}
    for ticket, risk_usd in c.execute("SELECT ticket, risk_usd FROM trades WHERE status='OPEN'").fetchall():
        if ticket in open_now:
            continue
        deals = [d for d in (mt5.history_deals_get(position=int(ticket)) or []) if int(d.entry) in (1, 3)]
        if not deals:
            continue
        pnl = sum(float(d.profit) + float(d.commission) + float(d.swap) + float(getattr(d, "fee", 0.0)) for d in deals)
        last = max(deals, key=lambda d: d.time)
        reason = {4: "stop", 5: "target"}.get(int(getattr(last, "reason", -1)),
                                              "bot" if int(last.magic) in sb.BY_MAGIC else "manual")
        c.execute("""UPDATE trades SET status='CLOSED', closed_utc=?, exit=?, exit_reason=?, pnl_usd=?, r_multiple=?
                     WHERE ticket=?""", (gw.to_utc(int(last.time)).isoformat(), float(last.price), reason, round(pnl, 2),
                                         round(pnl / risk_usd, 3) if risk_usd else None, int(ticket)))
        _event(c, "closed", {"ticket": int(ticket), "reason": reason, "pnl": round(pnl, 2)})
        log.info("TRADE CLOSED #%d %s pnl $%.2f", ticket, reason, pnl)
    c.commit()


def _adopt_open(gw, c, mine) -> None:
    """Record Bot 2 positions missing from the trade DB (filled, but not found right after the send)."""
    known = {r[0] for r in c.execute("SELECT ticket FROM trades")}
    for p in mine:
        if p["ticket"] in known:
            continue
        comp = sb.BY_MAGIC[p["magic"]]
        risk = None
        if p["sl"] > 0:
            mt5 = gw.raw()
            kind = mt5.ORDER_TYPE_BUY if p["type"] == "BUY" else mt5.ORDER_TYPE_SELL
            v = mt5.order_calc_profit(kind, p["symbol"], p["volume"], p["price_open"], p["sl"])
            risk = abs(float(v)) if v is not None else None
        c.execute("""INSERT OR IGNORE INTO trades(ticket, component, symbol, tf, opened_utc, direction, volume, entry, sl, tp,
                     risk_usd) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                  (p["ticket"], comp.name, p["symbol"], comp.tf, gw.to_utc(p["time"]).isoformat(), p["type"], p["volume"],
                   p["price_open"], p["sl"], p["tp"], risk))
        c.commit()
        log.warning("ADOPTED #%s %s %s (was missing from the trade DB)", p["ticket"], comp.name, p["type"])


# -- one pass ----------------------------------------------------------------------------------------------------
def run_once(*, now: datetime | None = None) -> dict:
    from mt5.gateway import MT5Gateway
    now = now or datetime.now(timezone.utc)
    comps = components()
    ls = _load(LS)
    c = _conn()
    gw = MT5Gateway()
    status = {"generated_utc": now.isoformat(), "components": [x.name for x in comps], "risk_per_trade": RISK,
              "max_risk_per_trade": MAX_RISK, "kill_switch_active": kill_active(), "entries": {}, "exits": []}
    if not gw.connect():
        status["error"] = "MT5 connection failed"
        _write_status(status)
        return status
    try:
        mt5 = gw.raw()
        acct = gw.account_info()
        equity = float(acct.get("equity") or acct.get("balance") or 0.0)
        balance = float(acct.get("balance") or equity)
        send_ok, why = live_send_allowed(acct)
        close_ok = send_ok                       # the kill switch only stops entries; closing stays allowed
        status.update(mode="LIVE" if send_ok else "DRY_RUN", send_block_reason=None if send_ok else why, equity=equity,
                      login=acct.get("login"))
        specs = {s: gw.get_spec(s) for s in {x.symbol for x in comps}}
        _sync_closed(gw, c)
        mine = [p for p in gw.positions() if p["magic"] in sb.BY_MAGIC]
        _adopt_open(gw, c, mine)

        def flatten(reason: str) -> None:
            for p in mine:
                if close_ok:
                    _close(gw, specs.get(p["symbol"]) or gw.get_spec(p["symbol"]), p, reason, c)
                else:
                    _event(c, "would_close", {"ticket": p["ticket"], "reason": reason})
            status["exits"].append({"flatten": reason, "positions": len(mine), "closed": close_ok})

        # 1 emergency stop (website button / account switch / own flag)
        if mine and (FLATTEN.exists() or OWN_FLATTEN.exists() or emergency_recent(now)):
            log.critical("EMERGENCY FLATTEN of %d Bot 2 position(s)", len(mine))
            flatten("emergency")
            mine = [p for p in gw.positions() if p["magic"] in sb.BY_MAGIC]
        if not mine:
            OWN_FLATTEN.unlink(missing_ok=True)

        # 2 prop controls on the shared challenge state; the H1 bot's daily halt counts here too
        prop = _prop(c, ls, mine, equity, balance, now)
        if prop is not None:
            status["prop"] = prop.to_dict()
            if prop.flatten_all and mine:
                log.warning("PROP FLATTEN: %s", "; ".join(prop.reasons))
                flatten("prop_flatten")
            for p in [p for p in mine if p["ticket"] in prop.close_tickets]:
                if close_ok:
                    _close(gw, specs.get(p["symbol"]), p, "idea_loss", c)
            mine = [p for p in gw.positions() if p["magic"] in sb.BY_MAGIC]

        # 3 manage: time exit, missing stop
        h1_cache: dict = {}

        def h1(sym: str, n: int):
            if (sym, n) not in h1_cache:
                h1_cache[(sym, n)] = gw.get_rates(sym, "H1", n)
            return h1_cache[(sym, n)]

        for p in mine:
            comp, spec = sb.BY_MAGIC[p["magic"]], specs.get(p["symbol"]) or gw.get_spec(p["symbol"])
            if p["sl"] <= 0:
                row = c.execute("SELECT sl, tp FROM trades WHERE ticket=?", (p["ticket"],)).fetchone()
                if not (row and row[0] and _ensure_sl(gw, spec, p, row[0], row[1], c)) and close_ok:
                    _close(gw, spec, p, "no_sl", c)
                continue
            held_h = (now - gw.to_utc(p["time"])).total_seconds() / 3600
            d = h1(p["symbol"], max(1500, int(held_h) + 72))
            if d is None or d.empty:
                continue
            n = sb.bars_since(sb.bars_for(d, comp), gw.to_utc(p["time"]), comp.tf)
            if n >= sb.hold_of(comp):
                status["exits"].append({"ticket": p["ticket"], "component": comp.name, "reason": "time", "bars": n})
                if close_ok:
                    _close(gw, spec, p, "time", c)
                else:
                    _event(c, "would_close", {"ticket": p["ticket"], "reason": "time"})
        mine = [p for p in gw.positions() if p["magic"] in sb.BY_MAGIC]
        status["open_positions"] = mine

        # 4 entries
        news = NewsFilter(enabled=_env_b("BOT2_NEWS_FILTER", "true"), fail_closed=_env_b("BOT2_NEWS_FAIL_CLOSED"))
        evaluated = ls.setdefault("evaluated", {})
        everyone = gw.positions()
        open_risk = sum(r[0] or 0.0 for r in c.execute("SELECT risk_usd FROM trades WHERE status='OPEN'").fetchall())
        for comp in comps:
            d = h1(comp.symbol, KEY_BARS)                 # recent bars: has a new bar closed since the last decision?
            if d is None or d.empty:
                status["entries"][comp.name] = "no H1 data"
                continue
            done, forming = sb.split_forming(sb.bars_for(d, comp), pd.Timestamp(now), comp.tf)
            if forming is None or done.empty:
                status["entries"][comp.name] = "market closed (no new bar yet)"
                continue
            key = f"{comp.name}|{done.time.iloc[-1].isoformat()}"
            if key in evaluated:
                status["entries"][comp.name] = f"done: {evaluated[key]}"
                continue
            d = h1(comp.symbol, H1_BARS)                  # full history for the indicators
            done, forming = sb.split_forming(sb.bars_for(d, comp), pd.Timestamp(now), comp.tf)
            if forming is None or done.empty or f"{comp.name}|{done.time.iloc[-1].isoformat()}" != key:
                status["entries"][comp.name] = "bars changed between fetches -- next pass"
                continue
            res = _evaluate(gw, mt5, c, comp, d, done, forming, now, equity, everyone, mine, specs.get(comp.symbol),
                            send_ok, prop, open_risk, news)
            status["entries"][comp.name] = res
            if res.get("final"):
                evaluated[key] = (res.get("decision", "done") + (f": {res['reason']}" if res.get("reason") else ""))[:160]
                if res.get("decision") in ("sent", "dry_run"):
                    open_risk += float((res.get("plan") or {}).get("risk_usd") or 0.0)
                    mine = [p for p in gw.positions() if p["magic"] in sb.BY_MAGIC] if res["decision"] == "sent" else mine
                    if res["decision"] == "dry_run":                      # count a dry-run trade in its slot this pass
                        mine = mine + [{"magic": comp.magic, "symbol": comp.symbol, "type": res["side"]}]
                    everyone = everyone + [{"magic": comp.magic, "symbol": comp.symbol, "type": res["side"]}]
        ls["evaluated"] = dict(sorted(evaluated.items(), key=lambda kv: kv[0].split("|", 1)[-1])[-500:])
        _save_ls(ls)
        s = c.execute("SELECT COUNT(*), COALESCE(SUM(pnl_usd),0), AVG(r_multiple) FROM trades WHERE status='CLOSED'").fetchone()
        status.update(closed_trades=s[0], net_pl_usd=round(s[1], 2), expectancy_R=None if s[2] is None else round(s[2], 4))
        _write_status(status)
        return status
    finally:
        gw.shutdown()
        c.close()


def _prop(c, ls, mine, equity, balance, now):
    from tools import challenge_tracker as ct
    if not ct.enabled():
        return None
    ch = _load(ct.OUT) or None
    rules = ct.current_rules()
    day = ct.trading_day(now, rules.day_reset_utc_hour)
    b1 = _load(BOT1_LS)
    if b1.get("prop_day") == day and b1.get("prop_day_ref"):       # same day reference as the H1 bot
        ls["prop_day"], ls["prop_day_ref"] = day, float(b1["prop_day_ref"])
    elif ls.get("prop_day") != day:
        ls["prop_day"], ls["prop_day_ref"] = day, max(balance, equity)
    if ch is not None:
        ch = dict(ch, day_ref=ls["prop_day_ref"])
    row = c.execute("SELECT MAX(closed_utc) FROM trades WHERE status='CLOSED' AND pnl_usd < 0").fetchone()
    last_loss = datetime.fromisoformat(row[0]) if row and row[0] else None
    halted = day if day in (ls.get("prop_halt_day"), b1.get("prop_halt_day")) else None
    d = prop_controls.decide(challenge=ch, equity=equity, positions=mine, last_losing_close=last_loss, now=now,
                             trading_day=day, halted_day=halted, base_risk=MAX_RISK)
    if d.halt_today:
        ls["prop_halt_day"] = day
    return d


def _evaluate(gw, mt5, c, comp, h1, done, forming, now, equity, everyone, mine, spec, send_ok, prop, open_risk,
              news: NewsFilter | None = None) -> dict:
    if spec is None:
        return {"decision": "skip", "reason": "no symbol spec", "final": True}
    in_win, wtxt = entry_window_open(h1, forming.time, now, comp.tf)
    if not in_win:
        return {"decision": "skip", "reason": f"entry window missed: {wtxt}", "final": True}
    sig = sb.last_signal(done, comp)
    if sig is None:
        return {"decision": "hold", "final": True}
    side = "BUY" if sig["dir"] > 0 else "SELL"
    out = {"decision": side, "side": side, "signal_bar_utc": sig["bar"].isoformat(), "stop": sig["stop"],
           "target": sig["target"]}
    if kill_active():
        return {**out, "decision": "blocked", "reason": "kill switch active", "final": True}
    if prop is not None and not prop.allow_entries:
        return {**out, "decision": "blocked", "reason": "prop controls: " + "; ".join(prop.reasons), "final": True}
    if slot_busy(comp, mine):
        return {**out, "decision": "blocked", "reason": f"slot {comp.slot} already has a trade", "final": True}
    if opposite_open(comp.symbol, sig["dir"], everyone):
        return {**out, "decision": "blocked", "reason": "opposite position open on this symbol (no hedging)", "final": True}
    if news is not None and news.is_blocked(comp.symbol, now):
        ev = news.blocking_event(comp.symbol, now)
        return {**out, "decision": "retry", "reason": f"news: {ev['event'] if ev else 'calendar unavailable'}"}
    tick = gw.get_tick(comp.symbol)
    if not tick or (tick.get("age_seconds") or 1e9) > MAX_TICK_AGE_S:
        return {**out, "decision": "retry", "reason": "stale tick"}
    if tick["spread"] > MAX_SPREAD_ATR * sig["atr"]:
        return {**out, "decision": "retry", "reason": f"spread {tick['spread']:.5g} > {MAX_SPREAD_ATR} x ATR {sig['atr']:.5g}"}
    px = tick["ask"] if side == "BUY" else tick["bid"]
    ok, why = sb.entry_ok(sig["dir"], px, sig["stop"], sig["target"], sig["atr"], plain=comp.plain)
    if not ok:
        return {**out, "decision": "skip", "reason": why, "final": True}
    sl_d, tp_d = abs(px - sig["stop"]), abs(sig["target"] - px)
    if min(sl_d, tp_d) < spec.stops_level_price * 1.15:
        return {**out, "decision": "skip", "reason": "stop / target inside the broker's stop level", "final": True}
    vpu, vnote = loss_value_per_unit(spec, gw.calc_value_per_unit(comp.symbol, side, px),
                                     (gw.account_info() or {}).get("currency", "USD"))
    if vpu is None:
        return {**out, "decision": "skip", "reason": vnote, "final": True}
    cap = min(MAX_RISK, prop.risk_cap) if prop is not None else MAX_RISK
    vol, risk_usd, note = size_volume(equity=equity, risk_frac=min(RISK, cap), max_risk_frac=cap, sl_dist=sl_d,
                                      value_per_unit=vpu, vmin=spec.volume_min, vstep=spec.volume_step, vmax=spec.volume_max)
    if vol <= 0:
        return {**out, "decision": "skip", "reason": note, "final": True}
    if open_risk + risk_usd > MAX_OPEN_RISK * equity:
        return {**out, "decision": "blocked", "reason": f"Bot 2 open risk ${open_risk:.0f} + ${risk_usd:.0f} > "
                                                       f"{MAX_OPEN_RISK:.1%} of equity", "final": True}
    ok, why, retry = account_risk.check_gw(gw, new_risk=risk_usd, symbol=comp.symbol, side=side)
    if not ok:
        return {**out, "decision": "retry" if retry else "blocked", "reason": why, **({} if retry else {"final": True})}
    plan ={"entry": px, "sl": sig["stop"], "tp": sig["target"], "volume": vol, "risk_usd": round(risk_usd, 2),
            "atr": sig["atr"]}
    if not send_ok:
        _event(c, "would_send", {"component": comp.name, "symbol": comp.symbol, "direction": side, **plan})
        log.info("DRY RUN -- would %s %s %s %.2f @ ~%.5g SL %.5g TP %.5g risk $%.2f", side, comp.name, comp.symbol, vol, px,
                 sig["stop"], sig["target"], risk_usd)
        return {**out, "decision": "dry_run", "plan": plan, "final": True}
    res = _send(gw, spec, side, vol, sig["stop"], sig["target"], comp.magic, c)
    if res.get("ok") and res.get("ticket"):
        c.execute("""INSERT OR REPLACE INTO trades(ticket, component, symbol, tf, opened_utc, signal_bar_utc, direction, volume,
                     entry, sl, tp, atr, risk_usd) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                  (res["ticket"], comp.name, comp.symbol, comp.tf, now.isoformat(), sig["bar"].isoformat(), side, vol,
                   res["fill"], res["sl"], res["tp"], sig["atr"], round(risk_usd, 2)))
        c.commit()
        log.warning("LIVE OPEN #%s %s %s %s %.2f @ %.5g SL %.5g TP %.5g risk $%.2f", res["ticket"], comp.name, comp.symbol,
                    side, vol, res["fill"], res["sl"], res["tp"], risk_usd)
        return {**out, "decision": "sent", "plan": plan, "result": res, "final": True}
    if res.get("ok"):
        return {**out, "decision": "sent", "plan": plan, "result": res, "final": True}
    return {**out, "decision": "send_failed", "result": res, "final": True}


def _write_status(st: dict) -> None:
    REPORTS.mkdir(exist_ok=True)
    (REPORTS / "swing_bot_status.json").write_text(json.dumps(st, indent=2, default=str), encoding="utf-8")


def _short(v) -> str:
    if not isinstance(v, dict):
        return str(v)
    d = v.get("decision")
    return f"{d}: {v['reason']}" if v.get("reason") else str(d)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--loop", type=int, default=0)
    a = ap.parse_args()
    print(f"BOT 2 SWING BOOK  BOT2_LIVE_TRADING={_env_b('BOT2_LIVE_TRADING')}  LIVE_TRADING={safety.live_trading_enabled()}  "
          f"KILL={'ACTIVE' if kill_active() else 'clear'}  components={[x.name for x in components()]}  risk={RISK}")
    while True:
        try:
            st = run_once()
            print(f"[{st['generated_utc'][:19]}] {st.get('mode')} eq ${st.get('equity')} open "
                  f"{len(st.get('open_positions') or [])} closed {st.get('closed_trades')} net ${st.get('net_pl_usd')} | " +
                  json.dumps({k: _short(v) for k, v in st.get("entries", {}).items()})[:900], flush=True)
        except KeyboardInterrupt:
            return 0
        except Exception as e:                                                           # noqa: BLE001
            log.exception("swing pass failed: %s", e)
        if a.loop <= 0:
            return 0
        try:
            time.sleep(max(15, a.loop))
        except KeyboardInterrupt:
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
