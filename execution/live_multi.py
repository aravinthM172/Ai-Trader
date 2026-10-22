"""
MULTI-SYMBOL live execution of the frozen H1 momentum rule (momentum_rsi_mtf) on the
symbols that passed backtest/multi_symbol_scan.py.  Separate from execution/live.py
(which keeps trading BTCUSD.vx unchanged); BTCUSD.vx is excluded here by default.

Signal: strategy/btc_h1_signal.generate() -- the same validated builder, verbatim,
on the last COMPLETED H1 bar of each symbol; entry at the start of the next bar,
only inside the entry window (a late start skips the bar, never chases).

Per entry, in order (any failure = no order):
  1. kill switch (state/KILL_SWITCH, shared with live.py)
  2. news filter (high-impact event in the symbol's currencies)
  3. portfolio guard (risk/portfolio_guard.py): max positions, total open risk,
     per-group cap, daily loss limit, drawdown pause
  4. spread <= MAX_SPREAD_ATR x ATR, tick fresh
  5. size = risk % of equity / (2 ATR stop x $ per price unit per lot), broker steps;
     skipped if the minimum lot would risk more than MAX_RISK_PER_TRADE
  6. broker order_check
Then it SENDS only if ALL of:  MULTI_LIVE_TRADING=true, LIVE_TRADING=true, account
mode == LIVE_ACCOUNT_MODE (default demo).  Otherwise: dry run, logged as WOULD SEND.

After a fill: broker SL (2 ATR) / TP (6 ATR) re-anchored at the fill; SL verified,
else the position is closed.  Time exit after 96 bars.  One position per symbol.

    python -m execution.live_multi              # one pass
    python -m execution.live_multi --loop 30    # production loop

State: state/multi_live.sqlite, state/multi_live_state.json
Status: reports/multi_live_status.json        Log: logs/multi_live.log
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sqlite3
import time
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
from dotenv import load_dotenv

from backtest.btc_strategies import base_atr
from common.logging_setup import get_logger
from execution import safety
from execution.order_validator import build_request
from news.filter import NewsFilter
from risk import account_risk, margin_cap
from risk import portfolio_guard as pg
from risk import prop_controls
from strategy import bot_settings, btc_h1_signal, calm_filter, regime_filter, reversal_exit, weekend_flat

load_dotenv()
log = get_logger("multi.live", filename="multi_live.log")

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / "state"
REPORTS = ROOT / "reports"
DB = STATE / "multi_live.sqlite"
LS = STATE / "multi_live_state.json"
FLATTEN = STATE / "EMERGENCY_FLATTEN"             # set by the website Emergency stop (dashboard/publisher.py)
COMMENT = "mom-multi"
MAGIC_BASE = 26_100_000
SL_ATR, TP_ATR = 2.0, 6.0          # target 3 -> 6 ATR on 2026-10-08 (FP backtest 2021-26: +0.008R -> +0.056R/trade)
MAX_HOLD_H = 96
DEVIATION = 50
_DONE = {10008, 10009, 10010}
_RETRY = {10004, 10020, 10021}
_NO_CONNECTION = 10031          # terminal rejected the request locally (link to the trade server down); nothing reached the broker
_ACCOUNT_MODES = {0: "demo", 1: "contest", 2: "real"}


def _env_f(name, default):
    try:
        return float(os.getenv(name, default))
    except ValueError:
        return default


def _env_b(name, default="false"):
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes", "on")


RISK_PER_TRADE = _env_f("MULTI_RISK_PER_TRADE", 0.005)
MAX_RISK_PER_TRADE = _env_f("MULTI_MAX_RISK_PER_TRADE", 0.01)
MAX_SPREAD_ATR = _env_f("MULTI_MAX_SPREAD_ATR", 0.35)
MAX_TICK_AGE_S = _env_f("MULTI_MAX_TICK_AGE_S", 120)
ENTRY_WINDOW_S = _env_f("MULTI_ENTRY_WINDOW_SECONDS", 900)
GUARD = pg.GuardConfig(
    max_open_positions=int(_env_f("MULTI_MAX_OPEN_POSITIONS", 6)),
    max_total_open_risk=_env_f("MULTI_MAX_TOTAL_OPEN_RISK", 0.03),
    max_per_group=int(_env_f("MULTI_MAX_PER_GROUP", 2)),
    daily_loss_limit=_env_f("MULTI_DAILY_LOSS_LIMIT", 0.04),
    max_drawdown_pause=_env_f("MULTI_MAX_DRAWDOWN_PAUSE", 0.08),
    dd_pause_hours=_env_f("MULTI_DD_PAUSE_HOURS", 72),
)


# -- configuration -------------------------------------------------------------
def parse_symbol_risk(raw: str) -> dict[str, float]:
    """'XAUUSD=0.0025, GER40=0.0025' -> {'XAUUSD': 0.0025, 'GER40': 0.0025}; bad entries are ignored."""
    out = {}
    for part in raw.split(","):
        sym, _, val = part.partition("=")
        try:
            if sym.strip() and 0 < float(val) <= MAX_RISK_PER_TRADE:
                out[sym.strip()] = float(val)
        except ValueError:
            continue
    return out


# per-symbol risk by strength of evidence (MULTI_SYMBOL_RISK in .env); unlisted symbols use RISK_PER_TRADE
SYMBOL_RISK = parse_symbol_risk(os.getenv("MULTI_SYMBOL_RISK", ""))
# daily EMA200 trend filter (strategy/regime_filter.py) for these symbols, e.g. MULTI_REGIME_SYMBOLS=XAUUSD; empty = off
REGIME_SYMBOLS = regime_filter.parse_symbols(os.getenv("MULTI_REGIME_SYMBOLS", ""))
# buy-only symbols, e.g. MULTI_LONG_ONLY_SYMBOLS=NDX100,USDJPY: their SELL signals are skipped.  Backtest 2026-10-09
# (backtest/long_history_backtest.py, live setup): NDX100 sells -0.25R/trade over 13 yrs (also -0.32R on daily bars
# since 1986), USDJPY sells -0.07R vs buys +0.22R.
LONG_ONLY_SYMBOLS = regime_filter.parse_symbols(os.getenv("MULTI_LONG_ONLY_SYMBOLS", ""))
# strong-signal-only symbols, e.g. MULTI_STRONG_ONLY_SYMBOLS=XAUUSD,NDX100: a BUY needs RSI14 >= MULTI_STRONG_RSI (65), a
# SELL RSI14 <= 100 - MULTI_STRONG_RSI; weaker signals are skipped.  For markets whose smallest lot is above the
# planned risk: backtest 2026-10-10 at the lot sizes really traded -- gold + NDX100 on every signal 13.7 % challenge
# fails, on strong signals only 2.9 % (pooled +0.26R per trade for the strongest third against +0.10 to +0.13R).
STRONG_ONLY_SYMBOLS = regime_filter.parse_symbols(os.getenv("MULTI_STRONG_ONLY_SYMBOLS", ""))
STRONG_RSI = _env_f("MULTI_STRONG_RSI", 65.0)
# per-symbol ceiling on one trade's risk, e.g. MULTI_SYMBOL_MAX_RISK=NDX100=0.004: a min lot above it is skipped.
# Can only tighten MULTI_MAX_RISK_PER_TRADE (the parser rejects larger values).
SYMBOL_MAX_RISK = parse_symbol_risk(os.getenv("MULTI_SYMBOL_MAX_RISK", ""))
# calm-market-only symbols (strategy/calm_filter.py), e.g. MULTI_CALM_ONLY_SYMBOLS=BTCUSD,ETHUSD: a signal is skipped
# when ATR % of price is at least MULTI_CALM_MAX_RATIO (1.2) x its 30-day median.  Backtest 2026-10-13: BTCUSD calm
# entries +0.23R against +0.06R, ETHUSD +0.25R against +0.02R; no effect on gold, USDJPY or NDX100.
CALM_ONLY_SYMBOLS = regime_filter.parse_symbols(os.getenv("MULTI_CALM_ONLY_SYMBOLS", ""))
CALM_MAX_RATIO = _env_f("MULTI_CALM_MAX_RATIO", calm_filter.MAX_RATIO)
# cap on the total value of the open positions in these symbols, as a share of equity (risk/margin_cap.py), e.g.
# MULTI_NOTIONAL_CAP_SYMBOLS=BTCUSD,ETHUSD with MULTI_NOTIONAL_CAP=0.6.  FundedNext: crypto at 1:1 leverage and
# "70 % or more" margin use counts as gambling.  A capped trade is smaller than its risk budget, never bigger.
NOTIONAL_CAP_SYMBOLS = regime_filter.parse_symbols(os.getenv("MULTI_NOTIONAL_CAP_SYMBOLS", ""))
NOTIONAL_CAP = _env_f("MULTI_NOTIONAL_CAP", 0.0)
# reversal exit (strategy/reversal_exit.py) for these symbols, e.g. MULTI_REVERSAL_EXIT_SYMBOLS=BTCUSD,ETHUSD: a trade
# at least MULTI_REVERSAL_MIN_PROFIT_ATR (2) x its entry ATR in profit is closed when the last completed H1 candle is
# against it and at least MULTI_REVERSAL_CANDLE_ATR (1.5) x ATR tall.  Backtest 2026-10-14: same profit on BTCUSD and
# ETHUSD, worst drawdown about a quarter lower, win rate 33 % -> 37 %.
REVERSAL_EXIT_SYMBOLS = regime_filter.parse_symbols(os.getenv("MULTI_REVERSAL_EXIT_SYMBOLS", ""))
REVERSAL_MIN_PROFIT_ATR = _env_f("MULTI_REVERSAL_MIN_PROFIT_ATR", reversal_exit.MIN_PROFIT_ATR)
REVERSAL_CANDLE_ATR = _env_f("MULTI_REVERSAL_CANDLE_ATR", reversal_exit.CANDLE_ATR)
# weekend-flat symbols (strategy/weekend_flat.py), e.g. MULTI_WEEKEND_FLAT_SYMBOLS=BTCUSD,ETHUSD: open positions are
# closed from Friday 20:00 UTC and nothing new is opened until Sunday 21:00 UTC.  FundedNext trades crypto Monday to
# Friday only.  Backtest 2026-10-17: same profit, worst day -$523 -> -$318 (Monday gaps avoided).
WEEKEND_FLAT_SYMBOLS = regime_filter.parse_symbols(os.getenv("MULTI_WEEKEND_FLAT_SYMBOLS", ""))


def symbol_max_risk(symbol: str) -> float:
    return SYMBOL_MAX_RISK.get(symbol, MAX_RISK_PER_TRADE)


def symbol_risk(symbol: str) -> float:
    return SYMBOL_RISK.get(symbol, RISK_PER_TRADE)


def symbols() -> list[str]:
    env = os.getenv("MULTI_SYMBOLS", "").strip()
    if env:
        return [s.strip() for s in env.split(",") if s.strip()]
    try:
        passers = json.loads((REPORTS / "multi_symbol_scan.json").read_text())["passers"]
    except Exception:
        return []
    return [s for s in passers if s != "BTCUSD.vx"]          # live.py owns BTCUSD.vx


def magic_for(symbol: str) -> int:
    return MAGIC_BASE + zlib.crc32(symbol.encode()) % 100_000


def close_allowed(account: dict) -> bool:
    """Closing positions is allowed with the kill switch ON (an emergency stop must still flatten),
    but only on the account type the owner allowed and with live trading enabled."""
    if not (_env_b("MULTI_LIVE_TRADING") and safety.live_trading_enabled()):
        return False
    mode = _ACCOUNT_MODES.get(int(account.get("trade_mode", -1)), "unknown")
    return mode == os.getenv("LIVE_ACCOUNT_MODE", "demo").strip().lower()


def live_send_allowed(account: dict) -> tuple[bool, str]:
    if not _env_b("MULTI_LIVE_TRADING"):
        return False, "MULTI_LIVE_TRADING is off"
    if not safety.live_trading_enabled():
        return False, "LIVE_TRADING is off"
    if safety.kill_switch_active():
        return False, "kill switch active"
    mode = _ACCOUNT_MODES.get(int(account.get("trade_mode", -1)), "unknown")
    allowed = os.getenv("LIVE_ACCOUNT_MODE", "demo").strip().lower()
    if mode != allowed:
        return False, f"account is {mode}, LIVE_ACCOUNT_MODE={allowed}"
    return True, "ok"


# -- pure helpers (unit-tested) ----------------------------------------------------
def completed_bars(df: pd.DataFrame, now: datetime) -> pd.DataFrame:
    """Drop the still-forming H1 bar (time >= start of the current hour)."""
    cur = pd.Timestamp(now).floor("1h")
    t = pd.to_datetime(df["time"], utc=True)
    return df[t < cur].reset_index(drop=True)


def size_volume(*, equity: float, risk_frac: float, max_risk_frac: float, sl_dist: float,
                value_per_unit: float, vmin: float, vstep: float, vmax: float) -> tuple[float, float, str]:
    """(volume, risk $, note).  volume 0 = skip."""
    if sl_dist <= 0 or value_per_unit <= 0 or equity <= 0:
        return 0.0, 0.0, "bad inputs"
    per_lot = sl_dist * value_per_unit
    raw = equity * risk_frac / per_lot
    vol = math.floor(raw / vstep + 1e-9) * vstep
    if vol < vmin:
        if vmin * per_lot <= equity * max_risk_frac:
            vol = vmin
        else:
            return 0.0, vmin * per_lot, f"min lot risks ${vmin * per_lot:.2f} > {max_risk_frac:.1%} of equity"
    vol = min(vol, vmax)
    return round(vol, 8), vol * per_lot, "ok"


VALUE_MISMATCH = 0.10      # tick value vs broker profit calculator: warn above 10 % apart


def loss_value_per_unit(spec, calc_value: float | None, account_ccy: str) -> tuple[float | None, str]:
    """$ lost per 1.0 adverse price move per lot, for sizing.  Uses the LARGER of the tick-value figure
    and the broker's profit calculator, so a wrong tick value can never make a trade bigger (Valetax
    DAX40.vx: tick value says $1 / point / lot, real ~$11.2).  When the calculator is unavailable and the
    symbol pays profit in another currency, the tick value cannot be trusted -> None (skip the trade)."""
    tick_v = spec.value_per_price_unit_per_lot
    if calc_value and calc_value > 0:
        v = max(tick_v, calc_value)
        off = abs(calc_value - tick_v) / max(calc_value, tick_v)
        return v, (f"tick value {tick_v:.4g} vs calculator {calc_value:.4g} per unit/lot -> using {v:.4g}"
                   if off > VALUE_MISMATCH else "ok")
    if spec.currency_profit and account_ccy and spec.currency_profit != account_ccy:
        return None, f"cannot verify value per point ({spec.currency_profit} profit, calculator unavailable)"
    return (tick_v, "ok") if tick_v > 0 else (None, "no tick value")


def stop_plan(direction: str, price: float, atr: float, stops_level: float,
              sl_atr: float = SL_ATR, tp_atr: float = TP_ATR) -> tuple[float, float, float]:
    sl_d = max(sl_atr * atr, stops_level * 1.15)
    tp_d = max(tp_atr * atr, stops_level * 1.15)
    sl = price - sl_d if direction == "BUY" else price + sl_d
    tp = price + tp_d if direction == "BUY" else price - tp_d
    return sl, tp, sl_d


# -- persistence -----------------------------------------------------------------
def _conn(path: Path = DB) -> sqlite3.Connection:
    STATE.mkdir(exist_ok=True)
    c = sqlite3.connect(path)
    c.execute("""CREATE TABLE IF NOT EXISTS trades(
        ticket INTEGER PRIMARY KEY, symbol TEXT, grp TEXT, opened_utc TEXT, signal_bar_utc TEXT,
        direction TEXT, volume REAL, entry REAL, sl REAL, tp REAL, atr REAL, risk_usd REAL,
        status TEXT DEFAULT 'OPEN', closed_utc TEXT, exit REAL, exit_reason TEXT, pnl_usd REAL, r_multiple REAL)""")
    c.execute("""CREATE TABLE IF NOT EXISTS events(
        id INTEGER PRIMARY KEY AUTOINCREMENT, ts_utc TEXT, kind TEXT, payload TEXT)""")
    return c


def _event(c, kind: str, payload: dict) -> None:
    c.execute("INSERT INTO events(ts_utc,kind,payload) VALUES(?,?,?)",
              (datetime.now(timezone.utc).isoformat(), kind, json.dumps(payload, default=str)))
    c.commit()


def _load_ls() -> dict:
    try:
        return json.loads(LS.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_ls(s: dict) -> None:
    LS.write_text(json.dumps(s, indent=2, default=str), encoding="utf-8")


def guard_state(c, open_pos: list[dict], groups: dict, equity: float, peak: float, now: datetime) -> pg.GuardState:
    """Rebuild the guard state from MT5 positions + the trade DB (restart-safe)."""
    st = pg.GuardState(peak_equity=peak)
    rows = {r[0]: r for r in c.execute("SELECT ticket, symbol, risk_usd FROM trades").fetchall()}
    for p in open_pos:
        r = rows.get(p["ticket"])
        risk = (r[2] / equity) if r and r[2] and equity > 0 else RISK_PER_TRADE
        st.open.append(pg.OpenPos(p["symbol"], groups.get(p["symbol"], ""), risk))
    day = now.strftime("%Y-%m-%d")
    realised = c.execute("SELECT COALESCE(SUM(pnl_usd),0) FROM trades WHERE status='CLOSED' AND substr(closed_utc,1,10)=?",
                         (day,)).fetchone()[0]
    st.day, st.day_realised = day, float(realised)
    st.day_start_equity = equity - float(realised)
    for sym, t in c.execute("SELECT symbol, MAX(closed_utc) FROM trades WHERE status='CLOSED' GROUP BY symbol"):
        if t:
            st.last_exit[sym] = datetime.fromisoformat(t)
    return st


# -- broker actions -----------------------------------------------------------------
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


def _sync_closed(gw, c, magics: set[int]) -> None:
    """Mark the bot's OPEN trades CLOSED from MT5's closing deals.  Matched by position ticket, not by the deal's
    magic: a trade closed by hand in MT5 (or on the phone) gets a closing deal with magic 0."""
    mt5 = gw.raw()
    now = datetime.now(timezone.utc)
    for d in mt5.history_deals_get(now - timedelta(days=45), now + timedelta(days=1)) or []:
        if int(d.entry) not in (1, 3):
            continue
        row = c.execute("SELECT status, risk_usd FROM trades WHERE ticket=?", (int(d.position_id),)).fetchone()
        if not row and _adopt_closed(gw, c, int(d.position_id), magics):
            row = c.execute("SELECT status, risk_usd FROM trades WHERE ticket=?", (int(d.position_id),)).fetchone()
        if not row or row[0] != "OPEN":
            continue
        pnl = float(d.profit) + float(d.commission) + float(d.swap) + float(getattr(d, "fee", 0.0))
        reason = {4: "stop", 5: "target"}.get(int(getattr(d, "reason", -1)),
                                              "manual/time" if int(d.magic) in magics else "manual")
        r_mult = pnl / row[1] if row[1] else None
        c.execute("""UPDATE trades SET status='CLOSED', closed_utc=?, exit=?, exit_reason=?, pnl_usd=?, r_multiple=?
                     WHERE ticket=?""", (gw.to_utc(int(d.time)).isoformat(), float(d.price), reason, round(pnl, 2),
                                         None if r_mult is None else round(r_mult, 3), int(d.position_id)))
        _event(c, "closed", {"ticket": int(d.position_id), "symbol": d.symbol, "reason": reason, "pnl": round(pnl, 2)})
        log.info("TRADE CLOSED #%d %s %s pnl $%.2f", d.position_id, d.symbol, reason, pnl)
    c.commit()


POSITION_WAIT_S = 10.0


def _find_position(gw, symbol, magic, order=0, wait_s=None, step_s=0.5):
    """The bot's position on `symbol` just after a fill.  It can take a moment to appear in the terminal
    (FundedNext 2026-10-14: none of the 4 fills was there straight away, so no trade was recorded), so poll for
    up to `wait_s` seconds.  The position whose ticket is the order's ticket wins, else the newest."""
    deadline = time.monotonic() + (POSITION_WAIT_S if wait_s is None else wait_s)
    while True:
        mine = [p for p in gw.positions(symbol) if p["magic"] == magic]
        if mine:
            return next((p for p in mine if order and p["ticket"] == order), max(mine, key=lambda p: p["time"]))
        if time.monotonic() >= deadline:
            return None
        time.sleep(step_s)


def _record_adopted(gw, c, ticket, symbol, group, direction, volume, entry, sl, tp, opened) -> None:
    """Write a bot trade that is missing from the trade DB (filled, but not found right after the send).  Entry,
    stop, target and volume come from MT5; ATR = stop distance / 2 (the stop is 2 ATR); risk = the loss at the
    stop from MT5's own profit calculator (None when there is no stop or MT5 cannot say)."""
    mt5 = gw.raw()
    risk = None
    if sl and sl > 0:
        try:
            kind = mt5.ORDER_TYPE_BUY if direction == "BUY" else mt5.ORDER_TYPE_SELL
            v = mt5.order_calc_profit(kind, symbol, float(volume), float(entry), float(sl))
            risk = abs(float(v)) if v is not None else None
        except Exception:                                                        # noqa: BLE001
            risk = None
    atr = abs(entry - sl) / 2.0 if sl and sl > 0 else None
    c.execute("""INSERT OR IGNORE INTO trades(ticket, symbol, grp, opened_utc, signal_bar_utc, direction, volume,
                 entry, sl, tp, atr, risk_usd) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
              (int(ticket), symbol, group, opened.isoformat(), None, direction, float(volume), float(entry),
               float(sl) if sl else None, float(tp) if tp else None, atr, None if risk is None else round(risk, 2)))
    c.commit()
    _event(c, "adopted", {"ticket": int(ticket), "symbol": symbol, "direction": direction, "entry": float(entry)})
    log.warning("ADOPTED #%s %s %s %.2f @ %.5g SL %.5g TP %.5g risk $%s (was missing from the trade DB)", ticket,
                symbol, direction, float(volume), float(entry), float(sl or 0), float(tp or 0),
                "?" if risk is None else f"{risk:.2f}")


def _adopt_open(gw, c, mine, groups) -> int:
    """Record the bot's open positions (magic matched) that have no row in the trade DB."""
    known = {r[0] for r in c.execute("SELECT ticket FROM trades")}
    n = 0
    for p in mine:
        if p["ticket"] not in known:
            _record_adopted(gw, c, p["ticket"], p["symbol"], groups.get(p["symbol"], ""), p["type"], p["volume"],
                            p["price_open"], p["sl"], p["tp"], gw.to_utc(p["time"]))
            n += 1
    return n


_NOT_MINE: set = set()          # closed positions already checked and not opened by the bot


def _adopt_closed(gw, c, position_id: int, magics: set[int]) -> bool:
    """A closing deal for a position missing from the trade DB: record it first when the bot opened it (its
    opening deal carries one of the bot's magics), so the close below is counted.  Hand trades are skipped."""
    if position_id in _NOT_MINE:
        return False
    mt5 = gw.raw()
    try:
        deals = list(mt5.history_deals_get(position=position_id) or [])
    except Exception:                                                            # noqa: BLE001
        deals = []
    opening = next((x for x in deals if int(x.entry) == 0), None)
    if opening is None or int(opening.magic) not in magics:
        _NOT_MINE.add(position_id)
        return False
    sl = tp = 0.0
    try:
        for o in mt5.history_orders_get(position=position_id) or []:
            if float(getattr(o, "sl", 0) or 0) > 0:
                sl, tp = float(o.sl), float(getattr(o, "tp", 0) or 0)
                break
    except Exception:                                                            # noqa: BLE001
        pass
    _record_adopted(gw, c, position_id, opening.symbol, "", "BUY" if int(opening.type) == 0 else "SELL",
                    float(opening.volume), float(opening.price), sl, tp, gw.to_utc(int(opening.time)))
    return True


def _send(gw, spec, direction, volume, sl_d, tp_d, magic, c) -> dict:
    mt5 = gw.raw()
    rc, r, px = -1, None, 0.0
    for attempt in range(3):
        tick = gw.get_tick(spec.symbol)
        px = tick["ask"] if direction == "BUY" else tick["bid"]
        sl = px - sl_d if direction == "BUY" else px + sl_d
        tp = px + tp_d if direction == "BUY" else px - tp_d
        req = build_request(gateway=gw, spec=spec, direction=direction, entry=px, volume=volume,
                            sl=sl, tp=tp, magic=magic, comment=COMMENT, deviation=DEVIATION)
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


_REVERSAL_LOGGED: set = set()          # (ticket, bar) already reported, so a dry run does not repeat itself


def _reversal_exit(gw, c, p, spec, now, close_ok: bool) -> bool:
    """Close a position that is well in profit when a big hourly candle goes against it (strategy/reversal_exit.py).
    Only the last completed bar is judged, so it acts at the start of the next hour.  close_ok false: logged only."""
    row = c.execute("SELECT entry, atr, opened_utc FROM trades WHERE ticket=?", (p["ticket"],)).fetchone()
    if not row or not row[0] or not row[1] or not row[2]:
        return False
    bars = gw.get_rates(p["symbol"], "H1", reversal_exit.H1_BARS)
    if bars is None or bars.empty:
        return False
    done = completed_bars(bars, now)
    hit, why = reversal_exit.check(done, direction=p["type"], entry=float(row[0]), atr_entry=float(row[1]),
                                   opened=datetime.fromisoformat(row[2]), min_profit_atr=REVERSAL_MIN_PROFIT_ATR,
                                   candle_atr=REVERSAL_CANDLE_ATR)
    if not hit:
        return False
    key = (p["ticket"], str(done["time"].iloc[-1]))
    if close_ok:
        ok = _close(gw, spec, p, "reversal", c)
    else:
        ok = False
        if key not in _REVERSAL_LOGGED:
            _event(c, "would_close", {"ticket": p["ticket"], "symbol": p["symbol"], "reason": "reversal"})
    if close_ok or key not in _REVERSAL_LOGGED:
        log.warning("REVERSAL EXIT %s #%s %s: %s", "CLOSE" if close_ok else "WOULD CLOSE", p["ticket"], p["symbol"], why)
    _REVERSAL_LOGGED.add(key)
    return ok


# -- one pass ---------------------------------------------------------------------------
def run_once(*, now: datetime | None = None) -> dict:
    from mt5.gateway import MT5Gateway
    now = now or datetime.now(timezone.utc)
    syms = symbols()
    ls = _load_ls()
    c = _conn()
    gw = MT5Gateway()
    status = {"generated_utc": now.isoformat(), "symbols": syms, "risk_per_trade": RISK_PER_TRADE, "symbol_risk": SYMBOL_RISK,
              "kill_switch_active": safety.kill_switch_active(), "entries": {}}
    if not syms:
        status["error"] = "no symbols (run backtest.multi_symbol_scan or set MULTI_SYMBOLS)"
        _write_status(status)
        return status
    if not gw.connect():
        status["error"] = "MT5 connection failed"
        _write_status(status)
        return status
    try:
        mt5 = gw.raw()
        acct = gw.account_info()
        equity = float(acct.get("equity") or acct.get("balance") or 0.0)
        ls["peak_equity"] = max(float(ls.get("peak_equity") or 0.0), equity)
        send_ok, send_why = live_send_allowed(acct)
        status.update(mode="LIVE" if send_ok else "DRY_RUN", send_block_reason=None if send_ok else send_why,
                      equity=equity, balance=float(acct.get("balance") or equity), peak_equity=ls["peak_equity"])
        magics = {magic_for(s): s for s in syms}
        _sync_closed(gw, c, set(magics))
        groups, specs = {}, {}
        for s in syms:
            info = mt5.symbol_info(s)
            groups[s] = (info.path or "").split("\\")[0] if info else ""
            specs[s] = gw.get_spec(s)
        mine = [p for p in gw.positions() if p["magic"] in magics]
        _adopt_open(gw, c, mine, groups)

        # manage: weekend flat + time exit + missing-SL repair
        for p in mine:
            spec = specs.get(p["symbol"])
            if spec is None:
                continue
            held_h = (now - gw.to_utc(p["time"])).total_seconds() / 3600.0
            if p["symbol"] in WEEKEND_FLAT_SYMBOLS and weekend_flat.close_due(now):
                _close(gw, spec, p, "weekend", c)
            elif held_h >= MAX_HOLD_H:
                _close(gw, spec, p, "time", c)
            elif p["sl"] <= 0:
                row = c.execute("SELECT sl, tp FROM trades WHERE ticket=?", (p["ticket"],)).fetchone()
                if not (row and _ensure_sl(gw, spec, p, row[0], row[1], c)):
                    _close(gw, spec, p, "no_sl", c)
            elif p["symbol"] in REVERSAL_EXIT_SYMBOLS:
                _reversal_exit(gw, c, p, spec, now, close_allowed(acct))
        mine = [p for p in gw.positions() if p["magic"] in magics]

        # prop-firm controls (only when a challenge rehearsal / prop account is configured)
        if FLATTEN.exists():
            status["emergency_flatten"] = _emergency_flatten(gw, c, mine, specs, close_allowed(acct))
            mine = [p for p in gw.positions() if p["magic"] in magics]
            if not mine:
                FLATTEN.unlink(missing_ok=True)
        prop = _prop_controls(gw, c, ls, mine, specs, equity, float(acct.get("balance") or equity), now, send_ok,
                              close_ok=close_allowed(acct))
        if prop is not None:
            status["prop"] = prop.to_dict()
            mine = [p for p in gw.positions() if p["magic"] in magics]
        status["open_positions"] = mine

        # entries
        into_bar = (now - pd.Timestamp(now).floor("1h").to_pydatetime()).total_seconds()
        due = (pd.Timestamp(now).floor("1h") - pd.Timedelta(hours=1)).isoformat()
        evaluated = ls.setdefault("evaluated", {})
        if safety.kill_switch_active():
            status["entries"]["*"] = "kill switch active"
        elif into_bar > ENTRY_WINDOW_S:
            status["entries"]["*"] = f"{into_bar:.0f}s into the bar > window {ENTRY_WINDOW_S:.0f}s"
        elif prop is not None and not prop.allow_entries:
            status["entries"]["*"] = "prop controls: " + "; ".join(prop.reasons)
        else:
            news = NewsFilter(fail_closed=_env_b("MULTI_NEWS_FAIL_CLOSED"))
            gst = guard_state(c, mine, groups, equity, ls["peak_equity"], now)
            # dashboard settings (strategy/bot_settings.py): per market on/off, risk % or fixed lot, stop / target ATR,
            # and auto risk (shrinks towards the loss floor); markets not in the file keep the .env behaviour
            cfg = bot_settings.load()
            auto = bot_settings.cushion_multiplier(cfg, equity)
            for s in syms:
                key = f"{s}|{due}"
                if key in evaluated:
                    continue
                mk = bot_settings.for_symbol(cfg, s)
                if mk and not mk["enabled"]:
                    status["entries"][s] = {"decision": "skip", "reason": "switched off in the dashboard settings"}
                    continue
                if s in WEEKEND_FLAT_SYMBOLS and weekend_flat.in_flat_window(now):
                    status["entries"][s] = {"decision": "skip", "reason": "weekend flat (Fri 20:00 - Sun 21:00 UTC)"}
                    continue
                cap_used = 0.0
                if s in NOTIONAL_CAP_SYMBOLS and NOTIONAL_CAP > 0:      # read again: an order sent this pass counts
                    cap_used = margin_cap.used_notional(
                        gw.positions(), {k: v.contract_size for k, v in specs.items() if v is not None},
                        NOTIONAL_CAP_SYMBOLS)
                base = (mk["risk_pct"] / 100 if mk else symbol_risk(s)) * auto
                status["entries"][s] = res = _evaluate_symbol(
                    gw, mt5, c, s, specs[s], groups[s], due, now, equity, news, gst, send_ok, ls,
                    risk=min(base, prop.risk_cap) if prop is not None else base, cap_used=cap_used, mk=mk)
                if res.get("final"):
                    evaluated[key] = res.get("decision", "done")
                    if res.get("reason"):
                        ls.setdefault("why", {})[key] = why_text(res)
        ls["evaluated"] = newest(evaluated, 2000)
        ls["why"] = newest(ls.get("why") or {}, 500)
        _save_ls(ls)
        summ = c.execute("SELECT COUNT(*), COALESCE(SUM(pnl_usd),0), AVG(r_multiple) FROM trades WHERE status='CLOSED'").fetchone()
        status.update(closed_trades=summ[0], net_pl_usd=round(summ[1], 2),
                      expectancy_R=None if summ[2] is None else round(summ[2], 4))
        _write_status(status)
        return status
    finally:
        gw.shutdown()
        c.close()


def _evaluate_symbol(gw, mt5, c, s, spec, group, due, now, equity, news, gst, send_ok, ls,
                     risk: float = RISK_PER_TRADE, cap_used: float = 0.0, mk: dict | None = None) -> dict:
    if spec is None:
        return {"decision": "skip", "reason": "no symbol spec", "final": True}
    df = gw.get_rates(s, "H1", 400)
    if df is None or df.empty:
        return {"decision": "retry", "reason": "no rates"}
    done = completed_bars(df, now)
    if done.empty or pd.Timestamp(done["time"].iloc[-1]).isoformat() != pd.Timestamp(due).isoformat():
        return {"decision": "retry", "reason": f"last completed bar {None if done.empty else done['time'].iloc[-1]} != {due}"}
    sig = btc_h1_signal.generate(s, done)
    if sig.decision == "HOLD":
        return {"decision": "hold", "final": True}
    out = {"decision": sig.decision, "side": sig.decision, "signal_bar_utc": sig.signal_bar_utc}
    if sig.decision == "SELL" and s in LONG_ONLY_SYMBOLS:
        return {**out, "decision": "blocked", "reason": "buy-only symbol", "final": True}
    if s in STRONG_ONLY_SYMBOLS:
        rsi = float((getattr(sig, "features", None) or {}).get("rsi14", float("nan")))
        if not (rsi >= STRONG_RSI if sig.decision == "BUY" else rsi <= 100 - STRONG_RSI):
            return {**out, "decision": "blocked", "reason": f"weak signal: RSI {rsi:.1f}", "final": True}
    if s in REGIME_SYMBOLS:
        allowed, why = regime_filter.side200(sig.decision, gw.get_rates(s, "D1", regime_filter.D1_BARS), now)
        if allowed is None:                                  # no daily data yet: try again next pass
            return {**out, "decision": "retry", "reason": f"regime: {why}"}
        if not allowed:
            return {**out, "decision": "blocked", "reason": f"regime: {why}", "final": True}
    if s in CALM_ONLY_SYMBOLS:
        wide = gw.get_rates(s, "H1", calm_filter.H1_BARS)
        calm, why = calm_filter.allowed(None if wide is None or wide.empty else completed_bars(wide, now), CALM_MAX_RATIO)
        if calm is None:                                     # not enough bars yet: try again next pass
            return {**out, "decision": "retry", "reason": f"calm filter: {why}"}
        if not calm:
            return {**out, "decision": "blocked", "reason": f"jumpy market: {why}", "final": True}
    ev = news.blocking_event(s, now)
    if news.is_blocked(s, now):
        return {**out, "decision": "blocked", "reason": f"news: {ev['event'] if ev else 'calendar unavailable'}", "final": True}
    atr = float(base_atr(done["high"].to_numpy(float), done["low"].to_numpy(float), done["close"].to_numpy(float), 14)[-1])
    tick = gw.get_tick(s)
    if not tick or (tick.get("age_seconds") or 1e9) > MAX_TICK_AGE_S:
        return {**out, "decision": "retry", "reason": "stale tick"}
    if atr <= 0 or tick["spread"] > MAX_SPREAD_ATR * atr:
        return {**out, "decision": "retry", "reason": f"spread {tick['spread']:.5g} > {MAX_SPREAD_ATR} x ATR {atr:.5g}"}
    px = tick["ask"] if sig.decision == "BUY" else tick["bid"]
    sl, tp, sl_d = stop_plan(sig.decision, px, atr, spec.stops_level_price,
                             **({"sl_atr": mk["sl_atr"], "tp_atr": mk["tp_atr"]} if mk else {}))
    vpu, vnote = loss_value_per_unit(spec, gw.calc_value_per_unit(s, sig.decision, px),
                                     (gw.account_info() or {}).get("currency", "USD"))
    if vpu is None:
        return {**out, "decision": "skip", "reason": vnote, "final": True}
    if vnote != "ok":
        log.warning("%s sizing: %s", s, vnote)
    if mk:                              # dashboard settings: risk % or fixed lot, never above bot_settings.HARD_MAX_RISK
        vol, risk_usd, note = bot_settings.size(mk, equity=equity, risk_frac=risk, sl_dist=sl_d, value_per_unit=vpu,
                                                vmin=spec.volume_min, vstep=spec.volume_step, vmax=spec.volume_max)
    else:
        vol, risk_usd, note = size_volume(equity=equity, risk_frac=min(risk, symbol_max_risk(s)), max_risk_frac=symbol_max_risk(s),
                                          sl_dist=sl_d, value_per_unit=vpu,
                                          vmin=spec.volume_min, vstep=spec.volume_step, vmax=spec.volume_max)
    if vol <= 0:
        return {**out, "decision": "skip", "reason": note, "final": True}
    if s in NOTIONAL_CAP_SYMBOLS and NOTIONAL_CAP > 0:
        full = vol
        vol, cnote = margin_cap.cap_volume(vol, price=px, contract_size=spec.contract_size, equity=equity, used=cap_used,
                                           max_frac=NOTIONAL_CAP, vstep=spec.volume_step, vmin=spec.volume_min)
        if vol <= 0:
            return {**out, "decision": "skip", "reason": cnote, "final": True}
        if cnote != "ok":
            risk_usd *= vol / full
            log.info("%s sizing: %s", s, cnote)
    ok, why = pg.allow_entry(GUARD, gst, symbol=s, group=group, risk_frac=risk_usd / equity, now=now, equity=equity)
    if not ok:
        return {**out, "decision": "blocked", "reason": f"guard: {why}", "final": True}
    ok, why, retry = account_risk.check_gw(gw, new_risk=risk_usd, symbol=s, side=sig.decision)   # both bots + hand trades
    if not ok:
        return {**out, "decision": "retry" if retry else "blocked", "reason": why, **({} if retry else {"final": True})}
    plan = {"entry": px, "sl": sl, "tp": tp, "volume": vol, "risk_usd": round(risk_usd, 2), "atr": atr}
    if not send_ok:
        _event(c, "would_send", {"symbol": s, "direction": sig.decision, **plan})
        log.info("DRY RUN -- would %s %s %.2f @ ~%.5g SL %.5g TP %.5g risk $%.2f", sig.decision, s, vol, px, sl, tp, risk_usd)
        pg.on_open(gst, symbol=s, group=group, risk_frac=risk_usd / equity)      # count it against caps this pass
        return {**out, "decision": "dry_run", "plan": plan, "final": True}
    magic = magic_for(s)
    res = _send(gw, spec, sig.decision, vol, sl_d, abs(tp - px), magic, c)
    if res.get("ok") and res.get("ticket"):
        c.execute("""INSERT OR REPLACE INTO trades(ticket, symbol, grp, opened_utc, signal_bar_utc, direction, volume,
                     entry, sl, tp, atr, risk_usd) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                  (res["ticket"], s, group, now.isoformat(), sig.signal_bar_utc, sig.decision, vol, res["fill"],
                   res["sl"], res["tp"], atr, round(risk_usd, 2)))
        c.commit()
        pg.on_open(gst, symbol=s, group=group, risk_frac=risk_usd / equity)
        log.warning("LIVE OPEN #%s %s %s %.2f @ %.5g SL %.5g TP %.5g risk $%.2f", res["ticket"], s, sig.decision, vol,
                    res["fill"], res["sl"], res["tp"], risk_usd)
    return {**out, **send_outcome(res, s)}


def send_outcome(res: dict, symbol: str = "") -> dict:
    """Decision after a send.  A dropped link to the trade server is not final: the bar is evaluated again on the
    next pass (signal, guard and sizing all redone), for as long as the entry window is open."""
    if res.get("ok"):
        return {"decision": "sent", "result": res, "final": True}
    if res.get("retcode") == _NO_CONNECTION:
        log.warning("%s order rejected: no connection to the trade server -> retry next pass", symbol)
        return {"decision": "retry", "reason": "no connection to trade server", "result": res}
    return {"decision": "send_failed", "result": res, "final": True}


def _emergency_flatten(gw, c, mine, specs, allowed: bool) -> dict:
    """Close every bot position at market (website Emergency stop)."""
    done = []
    for p in mine:
        spec = specs.get(p["symbol"])
        if spec is None:
            continue
        if allowed:
            ok = _close(gw, spec, p, "emergency", c)
            done.append({"ticket": p["ticket"], "symbol": p["symbol"], "closed": bool(ok)})
            log.critical("EMERGENCY CLOSE #%s %s -> %s", p["ticket"], p["symbol"], "closed" if ok else "FAILED")
        else:
            _event(c, "would_close", {"ticket": p["ticket"], "symbol": p["symbol"], "reason": "emergency"})
            done.append({"ticket": p["ticket"], "symbol": p["symbol"], "closed": False, "dry_run": True})
    return {"positions": len(mine), "results": done, "allowed": allowed}


def _prop_controls(gw, c, ls, mine, specs, equity, balance, now, send_ok, close_ok=None):
    """Apply risk/prop_controls when a prop challenge is configured (PROP_CHALLENGE in .env).
    close_ok: may positions be closed (close_allowed) -- true with the kill switch on, so a website Pause or an
    earlier kill never switches the loss protection off; defaults to send_ok."""
    from tools import challenge_tracker as ct
    if not ct.enabled():
        return None
    close_ok = send_ok if close_ok is None else close_ok
    try:
        ch = json.loads(ct.OUT.read_text(encoding="utf-8"))
    except Exception:
        ch = None
    rules = ct.current_rules()                          # the firm named by PROP_CHALLENGE
    day = ct.trading_day(now, rules.day_reset_utc_hour)
    if ls.get("prop_day") != day:                       # firm baseline: higher of balance / equity at day start
        ls["prop_day"], ls["prop_day_ref"] = day, max(balance, equity)
    if ch is not None:
        ch = dict(ch, day_ref=ls["prop_day_ref"])
    row = c.execute("SELECT MAX(closed_utc) FROM trades WHERE status='CLOSED' AND pnl_usd < 0").fetchone()
    last_loss = datetime.fromisoformat(row[0]) if row and row[0] else None
    # with dashboard settings saved, the per-trade ceiling is bot_settings.HARD_MAX_RISK, so the dashboard risk % and
    # auto risk (up to 1.5x in profit) may go above the .env value; the daily-room rule still shrinks it when today's
    # loss room is small, and MULTI_MAX_TOTAL_OPEN_RISK still caps all open trades together
    base_cap = bot_settings.HARD_MAX_RISK if bot_settings.load() else RISK_PER_TRADE
    d = prop_controls.decide(challenge=ch, equity=equity, positions=mine, last_losing_close=last_loss, now=now,
                             trading_day=day, halted_day=ls.get("prop_halt_day"), base_risk=base_cap)
    if d.halt_today:
        ls["prop_halt_day"] = day
    for p in [p for p in mine if d.flatten_all or p["ticket"] in d.close_tickets]:
        spec = specs.get(p["symbol"])
        if spec is None:
            continue
        reason = "prop_flatten" if d.flatten_all else "idea_loss"
        if close_ok:
            _close(gw, spec, p, reason, c)
        else:
            _event(c, "would_close", {"ticket": p["ticket"], "symbol": p["symbol"], "reason": reason})
        log.warning("PROP CONTROL %s #%s %s (P/L %.2f): %s", "CLOSE" if close_ok else "WOULD CLOSE", p["ticket"],
                    p["symbol"], p.get("profit") or 0.0, "; ".join(d.reasons))
    if d.kill and close_ok and not safety.kill_switch_active():
        reasons = "; ".join(d.reasons)
        (STATE / "KILL_SWITCH").write_text(f"{now.isoformat()}  prop controls: {reasons}\n", encoding="utf-8")
        log.critical("KILL SWITCH TRIPPED by prop controls: %s", "; ".join(d.reasons))
    return d


def newest(d: dict, n: int) -> dict:
    """The n newest "SYMBOL|bar time" entries.  By bar time, not by key: sorting the keys sorts by symbol, and the
    cap then dropped BTCUSD's newest bars first (the next pass evaluated such a bar again)."""
    return dict(sorted(d.items(), key=lambda kv: (kv[0].split("|", 1)[-1], kv[0]))[-n:])


def why_text(res: dict) -> str:
    """'BUY regime: daily close 4136 below EMA200 4307' -- the signal's side and why it was not traded."""
    return f"{res.get('side', '')} {res.get('reason', '')}".strip()[:200]


def _entry_text(v) -> str:
    if not isinstance(v, dict):
        return v
    d = v.get("decision")
    return f"{d}: {why_text(v)}" if d in ("blocked", "skip") and v.get("reason") else d


def _write_status(st: dict) -> None:
    REPORTS.mkdir(exist_ok=True)
    (REPORTS / "multi_live_status.json").write_text(json.dumps(st, indent=2, default=str), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--loop", type=int, default=0)
    a = ap.parse_args()
    print(f"MULTI-SYMBOL LIVE  MULTI_LIVE_TRADING={_env_b('MULTI_LIVE_TRADING')}  LIVE_TRADING={safety.live_trading_enabled()}  "
          f"KILL={'ACTIVE' if safety.kill_switch_active() else 'clear'}  symbols={symbols()}")
    while True:
        try:
            st = run_once()
            print(f"[{st['generated_utc'][:19]}] {st.get('mode')} eq ${st.get('equity')} open {len(st.get('open_positions') or [])} "
                  f"closed {st.get('closed_trades')} net ${st.get('net_pl_usd')} | " +
                  json.dumps({k: _entry_text(v) for k, v in st.get('entries', {}).items()})[:900])
        except KeyboardInterrupt:
            return 0
        except Exception as e:
            log.exception("multi pass failed: %s", e)
        if a.loop <= 0:
            return 0
        try:
            time.sleep(max(10, a.loop))
        except KeyboardInterrupt:
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
