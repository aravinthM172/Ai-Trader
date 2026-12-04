"""
Modern always-on-top desktop widget: live open trades + FundedNext rule alerts from the MT5 terminal on THIS laptop.

READ-ONLY: it only attaches to an MT5 terminal that is already running and calls account_info / positions_get /
history_deals_get / symbol_info / symbol_info_tick / order_calc_profit (a calculator). It never logs in, never starts MT5,
never sends, changes or closes orders. (Owner's OK 2026-11-10.)

    venv\\Scripts\\pythonw.exe tools\\mt5_widget.py          (or double-click start_mt5_widget.bat)
    venv\\Scripts\\pythonw.exe tools\\mt5_widget.py --demo        (made-up FundedNext trades, no MT5)
    venv\\Scripts\\pythonw.exe tools\\mt5_widget.py --demo-ftmo   (made-up FTMO 100k trades, no MT5)

Rules live in state/mt5_widget_rules.json, one section per firm. "firm": "auto" picks the section from the MT5 server
name (contains "FTMO" -> ftmo, otherwise fundednext); set "fundednext" / "ftmo" to force one.

FundedNext (Stellar 2-Step funded account, help centre read 2026-11-10): daily loss 5 % and max loss 10 % of the
INITIAL balance, 3 % open risk at a time, SL on every trade, 30-second quick strike, news window +-5 min (high impact),
200 trades/day, margin guideline 30 %, settlement window 00:00-02:00 server.

FTMO (ftmo.com trading-objectives + FAQ + forbidden-practices re-read 2026-11-28, unchanged for 2-Step). Set "challenge_type" ("2step" / "1step") and "phase"
("challenge" / "verification" / "funded") in the ftmo section:
  2-Step: daily loss 5 % of initial, measured from the balance at 00:00 CE(S)T (floating P/L counts); max loss 10 %
          static (equity never below 90 % of initial); target 10 % (challenge) / 5 % (verification); 4 trading days.
  1-Step: daily loss 3 % (same method); max loss 10 % trailing on end-of-day balance highs (00:00 CE(S)T, only
          rises); target 10 %; consistency: best day <= 50 % of total profit (not a breach, keep trading).
  Both:   no SL required; news (+-2 min order restriction) and holding over weekend / >2 h market breaks are
          restricted on the FUNDED Standard account only (not in challenge / verification, not on Swing);
          2000 positions/day and 200 orders at a time server limits.
initial_balance = null -> taken from the account's first deposit.
The firm's dashboard is the official number; these are live estimates.

Drag to move. Right-click: opacity, sound, always-on-top, quit.
"""
from __future__ import annotations

import ctypes
import json
import math
import random
import subprocess
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
import urllib.request
import webbrowser
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import live_feed  # noqa: E402  (dashboard feed; plain data, no MT5)
POS_FILE = ROOT / "state" / "mt5_widget.json"
RULES_FILE = ROOT / "state" / "mt5_widget_rules.json"
POLL_S = 0.25
DRAW_MS = 120
KEY = "#010203"
NEWS_URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"

FN_DEFAULT = {"initial_balance": None, "daily_loss_pct": 5.0, "max_loss_pct": 10.0, "max_open_risk_pct": 3.0,
              "quick_strike_s": 30, "news_window_min": 5, "news_warn_min": 15, "max_trades_day": 200,
              "margin_warn_pct": 30.0, "same_side_warn": 3}
FTMO_DEFAULT = {"challenge_type": "2step", "phase": "challenge", "swing": False, "initial_balance": None}

C = dict(panel="#14171d", border="#2a2f39", card="#1b1f27", text="#e8eaed", dim="#8b93a1", faint="#5b6270",
         green="#22c55e", red="#ef4444", buy="#3b82f6", sell="#f59e0b", track="#2a2f39", amber="#f5b301",
         red_bg="#3a1618", amber_bg="#33290f", info_bg="#1a2333", blue="#60a5fa")
FONT = "Segoe UI"

try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    pass


def load_rules() -> dict:
    """Per-firm config. An old flat (FundedNext-only) file is migrated in place, keeping its values.
    A file that exists but does not parse is left alone (defaults are used for this run)."""
    try:
        raw = json.loads(RULES_FILE.read_text())
    except FileNotFoundError:
        raw = {}
    except Exception:
        return {"firm": "auto", "sound": True, "fundednext": dict(FN_DEFAULT), "ftmo": dict(FTMO_DEFAULT)}
    if "fundednext" in raw or "ftmo" in raw:
        cfg = raw
        cfg.setdefault("firm", "auto")
        cfg.setdefault("sound", True)
        cfg.setdefault("accounts", {})
        cfg["fundednext"] = {**FN_DEFAULT, **cfg.get("fundednext", {})}
        cfg["ftmo"] = {**FTMO_DEFAULT, **cfg.get("ftmo", {})}
        return cfg
    old = dict(raw)
    cfg = {"firm": "auto", "sound": old.pop("sound", True), "accounts": {}, "fundednext": {**FN_DEFAULT, **old},
           "ftmo": dict(FTMO_DEFAULT)}
    try:
        RULES_FILE.parent.mkdir(exist_ok=True)
        RULES_FILE.write_text(json.dumps(cfg, indent=2))
    except Exception:
        pass
    return cfg


def firm_of(cfg: dict, server: str) -> str:
    f = str(cfg.get("firm", "auto")).lower()
    if f in ("ftmo", "fundednext"):
        return f
    return "ftmo" if "ftmo" in (server or "").lower() else "fundednext"


PRESETS = {                                            # right-click "Rules" menu: key -> (label, firm, type, phase)
    "auto": ("Auto (from server name)", None, None, None),            # default, not shown in the list
    "fundednext": ("FundedNext 15K · Stellar 2-Step", "fundednext", None, None),
    "ftmo-2step-challenge": ("FTMO Swing · Phase 1", "ftmo", "2step", "challenge"),
    "ftmo-2step-verification": ("FTMO Swing · Phase 2", "ftmo", "2step", "verification"),
    "ftmo-2step-funded": ("FTMO Swing · Master", "ftmo", "2step", "funded"),
}                                                      # owner 2026-11-28: FundedNext 15K step 2 + FTMO Swing only
MENU_HINT = {"ftmo-2step-challenge": "   (target 10 %)", "ftmo-2step-verification": "   (target 5 %)",
             "ftmo-2step-funded": "   (no target, no news / weekend rules)"}


def preset_of(cfg: dict, login) -> str:
    acc = cfg.get("accounts") or {}
    k = acc.get(str(login)) or acc.get("default") or "auto"
    return k if k in PRESETS else "auto"


ACCOUNT_TYPES = {"standard": "Standard  (1:100 · news + weekend rules when funded)",
                 "swing": "Swing  (1:30 · no news / weekend rules)"}


def type_of(cfg: dict, login) -> str:
    """FTMO account type: always Swing (the owner buys Swing; the Standard/Swing menu was removed 2026-11-28)."""
    return "swing"


def profile(cfg: dict, server: str, login=None) -> dict:
    """Effective rule set: the preset picked for this login in the menu, else auto from the server name."""
    _, firm, ct, ph = PRESETS[preset_of(cfg, login)]
    if firm == "ftmo" and "fundednext" in (server or "").lower():
        firm = None                                    # a stale "default" FTMO preset never applies to a FundedNext account
    if firm == "ftmo":
        cfg = {**cfg, "firm": "ftmo", "ftmo": {**cfg["ftmo"], "challenge_type": ct, "phase": ph}}
    elif firm == "fundednext":
        cfg = {**cfg, "firm": "fundednext"}
    if firm_of(cfg, server) == "fundednext":
        p = dict(name="FundedNext", day_clock="server", daily_mode="closed_plus_floating", max_loss_mode="static",
                 profit_target_pct=None, min_trading_days=0, consistency_pct=None, sl_required=True,
                 news_mode="fn40", max_open_orders=None, settlement_window=True, weekend_close=False)
        p.update(cfg["fundednext"])
        return p
    c = cfg["ftmo"]
    one = str(c.get("challenge_type", "2step")).lower().startswith("1")
    ph = str(c.get("phase", "challenge")).lower()
    funded, swing = ph == "funded", type_of(cfg, login) == "swing"
    p = dict(name=f"FTMO {'1-Step' if one else '2-Step'} {ph}{' · Swing' if swing else ''}", day_clock="cet", daily_mode="midnight_balance",
             initial_balance=None, daily_loss_pct=3.0 if one else 5.0, max_loss_pct=10.0,
             max_loss_mode="eod_trailing" if one else "static",
             profit_target_pct=None if funded else 5.0 if ph == "verification" else 10.0,
             min_trading_days=0 if (one or funded) else 4, consistency_pct=50.0 if (one and not funded) else None,
             max_open_risk_pct=None, sl_required=False, quick_strike_s=None,
             news_mode="restrict" if (funded and not swing) else "info", news_window_min=2, news_warn_min=15,
             max_trades_day=2000, max_open_orders=200, margin_warn_pct=None, same_side_warn=None,
             settlement_window=False, weekend_close=funded and not swing,
             gap_warn=not funded,
             trade_risk_pct=2.0)                        # own cap (not an FTMO rule): max loss at SL per trade, % of initial                       # gap trading is forbidden always; funded has its own news/weekend block
    p.update({k: v for k, v in c.items() if k not in ("challenge_type", "phase", "swing")})
    return p


def cet_offset(utc_ts: float) -> int:
    """CE(S)T offset in seconds (EU DST: last Sunday of March 01:00 UTC -> last Sunday of October 01:00 UTC)."""
    y = datetime.fromtimestamp(utc_ts, timezone.utc).year

    def last_sun(m):
        d = datetime(y, m, 31, 1, tzinfo=timezone.utc)
        return (d - timedelta(days=(d.weekday() + 1) % 7)).timestamp()
    return 7200 if last_sun(3) <= utc_ts < last_sun(10) else 3600


def cet_now() -> datetime:
    t = time.time()
    return datetime.fromtimestamp(t + cet_offset(t), timezone.utc).replace(tzinfo=None)


# ---------------------------------------------------------------- news (public ForexFactory weekly calendar)
class News:
    def __init__(self) -> None:
        self.events: list[tuple[float, str, str]] = []      # (utc epoch, currency, title), high impact only
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while True:
            try:
                req = urllib.request.Request(NEWS_URL, headers={"User-Agent": "mt5-widget/1.0"})
                with urllib.request.urlopen(req, timeout=15) as r:
                    rows = json.loads(r.read())
                ev = []
                for x in rows:
                    if str(x.get("impact", "")).lower() != "high":
                        continue
                    try:
                        t = datetime.fromisoformat(x["date"]).timestamp()
                    except Exception:
                        continue
                    ev.append((t, str(x.get("country", "")).upper(), str(x.get("title", ""))))
                self.events = sorted(ev)
                time.sleep(1800)
            except Exception:
                time.sleep(300)


def currencies(symbol: str) -> set[str]:
    s = symbol.upper().replace(".", "")
    for k, v in {"XAU": {"USD"}, "XAG": {"USD"}, "BTC": {"USD"}, "ETH": {"USD"}, "NDX": {"USD"}, "SPX": {"USD"},
                 "US30": {"USD"}, "US2000": {"USD"}, "USO": {"USD"}, "UKO": {"USD", "GBP"}, "GER": {"EUR"},
                 "DAX": {"EUR"}, "FRA": {"EUR"}, "EUSTX": {"EUR"}, "UK100": {"GBP"}, "JP225": {"JPY"},
                 "AUS200": {"AUD"}, "HK50": {"CNY"}}.items():
        if s.startswith(k):
            return v
    return {s[:3], s[3:6]} if len(s) >= 6 else {"USD"}


# ---------------------------------------------------------------- data sources
class LocalMT5:
    """Attach (read-only) to the MT5 terminal already running on this PC."""

    def __init__(self, login: int | None = None, not_login: int | None = None, path: str | None = None) -> None:
        import MetaTrader5 as mt5
        self.mt5 = mt5
        self.want, self.skip = login, not_login          # which running terminal this widget follows (two-account setup)
        self.path = path                                 # or: an exact terminal64.exe (most reliable)
        self.ok = False
        self.want_bars = False                          # set when the widget publishes to the website
        self.digits: dict[str, int] = {}
        self.initial: dict[int, float] = {}
        self._proc_t = 0.0
        self._hist_t = 0.0
        self._spec: dict = {}
        self._spec_t = 0.0
        self._bars_t = 0.0
        self._hist: tuple[str, dict] = ("", {})
        self.offset = 0.0                      # server clock - UTC, seconds

    @staticmethod
    def terminal_running() -> bool:
        try:
            out = subprocess.run(["tasklist", "/FI", "IMAGENAME eq terminal64.exe", "/NH"], capture_output=True,
                                 text=True, creationflags=0x08000000).stdout
            return "terminal64.exe" in out.lower()
        except Exception:
            return False

    def _attach(self) -> bool:
        """Attach (read-only) to an already running terminal. With --login / --not-login, try each running
        terminal64.exe by its path (never starts one) and keep the one whose account matches."""
        if self.path:                                    # only if THIS exe is already running; never starts it
            try:
                import psutil
                mine = str(Path(self.path)).lower()
                if not any(((p.info["exe"] or "").lower() == mine) for p in psutil.process_iter(["exe"])):
                    return False
            except Exception:
                return False
            return bool(self.mt5.initialize(path=self.path))
        if self.want is None and self.skip is None:
            return bool(self.mt5.initialize())
        try:
            import psutil
            paths = sorted({p.info["exe"] for p in psutil.process_iter(["name", "exe"])
                            if (p.info["name"] or "").lower() == "terminal64.exe" and p.info["exe"]})
        except Exception:
            return False
        for path in paths:
            if not self.mt5.initialize(path=path):
                continue
            a = self.mt5.account_info()
            if a is not None and (self.want is None or a.login == self.want) and a.login != self.skip:
                return True
            self.mt5.shutdown()
        return False

    def _server_offset(self, symbols: list[str]) -> None:
        for s in symbols + ["EURUSD", "XAUUSD", "BTCUSD"]:
            t = self.mt5.symbol_info_tick(s)
            if t and t.time and abs(time.time() - t.time) < 6 * 3600 and time.time() - t.time > -6 * 3600:
                off = round((t.time - time.time()) / 1800) * 1800
                if abs((t.time - time.time()) - off) < 900:       # fresh tick only
                    self.offset = off
                    return

    def _initial_balance(self, login: int) -> float | None:
        if login in self.initial:
            return self.initial[login]
        deals = self.mt5.history_deals_get(datetime(2000, 1, 1), datetime.now() + timedelta(days=2)) or []
        # non-trade deals (balance / credit / FundedNext's "Initial+Deposit" comes as type 4)
        dep = [d for d in deals if d.type >= 2 and d.profit > 0]
        named = [d for d in dep if "initial" in (d.comment or "").lower()]
        dep = named or dep
        if dep:
            self.initial[login] = float(sorted(dep, key=lambda d: d.time)[0].profit)
            return self.initial[login]
        return None

    def _history(self, clock: str) -> dict:
        """Day stats from the full deal history. clock = "server" (00:00 server time) or "cet" (00:00 CE(S)T).
        Deal times are server-clock epochs; self.offset converts them to real UTC."""
        if time.time() - self._hist_t < 2 and self._hist[0] == clock:
            return self._hist[1]

        def day(ts_srv: float):
            if clock == "cet":
                u = ts_srv - self.offset
                return datetime.fromtimestamp(u + cet_offset(u), timezone.utc).date()
            return datetime.fromtimestamp(ts_srv, timezone.utc).date()

        deals = sorted(self.mt5.history_deals_get(datetime(2000, 1, 1), datetime.now() + timedelta(days=2)) or [],
                       key=lambda d: d.time)
        today = day(time.time() + self.offset)
        bal, eod, day_pnl, tdays, today_sum, n_today = 0.0, {}, {}, set(), 0.0, 0
        for d in deals:
            amt = d.profit + d.swap + d.commission + getattr(d, "fee", 0.0)
            k = day(d.time)
            bal += amt
            eod[k] = bal
            if k == today:
                today_sum += amt
            if d.type in (0, 1):
                day_pnl[k] = day_pnl.get(k, 0.0) + amt
                if d.entry == 0:                                    # DEAL_ENTRY_IN = a position opened
                    tdays.add(k)
                    n_today += k == today
        prior = [v for k, v in eod.items() if k < today]
        out = {"history": live_feed.closed_trades(deals, self.offset), "closed_today": day_pnl.get(today, 0.0), "trades_today": n_today, "today_sum": today_sum,
               "eod_high": max(prior) if prior else None, "trading_days": len(tdays),
               "best_day": max(day_pnl.values()) if day_pnl else 0.0, "total_closed": sum(day_pnl.values())}
        self._hist, self._hist_t = (clock, out), time.time()
        return out

    def _specs(self, symbols: set[str]) -> dict:
        """Contract details for the dashboard calculator (symbol_info only; nothing is added to Market Watch)."""
        if time.time() - self._spec_t < 2 and symbols <= set(self._spec):
            return self._spec
        out = {}
        for s in sorted(symbols | {"XAUUSD", "EURUSD", "BTCUSD", "NDX100", "US100.cash"}):
            i = self.mt5.symbol_info(s)
            if i is None or not i.trade_tick_size:
                continue
            out[s] = {"tick_size": i.trade_tick_size, "tick_value": i.trade_tick_value, "contract": i.trade_contract_size,
                      "vol_min": i.volume_min, "vol_step": i.volume_step, "bid": i.bid, "ask": i.ask, "digits": i.digits}
        self._spec, self._spec_t = out, time.time()
        return out

    def _bars(self, symbols: list[str]) -> dict:
        """Price candles for the dashboard charts (copy_rates_from_pos only; symbols MT5 does not already
        provide are skipped -- nothing is added to Market Watch).  Times are converted to UTC."""
        out: dict = {}
        for s in symbols:
            if len(out) >= live_feed.BAR_SYMBOLS:
                break
            tfs = {}
            for tf in live_feed.TIMEFRAMES:
                r = self.mt5.copy_rates_from_pos(s, getattr(self.mt5, "TIMEFRAME_" + tf), 0, live_feed.BARS)
                if r is None or not len(r):
                    continue
                tfs[tf] = [[int(x["time"] - self.offset), float(x["open"]), float(x["high"]), float(x["low"]),
                            float(x["close"])] for x in r]
            if tfs:
                out[s] = tfs
        return out

    def read(self, clock_for=lambda server, login: "server") -> dict:
        mt5 = self.mt5
        if not self.ok:
            if time.time() - self._proc_t < 2:
                return {"status": "nomt5"}
            self._proc_t = time.time()
            if not self.terminal_running():
                return {"status": "nomt5"}
            self.ok = self._attach()
            if not self.ok:
                return {"status": "nomt5"}
        acct = mt5.account_info()
        if acct is None:
            mt5.shutdown()
            self.ok = False
            return {"status": "nomt5"}
        raw = mt5.positions_get() or []
        self._server_offset([p.symbol for p in raw])
        srv_now = time.time() + self.offset
        pos = []
        for p in raw:
            if p.symbol not in self.digits:
                si = mt5.symbol_info(p.symbol)
                self.digits[p.symbol] = int(si.digits) if si else 2
            to_sl = None
            if p.sl:
                v = mt5.order_calc_profit(p.type, p.symbol, p.volume, p.price_open, p.sl)
                to_sl = float(v) if v is not None else None
            pos.append({"ticket": p.ticket, "symbol": p.symbol, "type": "BUY" if p.type == 0 else "SELL",
                        "volume": p.volume, "price_open": p.price_open, "price_current": p.price_current,
                        "sl": p.sl, "tp": p.tp, "profit": p.profit + p.swap, "digits": self.digits[p.symbol],
                        "swap": p.swap, "time_open": p.time - self.offset,
                        "age_s": max(0.0, srv_now - p.time), "pnl_at_sl": to_sl})
        h = self._history(clock_for(acct.server, acct.login))
        extra = {}
        if self.want_bars and time.time() - self._bars_t >= live_feed.BARS_EVERY_S:
            wanted = ([p["symbol"] for p in pos] + ["XAUUSD", "NDX100", "US100.cash", "BTCUSD"]      # gold, Nasdaq first
                      + [t["symbol"] for t in h["history"][:50]])
            extra["bars"] = self._bars(list(dict.fromkeys(wanted + ["EURUSD"])))
            self._bars_t = time.time()
        return {**extra, "status": "live", "time": time.time(), "currency": acct.currency, "login": acct.login,
                "server": acct.server, "equity": acct.equity, "balance": acct.balance, "margin": acct.margin,
                "initial": self._initial_balance(acct.login), "closed_today": h["closed_today"],
                "trades_today": h["trades_today"], "day_start_balance": acct.balance - h["today_sum"],
                "eod_high": h["eod_high"], "trading_days": h["trading_days"], "best_day": h["best_day"],
                "total_closed": h["total_closed"], "orders": mt5.orders_total() or 0,
                "server_hour": (srv_now % 86400) / 3600, "positions": pos, "history": h["history"],
                "specs": self._specs({p["symbol"] for p in pos} | {t["symbol"] for t in h["history"][:50]})}


class Demo:
    def __init__(self, ftmo: bool = False) -> None:
        self.ftmo = ftmo
        f = 6.0 if ftmo else 1.0                       # bigger lots on the 100k demo
        self.pos = [dict(ticket=1, symbol="XAUUSD", type="BUY", volume=0.10 * f, price_open=4012.30, sl=3961.0, tp=4165.0, k=10 * f, digits=2),
                    dict(ticket=2, symbol="BTCUSD", type="SELL", volume=0.05 * f, price_open=101234.5, sl=103500.0, tp=96000.0, k=0.05 * f, digits=2),
                    dict(ticket=3, symbol="EURUSD", type="BUY", volume=0.50 * f, price_open=1.08420, sl=0.0, tp=1.0920, k=50000 * f, digits=5)]
        self.px = {p["ticket"]: p["price_open"] for p in self.pos}
        self.t0 = time.time()
        self.t = 0

    def read(self, clock_for=None) -> dict:
        self.t += 1
        out = []
        for p in self.pos:
            o = p["price_open"]
            self.px[p["ticket"]] += random.gauss(0, o * 0.00012) + math.sin(self.t / 25) * o * 0.00004
            d = 1 if p["type"] == "BUY" else -1
            cur = self.px[p["ticket"]]
            out.append({**{k: v for k, v in p.items() if k != "k"}, "price_current": cur,
                        "profit": round(d * (cur - o) * p["k"], 2),
                        "pnl_at_sl": (d * (p["sl"] - o) * p["k"]) if p["sl"] else None,
                        "age_s": 3600 if p["ticket"] != 3 else time.time() - self.t0})
        fl = sum(x["profit"] for x in out)
        if self.ftmo:
            return {"status": "live", "time": time.time(), "currency": "USD", "login": "DEMO",
                    "server": "FTMO-Demo (made-up trades)", "equity": 104_200 + fl, "balance": 104_200.0,
                    "margin": 9000.0, "initial": 100_000.0, "closed_today": -800.0, "trades_today": 4,
                    "day_start_balance": 105_000.0, "eod_high": 105_000.0, "trading_days": 3, "best_day": 3100.0,
                    "total_closed": 4200.0, "orders": 1, "server_hour": 14.5, "positions": out}
        return {"status": "live", "time": time.time(), "currency": "USD", "login": "DEMO-FN", "server": "FundedNext-Demo (made-up trades)",
                "equity": 15000 - 310 + fl, "balance": 14690.0, "margin": 1900.0, "initial": 15000.0,
                "closed_today": -310.0, "trades_today": 6, "server_hour": 14.5, "positions": out}


# ---------------------------------------------------------------- rules -> alerts
def evaluate(d: dict, rules: dict, news: list) -> tuple[list[tuple[str, str]], dict]:
    """Return ([(level, text)], meters). level: red / amber / info. meters: key -> (fraction, text, "bad"/"good")."""
    r = rules
    al: list[tuple[str, str]] = []
    pos = d.get("positions") or []
    init = r.get("initial_balance") or d.get("initial") or d.get("balance")
    eq = d.get("equity") or 0.0
    bal = d.get("balance") or 0.0
    floating = sum(p["profit"] for p in pos)
    firm = r.get("name", "")
    m = {}

    # ---- daily loss
    dll = init * r["daily_loss_pct"] / 100
    if r.get("daily_mode") == "midnight_balance":          # FTMO: equity vs (00:00 CE(S)T balance - x % of initial)
        start = d.get("day_start_balance") or bal
        lost, floor_d = max(0.0, start - eq), start - dll
        left = eq - floor_d
    else:                                                   # FundedNext: closed today + floating
        day = d.get("closed_today", 0.0) + floating
        lost, floor_d, left = max(0.0, -day), None, dll + day
    used = lost / dll if dll else 0
    m["daily"] = (used, f"Daily loss  {lost:,.0f} / {dll:,.0f}", "bad")
    tail = f" (equity floor today {floor_d:,.0f})" if floor_d is not None else ""
    if used >= 0.8:
        al.append(("red", f"Daily loss {used:.0%} used — {left:,.0f} left before breach{tail}"))
    elif used >= 0.5:
        al.append(("amber", f"Daily loss {used:.0%} used — {left:,.0f} left today{tail}"))

    # ---- max loss: static floor, or trailing on end-of-day balance highs
    room = init * r["max_loss_pct"] / 100
    trailing = r.get("max_loss_mode") == "eod_trailing"
    base = max(init, d.get("eod_high") or init) if trailing else init
    floor = base - room
    lostm = max(0.0, base - eq)
    mu = lostm / room if room else 0
    m["max"] = (mu, f"Max loss  {lostm:,.0f} / {room:,.0f}", "bad")
    kind = "trailing floor" if trailing else "equity floor"
    if mu >= 0.8:
        al.append(("red", f"Max loss {mu:.0%} used — {kind} {floor:,.0f}"))
    elif mu >= 0.5:
        al.append(("amber", f"Max loss {mu:.0%} used — {kind} {floor:,.0f}"))

    # ---- stop losses / risk at SL
    risk, no_sl, eq_at_sl = 0.0, [], eq - floating
    for p in pos:
        if not p.get("sl"):
            no_sl.append(p["symbol"])
            continue
        at_sl = p.get("pnl_at_sl")
        risk += max(0.0, -(at_sl if at_sl is not None else 0.0), -p["profit"])
        eq_at_sl += at_sl if at_sl is not None else p["profit"]
    for s in no_sl:
        if r.get("sl_required"):
            al.append(("red", f"{s}: NO STOP LOSS — counts as 100 % risk, set SL now"))
        else:
            al.append(("amber", f"{s}: no stop loss — {firm} allows it, but nothing caps this trade's loss"))

    tr = r.get("trade_risk_pct")                            # FTMO: your own per-trade cap, not a firm rule
    if tr and init:
        for p in pos:
            if not p.get("sl"):
                continue
            at_sl = p.get("pnl_at_sl")
            pct = max(0.0, -(at_sl if at_sl is not None else 0.0), -p["profit"]) / init * 100
            if pct > tr:
                al.append(("red", f"{p['symbol']}: risk {pct:.2f} % of account at SL — over your {tr:g} % per-trade cap"))
            elif pct > tr * 0.8:
                al.append(("amber", f"{p['symbol']}: risk {pct:.2f} % at SL — close to your {tr:g} % per-trade cap"))

    lim = r.get("max_open_risk_pct")
    if lim:                                                 # FundedNext: open risk at a time vs INITIAL balance
        rp = risk / init * 100 if init else 0
        m["risk"] = (min(1.5, (100 if no_sl else rp) / lim),
                     f"Open risk  {'NO SL' if no_sl else f'{rp:.2f} %'} / {lim:g} %", "bad")
        if not no_sl and rp > lim:
            al.append(("red", f"Open risk {rp:.2f} % > {lim:g} % — profit of these trades will be removed"))
        elif not no_sl and rp > lim * 0.8:
            al.append(("amber", f"Open risk {rp:.2f} % — close to the {lim:g} % limit"))
    elif pos and not no_sl:                                 # FTMO: what if every SL is hit?
        start = d.get("day_start_balance") or bal
        proj_d = max(0.0, start - eq_at_sl) / dll if dll else 0
        if eq_at_sl < floor:
            al.append(("red", f"If every SL is hit equity = {eq_at_sl:,.0f} — below max-loss floor {floor:,.0f}"))
        elif proj_d >= 1:
            al.append(("red", f"If every SL is hit daily loss = {proj_d:.0%} of limit — that is a breach"))
        elif proj_d >= 0.8:
            al.append(("amber", f"If every SL is hit daily loss = {proj_d:.0%} of limit"))

    # ---- third meter: profit target (challenge) / open risk (FundedNext) / risk at SL (funded FTMO)
    tp = r.get("profit_target_pct")
    target = init * tp / 100 if tp else 0
    if target:
        gain = eq - init
        m["third"] = (max(0.0, gain) / target, f"Target  {max(0, gain):,.0f} / {target:,.0f}", "good")
        if bal - init >= target:
            need = (r.get("min_trading_days") or 0) - (d.get("trading_days") or 0)
            more = f"; still need {need} more trading day{'s' if need != 1 else ''}" if need > 0 else ""
            al.append(("info", "Profit target reached — close all positions" + more))
        elif eq - init >= target:
            al.append(("info", "Equity is over the profit target — it only counts with all positions closed"))
    elif lim:
        m["third"] = m.pop("risk")
    else:
        rp = risk / init * 100 if init else 0
        m["third"] = (1.5 if no_sl else rp / r["daily_loss_pct"],
                      f"Risk at SL  {'NO SL' if no_sl else f'{rp:.2f} %'} / {r['daily_loss_pct']:g} %", "bad")

    # ---- quick strike (FundedNext)
    qs = r.get("quick_strike_s")
    if qs:
        for p in pos:
            if p.get("age_s", 1e9) < qs:
                al.append(("amber", f"{p['symbol']}: hold {qs - p['age_s']:.0f} s more (closing in profit < {qs} s = quick strike)"))

    # ---- news (ForexFactory high impact on the symbols' currencies)
    now = time.time()
    mode = r.get("news_mode")
    win, warn = r["news_window_min"] * 60, r["news_warn_min"] * 60
    syms = {p["symbol"] for p in pos}
    ccys = set().union(*[currencies(s) for s in syms]) if syms else {"USD"}
    for t, ccy, title in news:
        if ccy not in ccys:
            continue
        dt = t - now
        inside, soon = -win <= dt <= win, win < dt <= warn
        if mode == "fn40":
            if inside:
                al.append(("red", f"NEWS WINDOW {ccy} {title} — only 40 % of profit counts (±{r['news_window_min']} min)"))
            elif soon:
                al.append(("amber", f"{ccy} {title} in {dt / 60:.0f} min — news window starts {r['news_window_min']} min before"))
        elif mode == "restrict":
            if inside:
                al.append(("red", f"NEWS {ccy} {title} — FTMO blocks orders ±{r['news_window_min']} min (incl. SL/TP) on {ccy} symbols"))
            elif soon:
                al.append(("amber", f"{ccy} {title} in {dt / 60:.0f} min — don't open/close/modify {ccy} trades ±{r['news_window_min']} min (check FTMO calendar)"))
        elif inside:
            al.append(("info", f"{ccy} {title} now — no FTMO news rule in this phase, but expect spikes/slippage"))
        elif soon and r.get("gap_warn"):
            al.append(("amber", f"{ccy} {title} in {dt / 60:.0f} min — opening trades just before major news = gap trading (forbidden practice)"))

    # ---- activity limits
    nt = d.get("trades_today", 0)
    if nt >= r["max_trades_day"]:
        al.append(("red", f"{nt} trades today — limit {r['max_trades_day']}"))
    elif nt >= r["max_trades_day"] * 0.75:
        al.append(("amber", f"{nt} trades today — limit {r['max_trades_day']}"))
    mo = r.get("max_open_orders")
    n_open = len(pos) + d.get("orders", 0)
    if mo and n_open >= mo * 0.9:
        al.append(("amber", f"{n_open} positions + orders open — server limit {mo} at a time"))

    # ---- margin guideline / one-sided betting / settlement window (FundedNext)
    mw = r.get("margin_warn_pct")
    if mw and eq and d.get("margin", 0) / eq * 100 > mw:
        al.append(("amber", f"Margin use {d['margin'] / eq:.0%} — FundedNext guideline ≤ {mw:g} %"))
    ss = r.get("same_side_warn")
    if ss:
        side = {}
        for p in pos:
            side[(p["symbol"], p["type"])] = side.get((p["symbol"], p["type"]), 0) + 1
        for (s, t), n in side.items():
            if n >= ss:
                al.append(("amber", f"{n} {t} trades on {s} — one-sided betting can trigger the 1 % rule"))
    h = d.get("server_hour")
    if r.get("settlement_window") and h is not None and 0 <= h < 2:
        al.append(("info", "00:00–02:00 server: settlement window — avoid profit-heavy trades now"))

    # ---- FTMO 1-Step consistency (best day <= 50 % of total profit; not a breach)
    cp = r.get("consistency_pct")
    tot = d.get("total_closed") or 0.0
    if cp and tot > 0 and d.get("best_day", 0) > 0:
        share = d["best_day"] / tot * 100
        if share > cp:
            al.append(("info", f"Best day = {share:.0f} % of total profit (max {cp:g} %) — keep trading to pass, not a breach"))

    # ---- FTMO challenge / verification: gap trading = opening trades <= 2 h before a market closes for >= 2 h
    if r.get("gap_warn"):
        c = cet_now()
        if (c.weekday() == 4 and c.hour >= 19) or c.weekday() >= 5:
            al.append(("amber", "Weekend close < 2 h away — don't OPEN new trades now (gap trading is forbidden at FTMO)"))

    # ---- FTMO funded Standard account: no holding through weekend / market breaks > 2 h
    if r.get("weekend_close") and pos:
        c = cet_now()
        if c.weekday() >= 5 or (c.weekday() == 4 and c.hour >= 22):
            al.append(("red", "Weekend break — FTMO Standard account must not hold positions over it, close now"))
        elif c.weekday() == 4 and c.hour >= 18:
            al.append(("amber", "Friday — close all positions before the weekend market break (FTMO Standard account)"))
    return al, m


# ---------------------------------------------------------------- bring MT5 to the front (no orders sent)
def focus_mt5(exe: str = "terminal64.exe") -> bool:
    """Restore + foreground the terminal64.exe main window. Closing the trade stays a manual click in MT5."""
    from ctypes import wintypes
    u32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
    found = []

    def exe_of(hwnd) -> str:
        pid = wintypes.DWORD()
        u32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        h = k32.OpenProcess(0x1000, False, pid.value)          # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ""
        buf, n = ctypes.create_unicode_buffer(520), wintypes.DWORD(520)
        ok = k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n))
        k32.CloseHandle(h)
        return buf.value.lower() if ok else ""

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def cb(hwnd, _):
        if u32.IsWindowVisible(hwnd) and u32.GetWindowTextLengthW(hwnd) and exe_of(hwnd).endswith(exe):
            found.append(hwnd)
            return False
        return True

    u32.EnumWindows(cb, 0)
    if not found:
        return False
    hwnd = found[0]
    if u32.IsIconic(hwnd):
        u32.ShowWindow(hwnd, 9)                                  # SW_RESTORE
    u32.SetForegroundWindow(hwnd)
    return True


# ---------------------------------------------------------------- drawing helpers
def rrect(cv: tk.Canvas, x1, y1, x2, y2, r, **kw):
    r = min(r, (x2 - x1) / 2, (y2 - y1) / 2)
    pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r,
           x1, y1 + r, x1, y1]
    return cv.create_polygon(pts, smooth=True, splinesteps=24, **kw)


def money(x: float) -> str:
    return f"{'+' if x > 0 else '-' if x < 0 else ''}{abs(x):,.2f}"


def price(x: float, d: int) -> str:
    return "—" if not x else f"{x:,.{d}f}"


# ---------------------------------------------------------------- widget
class Widget:
    feed = None                                        # live_feed.LiveFeed, set before __init__ by main
    W = 380

    def __init__(self, source, slot: str = "") -> None:
        self.src = source
        self.slot = slot                               # second widget (other account) keeps its own position file
        self.pos_file = POS_FILE if not slot else POS_FILE.with_name(f"mt5_widget_{slot}.json")
        self.cfg = load_rules()
        self.prof: dict = {}
        self.news = News()
        self.data: dict = {"status": "starting"}
        self.alerts: list = []
        self.meters: dict = {}
        self._seen_red: set[str] = set()
        self.root = tk.Tk()
        self.base_s = self.root.winfo_fpixels("1i") / 96.0
        self.zoom = 1.0
        try:
            self.zoom = min(3.0, max(0.4, float(json.loads(self.pos_file.read_text()).get("zoom", 1.0))))
        except Exception:
            pass
        self.s = self.base_s * self.zoom
        self.alpha, self.topmost = 0.96, True
        r = self.root
        r.overrideredirect(True)
        r.configure(bg=KEY)
        r.attributes("-transparentcolor", KEY)
        r.attributes("-topmost", True)
        r.attributes("-alpha", self.alpha)
        self.cv = tk.Canvas(r, bg=KEY, highlightthickness=0, bd=0)
        self.cv.pack(fill="both", expand=True)
        try:
            g = json.loads(self.pos_file.read_text())
            self.xy = (int(g["x"]), int(g["y"]))
        except Exception:                              # first run: 2nd widget sits to the left of the 1st
            self.xy = (r.winfo_screenwidth() - self.px(self.W + 24) * (2 if slot else 1), self.px(24))
        self._h = 0
        self._sym_font = tkfont.Font(font=self.f(11, "bold"))
        self._resizing = False
        self._buttons: list = []                       # (x1, y1, x2, y2, position) rebuilt every draw
        self.toast: tuple[str, float] = ("", 0.0)

        menu = tk.Menu(r, tearoff=0)
        self.preset_var = tk.StringVar(value="auto")
        rules_menu = tk.Menu(menu, tearoff=0)
        for k, (lbl, *_rest) in PRESETS.items():
            if k == "auto":
                continue
            rules_menu.add_radiobutton(label=lbl + MENU_HINT.get(k, ""), value=k, variable=self.preset_var,
                                       command=lambda k=k: self._set_preset(k))
            if k == "fundednext":
                rules_menu.add_separator()
        self.type_var = tk.StringVar(value="standard")
        menu.add_cascade(label="Rules for this account", menu=rules_menu)
        self.rules_menu = rules_menu
        self._rules_btn: tuple = ()
        self._rules_hover = False
        self._journal_btn: tuple = ()
        self._journal_hover = False
        menu.add_command(label="Open trading dashboard", command=self._open_journal)
        menu.add_separator()
        for a in (1.0, 0.96, 0.85, 0.7):
            menu.add_command(label=f"Opacity {int(a * 100)} %", command=lambda a=a: self._alpha(a))
        menu.add_separator()
        for z in (0.8, 1.0, 1.25, 1.5, 1.75, 2.0):
            menu.add_command(label=f"Size {int(z * 100)} %", command=lambda z=z: self._set_zoom(z))
        menu.add_separator()
        menu.add_command(label="Sound on / off", command=self._toggle_sound)
        menu.add_command(label="Toggle always on top", command=self._toggle_top)
        menu.add_command(label="Quit", command=self._quit)
        self.cv.bind("<ButtonPress-1>", self._press)
        self.cv.bind("<B1-Motion>", self._drag)
        self.cv.bind("<ButtonRelease-1>", self._release)
        def popup(e):
            self.preset_var.set(preset_of(self.cfg, self._login()))
            self.type_var.set(type_of(self.cfg, self._login()))
            menu.tk_popup(e.x_root, e.y_root)
        self.cv.bind("<Button-3>", popup)
        self.cv.bind("<Control-MouseWheel>", lambda e: self._set_zoom(self.zoom * (1.1 if e.delta > 0 else 1 / 1.1)))
        self.cv.bind("<Motion>", self._hover)

        threading.Thread(target=self._poll, daemon=True).start()
        self._draw()

    def px(self, v: float) -> int:
        return int(round(v * self.s))

    def f(self, size: int, weight: str = "normal"):
        return (FONT, max(6, round(size * self.zoom)), weight)

    def _set_zoom(self, z: float):
        self.zoom = min(3.0, max(0.4, z))
        self.s = self.base_s * self.zoom
        self._sym_font = tkfont.Font(font=self.f(11, "bold"))
        self._h = -1                                   # force geometry update on next draw
        self._save()

    def _in_grip(self, x, y) -> bool:
        return x >= self.root.winfo_width() - self.px(22) and y >= self.root.winfo_height() - self.px(22)

    def _hover(self, e):
        self._rules_hover = self._in_rules(e.x, e.y)
        self._journal_hover = self._in_journal(e.x, e.y)
        self.cv.config(cursor="size_nw_se" if self._in_grip(e.x, e.y)
                       else "hand2" if self._rules_hover or self._journal_hover else "")

    def _in_journal(self, x, y) -> bool:
        b = self._journal_btn
        return bool(b) and b[0] <= x <= b[2] and b[1] <= y <= b[3]

    def _open_journal(self):
        url = journal_url()
        if url:
            webbrowser.open(url)
            self.toast = ("Dashboard opened in your browser", time.time() + 4)
        else:
            self.toast = ("Set DASHBOARD_URL in .env.dashboard to open the dashboard", time.time() + 6)

    # ---- interaction
    def _press(self, e):
        self._dx, self._dy, self._moved = e.x, e.y, False
        self._close_hit = self._in_close(e.x, e.y)
        self._resizing = self._in_grip(e.x, e.y)
        self._z0, self._w0 = self.zoom, self.root.winfo_width()

    def _drag(self, e):
        self._moved = True
        if self._resizing:                             # drag bottom-right corner = scale everything
            new_w = max(self.px(1) * 50, self._w0 + (e.x - self._dx))
            self._set_zoom(self._z0 * new_w / max(1, self._w0))
            return
        self.xy = (e.x_root - self._dx, e.y_root - self._dy)
        self.root.geometry(f"+{self.xy[0]}+{self.xy[1]}")

    def _release(self, e):
        if not self._moved and self._close_hit and self._in_close(e.x, e.y):
            return self._quit()
        if not self._moved and not self._resizing and self._in_rules(e.x, e.y):
            return self._open_rules(e)
        if not self._moved and not self._resizing and self._in_journal(e.x, e.y):
            return self._open_journal()
        if not self._moved and not self._resizing:
            for x1, y1, x2, y2, p in self._buttons:
                if x1 <= e.x <= x2 and y1 <= e.y <= y2:
                    return self._close_clicked(p)
        self._save()

    def _close_clicked(self, p: dict):
        """Bring MT5 forward and copy the ticket; the trader closes it there by hand."""
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(str(p["ticket"]))
        except Exception:
            pass
        ok = focus_mt5()
        what = f"#{p['ticket']} {p['symbol']} {p['type']} {p['volume']:g}"
        self.toast = ((f"MT5 opened — close {what} in the Trade tab (double-click it → Close). Ticket copied."
                       if ok else f"MT5 window not found — close {what} in MT5 yourself."), time.time() + 8)

    def _in_rules(self, x, y) -> bool:
        b = self._rules_btn
        return bool(b) and b[0] <= x <= b[2] and b[1] <= y <= b[3]

    def _open_rules(self, e):
        self.preset_var.set(preset_of(self.cfg, self._login()))
        self.type_var.set(type_of(self.cfg, self._login()))
        b = self._rules_btn
        self.rules_menu.tk_popup(self.root.winfo_rootx() + b[0], self.root.winfo_rooty() + b[3] + self.px(2))

    def _in_close(self, x, y) -> bool:
        return self.px(self.W - 34) <= x <= self.px(self.W - 8) and self.px(8) <= y <= self.px(32)

    def _save(self):
        try:
            self.pos_file.parent.mkdir(exist_ok=True)
            self.pos_file.write_text(json.dumps({"x": self.root.winfo_x(), "y": self.root.winfo_y(), "zoom": round(self.zoom, 3)}))
        except Exception:
            pass

    def _alpha(self, a):
        self.alpha = a
        self.root.attributes("-alpha", a)

    def _login(self) -> str:
        """Connected login, or "default" (used for any account without its own choice) when MT5 isn't connected."""
        d = self.data
        return str(d["login"]) if d.get("status") == "live" and d.get("login") is not None else "default"

    def _set_preset(self, key: str):
        login = self._login()
        acc = self.cfg.setdefault("accounts", {})
        if key == "auto" and login != "default":
            acc.pop(login, None)
        else:
            acc[login] = key
        try:
            RULES_FILE.parent.mkdir(exist_ok=True)
            RULES_FILE.write_text(json.dumps(self.cfg, indent=2))
        except Exception:
            pass
        who = "all accounts (MT5 not connected)" if login == "default" else f"account {login}"
        self.toast = (f"Rules for {who}: {PRESETS[key][0]}", time.time() + 5)

    def _set_type(self, kind: str):
        login = self._login()
        self.cfg.setdefault("account_type", {})[login] = kind
        try:
            RULES_FILE.write_text(json.dumps(self.cfg, indent=2))
        except Exception:
            pass
        who = "all accounts (MT5 not connected)" if login == "default" else f"account {login}"
        self.toast = (f"FTMO type for {who}: {ACCOUNT_TYPES[kind].split('(')[0].strip()}", time.time() + 5)

    def _toggle_sound(self):
        self.cfg["sound"] = not self.cfg.get("sound", True)

    def _toggle_top(self):
        self.topmost = not self.topmost
        self.root.attributes("-topmost", self.topmost)

    def _quit(self):
        self._save()
        self.root.destroy()

    # ---- data
    def _poll(self):
        while True:
            t0 = time.time()
            try:
                data = self.src.read(lambda server, login: profile(self.cfg, server, login)["day_clock"])
                if data.get("status") == "live":
                    self.prof = profile(self.cfg, data.get("server", ""), data.get("login"))
                    self.alerts, self.meters = evaluate(data, self.prof, self.news.events)
                    if self.feed:
                        self.feed.offer(live_feed.snapshot(data, self.prof["name"], self.alerts, self.meters))
                        if data.get("bars"):
                            self.feed.offer_bars(data["login"], data["bars"])
                else:
                    self.alerts, self.meters = [], {}
                self.data = data
            except Exception as e:
                self.data = {"status": "error", "msg": f"{type(e).__name__}: {e}"[:80]}
            time.sleep(max(0.05, POLL_S - (time.time() - t0)))

    def _beep(self):
        reds = {t.split("—")[0] for lv, t in self.alerts if lv == "red"}
        new = reds - self._seen_red
        self._seen_red = reds
        if new and self.cfg.get("sound", True):
            try:
                import winsound
                winsound.MessageBeep(winsound.MB_ICONHAND)
            except Exception:
                pass

    # ---- render
    def _draw(self):
        cv, P, d = self.cv, self.px, self.data
        cv.delete("all")
        W = P(self.W)
        st = d.get("status")
        pos = sorted(d.get("positions") or [], key=lambda p: p["ticket"]) if st == "live" else []
        alerts = list(self.alerts)
        if self.toast[0] and time.time() < self.toast[1]:
            alerts.insert(0, ("info", self.toast[0]))
        self._buttons = []
        self._beep()
        card_h, gap, al_h = P(78), P(8), P(26)
        meters_h = P(64) if st == "live" else 0
        af = tkfont.Font(font=self.f(8, "bold"))
        lines = [max(1, math.ceil(af.measure(t) / max(1, W - P(56)))) for _, t in alerts]
        heights = [al_h + (n - 1) * af.metrics("linespace") for n in lines]
        alerts_h = (sum(h + P(4) for h in heights) + P(4)) if alerts else 0
        top = P(100)
        n_cards = max(1, len(pos))
        H = top + meters_h + alerts_h + n_cards * (card_h + gap) + P(56)

        red = any(lv == "red" for lv, _ in alerts)
        flash = red and int(time.time() * 2) % 2 == 0
        rrect(cv, 1, 1, W - 1, H - 1, P(16), fill=C["panel"], outline=C["red"] if flash else C["border"],
              width=P(2) if red else 1)

        age = time.time() - d["time"] if d.get("time") else None
        live = st == "live" and age is not None and age < 3
        dot = C["green"] if live else C["amber"] if st == "live" else C["red"]
        cv.create_oval(P(16), P(17), P(24), P(25), fill=dot, outline="")
        # rules selector pill (click -> pick the rule set for this account)
        key = preset_of(self.cfg, self._login())
        pill = (PRESETS[key][0] if key != "auto" else
                f"Auto · {self.prof['name']}" if st == "live" and self.prof else "Auto rules")
        pill += "  ▾"
        pf = tkfont.Font(font=self.f(8, "bold"))
        px1, py1 = P(32), P(9)
        px2, py2 = min(W - P(48), px1 + pf.measure(pill) + P(20)), P(33)
        hot = self._rules_hover
        rrect(cv, px1, py1, px2, py2, P(11), fill="#2a3242" if hot else "#222833",
              outline=C["blue"] if (key != "auto" or hot) else C["border"])
        cv.create_text(px1 + P(10), P(21), text=pill, anchor="w", fill=C["text"], font=self.f(8, "bold"),
                       width=px2 - px1 - P(14))
        self._rules_btn = (px1, py1, px2, py2)
        label = (f"{d.get('login')} · {d.get('server')}" if st == "live" else
                 "MT5 not open" if st == "nomt5" else
                 d.get("msg", "connecting…") if st == "error" else "connecting…")
        lx = px2 + P(8)
        lf, room = tkfont.Font(font=self.f(9)), W - lx - P(40)
        while lf.measure(label) > room and len(label) > 2:     # keep clear of the close button
            label = label[:-2].rstrip() + "…"
        if room > P(12):
            cv.create_text(lx, P(21), text=label, anchor="w", fill=C["dim"], font=self.f(9))
        cv.create_text(W - P(21), P(20), text="✕", fill=C["faint"], font=self.f(10))

        if st == "live":
            fl = sum(p["profit"] for p in pos)
            col = C["green"] if fl > 0 else C["red"] if fl < 0 else C["text"]
            cv.create_text(P(16), P(56), text=money(fl), anchor="w", fill=col, font=self.f(22, "bold"))
            cv.create_text(W - P(16), P(48), text=f"Equity  {d['equity']:,.2f}", anchor="e", fill=C["text"], font=self.f(10, "bold"))
            cv.create_text(W - P(16), P(67), text=f"Balance  {d['balance']:,.2f} {d.get('currency', '')}", anchor="e",
                           fill=C["dim"], font=self.f(9))
            today = d.get("closed_today", 0.0)
            sub = f"{len(pos)} open · closed today {money(today)} · {d.get('trades_today', 0)} trades"
            mtd = self.prof.get("min_trading_days")
            if mtd:
                sub += f" · days {min(d.get('trading_days', 0), mtd)}/{mtd}"
            cv.create_text(P(17), P(84), text=sub,
                           anchor="w", fill=C["faint"], font=self.f(8))

        y = top
        if st == "live":                                   # rule meters
            for i, key in enumerate(("daily", "max", "third")):
                frac, txt, kind = self.meters.get(key, (0, "", "bad"))
                cx1 = P(12) + i * (W - P(24)) // 3 + (P(4) if i else 0)
                cx2 = P(12) + (i + 1) * (W - P(24)) // 3 - (P(4) if i < 2 else 0)
                rrect(cv, cx1, y, cx2, y + P(54), P(10), fill=C["card"], outline="")
                name, _, val = txt.partition("  ")
                if kind == "good":                     # profit target: blue while filling, green when reached
                    colr = C["green"] if frac >= 1 else C["blue"]
                else:
                    colr = C["red"] if frac >= 0.8 else C["amber"] if frac >= 0.5 else C["green"]
                cv.create_text(cx1 + P(10), y + P(14), text=name, anchor="w", fill=C["faint"], font=self.f(8))
                cv.create_text(cx1 + P(10), y + P(31), text=val, anchor="w", fill=C["text"], font=self.f(9, "bold"))
                cv.create_line(cx1 + P(10), y + P(45), cx2 - P(10), y + P(45), fill=C["track"], width=P(4), capstyle="round")
                fx = cx1 + P(10) + min(1.0, frac) * (cx2 - cx1 - P(20))
                if frac > 0.005:
                    cv.create_line(cx1 + P(10), y + P(45), fx, y + P(45), fill=colr, width=P(4), capstyle="round")
            y += meters_h

        for (lv, txt), ah in zip(alerts, heights):         # alerts
            bg = C["red_bg"] if lv == "red" else C["amber_bg"] if lv == "amber" else C["info_bg"]
            fg = C["red"] if lv == "red" else C["amber"] if lv == "amber" else C["blue"]
            rrect(cv, P(12), y, W - P(12), y + ah, P(8), fill=bg, outline="")
            cv.create_text(P(22), y + ah // 2, text="●", fill=fg, font=self.f(8))
            cv.create_text(P(34), y + ah // 2, text=txt, anchor="w", fill=fg, font=self.f(8, "bold"),
                           width=W - P(56))
            y += ah + P(4)
        if alerts:
            y += P(4)

        if not pos:
            rrect(cv, P(12), y, W - P(12), y + card_h, P(12), fill=C["card"], outline="")
            msg = ("No open trades" if st == "live" else
                   "Open MetaTrader 5 and log in —\nthe widget connects by itself" if st == "nomt5" else "…")
            cv.create_text(W // 2, y + card_h // 2, text=msg, fill=C["dim"], font=self.f(10), justify="center")
        for p in pos:
            self._card(p, y, card_h, W)
            y += card_h + gap

        foot = (f"updated {age:.1f}s ago" if age is not None else "") + ("   ·   DEMO" if str(d.get("login", "")).startswith("DEMO") else "")
        ff = tkfont.Font(font=self.f(8))
        if self.feed and self.feed.note:
            foot += f"   ·   {self.feed.note}"
        right = "read-only · rule estimates"
        if ff.measure(foot) + ff.measure(right) + P(52) > W:       # too narrow: shorten instead of overlapping
            right = "read-only"
            if ff.measure(foot) + ff.measure(right) + P(52) > W:
                foot = foot.replace("   ·   DEMO", " · DEMO")
        jy = H - P(50)                                 # "Open journal" button above the footer line
        rrect(cv, P(12), jy, W - P(12), jy + P(24), P(10), fill="#2a3242" if self._journal_hover else "#222833",
              outline=C["blue"] if self._journal_hover else C["border"])
        cv.create_text(W // 2, jy + P(12), text="Open dashboard  ↗", fill=C["text"], font=self.f(8, "bold"))
        self._journal_btn = (P(12), jy, W - P(12), jy + P(24))
        cv.create_text(P(16), H - P(14), text=foot, anchor="w", fill=C["faint"], font=self.f(8))
        cv.create_text(W - P(26), H - P(14), text=right, anchor="e", fill=C["faint"], font=self.f(8))
        for k in (6, 10, 14):                          # resize grip
            cv.create_line(W - P(k), H - P(4), W - P(4), H - P(k), fill=C["faint"], width=max(1, P(1)))

        if H != self._h:
            self._h = H
            self.root.geometry(f"{W}x{H}+{self.xy[0]}+{self.xy[1]}")
        self.root.after(DRAW_MS, self._draw)

    def _card(self, p: dict, y: int, h: int, W: int):
        cv, P = self.cv, self.px
        x1, x2 = P(12), W - P(12)
        rrect(cv, x1, y, x2, y + h, P(12), fill=C["card"], outline=C["red"] if not p.get("sl") else "")
        buy = p["type"] == "BUY"
        dg = p["digits"]
        cv.create_text(x1 + P(12), y + P(18), text=p["symbol"], anchor="w", fill=C["text"], font=self.f(11, "bold"))
        sx = x1 + P(12) + self._sym_font.measure(p["symbol"]) + P(8)
        rrect(cv, sx, y + P(9), sx + P(40), y + P(27), P(9), fill=C["buy"] if buy else C["sell"], outline="")
        cv.create_text(sx + P(20), y + P(18), text=p["type"], fill="#0b0d10", font=self.f(8, "bold"))
        cv.create_text(sx + P(48), y + P(18), text=f"{p['volume']:g} lot", anchor="w", fill=C["dim"], font=self.f(9))
        pr = p["profit"]
        bx = x2 - P(12)                                # "Close" pill -> brings MT5 forward
        rrect(cv, bx - P(46), y + P(9), bx, y + P(27), P(9), fill="#2b2f38", outline=C["border"])
        cv.create_text(bx - P(23), y + P(18), text="Close", fill=C["text"], font=self.f(8, "bold"))
        self._buttons.append((bx - P(46), y + P(9), bx, y + P(27), p))
        cv.create_text(bx - P(54), y + P(18), text=money(pr), anchor="e",
                       fill=C["green"] if pr > 0 else C["red"] if pr < 0 else C["text"], font=self.f(12, "bold"))
        cv.create_text(x1 + P(12), y + P(40), text=f"{price(p['price_open'], dg)}  →  {price(p['price_current'], dg)}",
                       anchor="w", fill=C["dim"], font=self.f(9))
        bx1, bx2, by = x1 + P(12), x2 - P(12), y + P(60)
        mid = (bx1 + bx2) / 2
        cv.create_line(bx1, by, bx2, by, fill=C["track"], width=P(4), capstyle="round")
        cur, o, sl, tp = p["price_current"], p["price_open"], p["sl"], p["tp"]
        dsign = 1 if buy else -1
        move = (cur - o) * dsign
        if move >= 0 and tp:
            frac = min(1.0, move / max(1e-12, abs(tp - o)))
            cv.create_line(mid, by, mid + frac * (bx2 - mid), by, fill=C["green"], width=P(4), capstyle="round")
            tag = f"{frac * 100:.0f}% to TP"
        elif move < 0 and sl:
            frac = min(1.0, -move / max(1e-12, abs(o - sl)))
            cv.create_line(mid, by, mid - frac * (mid - bx1), by, fill=C["red"], width=P(4), capstyle="round")
            tag = f"{frac * 100:.0f}% to SL"
        else:
            tag = "no TP" if move >= 0 else "no SL"
        cv.create_line(mid, by - P(5), mid, by + P(5), fill=C["dim"], width=P(2))
        cv.create_text(bx1, by + P(11), text=f"SL {price(sl, dg)}", anchor="w",      # SL / TP values live on the bar row,
                       fill=C["red"] if not sl else C["dim"], font=self.f(8, "bold" if not sl else "normal"))   # so they
        cv.create_text(bx2, by + P(11), text=f"TP {price(tp, dg)}", anchor="e", fill=C["dim"], font=self.f(8))  # never hit the prices
        cv.create_text(mid, by + P(11), text=tag, fill=C["faint"], font=self.f(7))

    def run(self):
        self.root.mainloop()


def journal_url(root: Path = ROOT) -> str:
    """The trading journal page: DASHBOARD_URL from .env.dashboard / .env (only that line is used) + /journal."""
    for name in (".env.dashboard", ".env"):
        try:
            lines = (root / name).read_text(encoding="utf-8-sig").splitlines()
        except Exception:
            continue
        for line in lines:
            key, _, value = line.partition("=")
            url = value.strip().strip("\"'").rstrip("/")
            if key.strip() == "DASHBOARD_URL" and url.startswith(("https://", "http://")):
                return url + "/journal"
    return ""


if __name__ == "__main__":
    def arg(name: str):
        return int(sys.argv[sys.argv.index(name) + 1]) if name in sys.argv else None

    publish = "--publish" in sys.argv                 # also send the live account to the web dashboard
    if "--demo-ftmo" in sys.argv:
        Widget(Demo(ftmo=True), slot="demo2").run()   # made-up trades are never saved or sent
    elif "--demo" in sys.argv:
        Widget(Demo()).run()
    else:                                       # --login N follows terminal N; --not-login N follows the other one
        want, skip = arg("--login"), arg("--not-login")
        tpath = sys.argv[sys.argv.index("--terminal") + 1] if "--terminal" in sys.argv else None
        name = sys.argv[sys.argv.index("--name") + 1] if "--name" in sys.argv else ""
        slot = name or (f"{want}" if want else "other" if skip else "")
        Widget.feed = live_feed.LiveFeed(slot, publish)
        source = LocalMT5(want, skip, tpath)
        source.want_bars = publish                # price candles only for the website's charts
        Widget(source, slot=slot).run()
