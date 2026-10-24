"""execution/swing_bot.py (Bot 2): entry window, slots, no-hedging, emergency detection, and one dry-run pass on a fake
MT5 gateway (no terminal is opened)."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import pytest

from execution import swing_bot as bot
from strategy import swing_book as sb

UTC = timezone.utc


def _h1(start, hours):
    t = pd.date_range(start, periods=hours, freq="1h", tz="UTC")
    x = 100 + np.arange(hours) * 0.01
    return pd.DataFrame({"time": t, "open": x, "high": x + 1, "low": x - 1, "close": x + 0.5})


def test_entry_window_counts_from_the_first_bar_of_the_new_bar():
    fri = _h1("2026-10-16 00:00", 21)                    # Friday until 21:00 UTC, then the weekend
    sun = _h1("2026-10-18 22:00", 2)                     # Sunday evening open
    h1 = pd.concat([fri, sun], ignore_index=True)
    start = pd.Timestamp("2026-10-18", tz="UTC")
    ok, _ = bot.entry_window_open(h1, start, datetime(2026, 10, 18, 23, 30, tzinfo=UTC), "D1")
    assert ok                                             # 90 min after the Sunday open
    ok, _ = bot.entry_window_open(h1, start, datetime(2026, 10, 19, 0, 30, tzinfo=UTC), "D1")
    assert not ok                                         # 150 min
    ok, why = bot.entry_window_open(fri, start, datetime(2026, 10, 18, 23, 0, tzinfo=UTC), "D1")
    assert not ok and "no H1 bar" in why


def test_slot_and_hedging_rules():
    n, s = next(c for c in sb.COMPONENTS if c.name == "N_rsi2"), next(c for c in sb.COMPONENTS if c.name == "S_rsi2")
    assert bot.slot_busy(s, [{"magic": n.magic}])                       # NDX trade blocks SPX
    assert not bot.slot_busy(s, [{"magic": sb.COMPONENTS[0].magic}])
    assert bot.opposite_open("XAUUSD", 1, [{"symbol": "XAUUSD", "type": "SELL", "magic": 26_100_123}])   # Bot 1's sell
    assert not bot.opposite_open("XAUUSD", 1, [{"symbol": "XAUUSD", "type": "BUY", "magic": 26_100_123}])
    assert len({c.magic for c in sb.COMPONENTS}) == len(sb.COMPONENTS)
    assert all(not 26_100_000 <= c.magic < 26_200_000 for c in sb.COMPONENTS)   # never in Bot 1's magic range


def test_emergency_recent_reads_bot1_events(tmp_path):
    db = tmp_path / "multi_live.sqlite"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE events(id INTEGER PRIMARY KEY AUTOINCREMENT, ts_utc TEXT, kind TEXT, payload TEXT)")
    now = datetime(2026, 10, 22, 12, 0, tzinfo=UTC)
    c.execute("INSERT INTO events(ts_utc,kind,payload) VALUES(?,?,?)",
              ("2026-10-22T11:50:00+00:00", "close_send", json.dumps({"reason": "time"})))
    c.commit()
    assert not bot.emergency_recent(now, db)
    c.execute("INSERT INTO events(ts_utc,kind,payload) VALUES(?,?,?)",
              ("2026-10-22T11:50:00+00:00", "close_send", json.dumps({"reason": "emergency"})))
    c.commit()
    c.close()
    assert bot.emergency_recent(now, db)
    assert not bot.emergency_recent(datetime(2026, 10, 22, 12, 30, tzinfo=UTC), db)
    assert not bot.emergency_recent(now, tmp_path / "missing.sqlite")


class _Spec:
    def __init__(self, symbol):
        self.symbol, self.digits, self.stops_level_price = symbol, 2, 0.0
        self.volume_min, self.volume_step, self.volume_max = 0.01, 0.01, 100.0
        self.value_per_price_unit_per_lot, self.currency_profit, self.contract_size = 100.0, "USD", 100.0


class _FakeGW:
    def __init__(self, h1, positions=()):
        self._h1, self._pos, self.sent = h1, list(positions), []

    def connect(self): return True
    def shutdown(self): pass
    def raw(self): return self
    def account_info(self): return {"equity": 15000.0, "balance": 15000.0, "trade_mode": 2, "login": 1, "currency": "USD"}
    def get_spec(self, s): return _Spec(s)
    def positions(self, symbol=None): return [p for p in self._pos if symbol in (None, p["symbol"])]
    def get_rates(self, s, tf, n): return self._h1.tail(n).reset_index(drop=True)
    def get_tick(self, s): return {"bid": 100.0, "ask": 100.1, "spread": 0.1, "age_seconds": 1}
    def calc_value_per_unit(self, s, d, px): return 100.0
    def to_utc(self, t): return datetime.fromtimestamp(t, UTC)
    def history_deals_get(self, *a, **k): return []
    def order_send(self, req): self.sent.append(req); raise AssertionError("dry run must not send")


class _News:
    def __init__(self, blocked=()):
        self.blocked = set(blocked)

    def is_blocked(self, symbol, now): return symbol in self.blocked
    def blocking_event(self, symbol, now): return {"event": "Non-Farm Employment Change"} if symbol in self.blocked else None


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    for name in ("DB", "LS", "BOT1_LS", "BOT1_DB", "FLATTEN", "OWN_FLATTEN", "OWN_KILL"):
        monkeypatch.setattr(bot, name, tmp_path / getattr(bot, name).name)
    monkeypatch.setattr(bot, "REPORTS", tmp_path)
    monkeypatch.setattr(bot.safety, "kill_switch_active", lambda: False)
    monkeypatch.setenv("BOT2_LIVE_TRADING", "false")
    monkeypatch.setenv("BOT2_COMPONENTS", "G_pb")
    monkeypatch.setattr(bot, "_prop", lambda *a, **k: None)
    monkeypatch.setattr(bot, "NewsFilter", lambda **k: _News())
    return tmp_path


def test_dry_run_pass_plans_a_trade_once(isolated, monkeypatch):
    h1 = _h1("2026-07-01 00:00", 2577)                    # last H1 bar 2026-10-16 08:00 UTC
    now = datetime(2026, 10, 16, 8, 20, tzinfo=UTC)        # 20 min into the 08:00 H4 bar
    monkeypatch.setattr(sb, "last_signal", lambda done, comp: {"bar": done.time.iloc[-1], "dir": 1, "stop": 99.0,
                                                               "target": 106.0, "atr": 1.0})
    gw = _FakeGW(h1)
    monkeypatch.setattr("mt5.gateway.MT5Gateway", lambda: gw)
    st = bot.run_once(now=now)
    e = st["entries"]["G_pb"]
    assert st["mode"] == "DRY_RUN" and e["decision"] == "dry_run" and gw.sent == []
    assert e["plan"]["sl"] == 99.0 and e["plan"]["tp"] == 106.0
    assert e["plan"]["volume"] == pytest.approx(0.34) and e["plan"]["risk_usd"] <= 37.5    # 0.25 % of $15k, $110 per lot
    st2 = bot.run_once(now=now)                            # same bar: not evaluated again
    assert str(st2["entries"]["G_pb"]).startswith("done")


def test_opposite_position_blocks_and_late_start_skips(isolated, monkeypatch):
    h1 = _h1("2026-07-01 00:00", 2577)
    monkeypatch.setattr(sb, "last_signal", lambda done, comp: {"bar": done.time.iloc[-1], "dir": 1, "stop": 99.0,
                                                               "target": 106.0, "atr": 1.0})
    bot1_sell = {"ticket": 5, "symbol": "XAUUSD", "type": "SELL", "magic": 26_100_001, "volume": 0.01, "price_open": 100.0,
                 "sl": 102.0, "tp": 90.0, "time": 0, "profit": 0.0}
    monkeypatch.setattr("mt5.gateway.MT5Gateway", lambda: _FakeGW(h1, [bot1_sell]))
    e = bot.run_once(now=datetime(2026, 10, 16, 8, 20, tzinfo=UTC))["entries"]["G_pb"]
    assert e["decision"] == "blocked" and "opposite" in e["reason"]
    bot.LS.unlink()
    monkeypatch.setattr("mt5.gateway.MT5Gateway", lambda: _FakeGW(_h1("2026-07-01 00:00", 2579)))
    e = bot.run_once(now=datetime(2026, 10, 16, 10, 5, tzinfo=UTC))["entries"]["G_pb"]   # 08:00 bar opened 2 h ago
    assert e["decision"] == "skip" and "window" in e["reason"]


def test_news_window_retries_inside_the_entry_window(isolated, monkeypatch):
    h1 = _h1("2026-07-01 00:00", 2577)
    monkeypatch.setattr(sb, "last_signal", lambda done, comp: {"bar": done.time.iloc[-1], "dir": 1, "stop": 99.0,
                                                               "target": 106.0, "atr": 1.0})
    monkeypatch.setattr("mt5.gateway.MT5Gateway", lambda: _FakeGW(h1))
    monkeypatch.setattr(bot, "NewsFilter", lambda **k: _News({"XAUUSD"}))
    now = datetime(2026, 10, 16, 8, 20, tzinfo=UTC)
    e = bot.run_once(now=now)["entries"]["G_pb"]
    assert e["decision"] == "retry" and "Non-Farm" in e["reason"]                  # not final: tried again next pass
    monkeypatch.setattr(bot, "NewsFilter", lambda **k: _News())
    assert bot.run_once(now=now)["entries"]["G_pb"]["decision"] == "dry_run"       # news over -> the trade goes


def test_account_cap_counts_bot1_and_hand_trades(isolated, monkeypatch):
    h1 = _h1("2026-07-01 00:00", 2577)
    monkeypatch.setattr(sb, "last_signal", lambda done, comp: {"bar": done.time.iloc[-1], "dir": 1, "stop": 99.0,
                                                               "target": 106.0, "atr": 1.0})
    monkeypatch.setenv("ACCOUNT_RISK_BASE", "15000")
    monkeypatch.setenv("ACCOUNT_MAX_OPEN_RISK", "0.025")                     # $375
    bot1_btc = {"ticket": 6, "symbol": "BTCUSD", "type": "BUY", "magic": 26_100_002, "volume": 0.17, "price_open": 100.0,
                "sl": 80.0, "tp": 160.0, "time": 0, "profit": 0.0}           # $20 x 0.17 x $100 = $340 at risk
    monkeypatch.setattr("mt5.gateway.MT5Gateway", lambda: _FakeGW(h1, [bot1_btc]))
    e = bot.run_once(now=datetime(2026, 10, 16, 8, 20, tzinfo=UTC))["entries"]["G_pb"]
    assert e["decision"] == "blocked" and "account open risk $340" in e["reason"]
