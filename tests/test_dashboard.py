import base64
import gzip
import http.client
import json
import threading
import time
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer

import numpy as np
import pandas as pd
import pytest

from dashboard import cloud_app as ca
from dashboard import data as dd


def _df(trend, n=400):
    c = 100 + np.cumsum(np.full(n, trend) + np.random.default_rng(0).normal(0, 0.05, n))
    return pd.DataFrame({"time": pd.date_range("2026-01-01", periods=n, freq="h", tz="UTC"),
                         "open": c, "high": c + 0.3, "low": c - 0.3, "close": c})


def test_readiness_buy_in_uptrend_sell_in_downtrend():
    up, dn = dd.signal_readiness(_df(+0.2)), dd.signal_readiness(_df(-0.2))
    assert up["decision"] == "BUY" and up["missing"] == [] and up["plan"]["sl"] < up["plan"]["entry"] < up["plan"]["tp"]
    assert dn["decision"] == "SELL" and dn["plan"]["tp"] < dn["plan"]["entry"] < dn["plan"]["sl"]


def test_readiness_matches_live_signal_module():
    from strategy import btc_h1_signal
    for trend in (+0.2, -0.2, 0.0):
        df = _df(trend)
        assert dd.signal_readiness(df)["decision"] == btc_h1_signal.generate("X", df).decision


def test_entry_window():
    assert dd.next_entry_window(datetime(2026, 10, 5, 10, 5, tzinfo=timezone.utc))["open_now"]
    w = dd.next_entry_window(datetime(2026, 10, 5, 10, 30, tzinfo=timezone.utc))
    assert not w["open_now"] and w["in_min"] == 30.0


def test_equity_curve():
    closed = [{"closed_utc": "2026-10-06T10:00:00+00:00", "pnl_usd": 50},
              {"closed_utc": "2026-10-05T10:00:00+00:00", "pnl_usd": -20}]
    assert [p["value"] for p in dd.equity_curve(closed, start_balance=5000)] == [4980, 5030]


def test_cloud_auth_helpers():
    assert ca.bearer_ok("Bearer s3cret", "s3cret") and not ca.bearer_ok("Bearer nope", "s3cret")
    assert not ca.bearer_ok("Bearer x", "")                       # no token configured -> always reject
    good = "Basic " + base64.b64encode(b"me:pw").decode()
    assert ca.basic_ok(good, "me", "pw") and not ca.basic_ok(good, "me", "other")
    assert not ca.basic_ok(good, "", "")                          # no credentials configured -> reject


FN = {"name": "FundedNext Stellar 2-Step", "targets": [0.08, 0.05], "min_days": [5, 5], "daily_loss": 0.05, "max_loss": 0.10,
      "daily_base": "initial", "day_reset_utc_hour": 21, "inactivity_days": 30, "count_opens": True}


def _rules(**over):
    base = dict(challenge={"result": "in_progress", "phase": 1, "target_usd": 5400.0, "phase_start_balance": 5000.0,
                           "profit_pct": 1.0, "trading_days": ["a", "b", "c", "d", "e"], "daily_loss_pct": 0.5,
                           "daily_headroom_usd": 225.0, "total_headroom_usd": 550.0},
                account={"equity": 5050.0, "type": "demo", "algo_terminal": True, "algo_account": True},
                multi_status={"risk_per_trade": 0.005, "symbols": ["BTCUSD.vx", "XAUUSD.vx", "DAX40.vx"]},
                trades=[{"ticket": 1, "status": "OPEN", "risk_usd": 25.0, "grp": "Crypto", "opened_utc": "2026-10-06T10:00:00+00:00"}],
                processes={"live_multi": True, "watchdog": True, "mt5": True, "btc_live": False},
                kill_switch=None, edge=None, news_events=[], now=datetime(2026, 10, 6, 12, tzinfo=timezone.utc),
                firm=FN)
    base.update(over)
    return {r["rule"]: r["status"] for r in dd.rules_check(**base)}


def test_rules_healthy_state_has_no_failures():
    st = _rules()
    assert "fail" not in st.values()
    assert st["Daily loss (day starts 21:00 UTC)"] == "pass" and st["Minimum trading days (a day counts when a trade is opened)"] == "pass" and st["Max open positions"] == "pass"


def test_rules_flag_breaches():
    ch = {"result": "in_progress", "phase": 1, "target_usd": 5400.0, "phase_start_balance": 5000.0, "profit_pct": -5.2,
          "trading_days": [], "daily_loss_pct": 5.2, "daily_headroom_usd": -10, "total_headroom_usd": 240}
    st = _rules(challenge=ch, account={"equity": 4740.0, "type": "demo", "algo_terminal": False, "algo_account": True},
                processes={"live_multi": True, "watchdog": False, "mt5": True, "btc_live": True})
    assert st["Daily loss (day starts 21:00 UTC)"] == "fail" and st["Algo trading enabled"] == "fail"
    assert st["BTC-only bot NOT on the same account"] == "fail" and st["Watchdog running"] == "fail"
    assert st["Max loss (static from start)"] == "pass"          # 5.2 % < 7 % warn line


def test_rules_news_window_and_position_caps():
    trades = [{"ticket": k, "status": "OPEN", "risk_usd": 25.0, "grp": "Metals", "opened_utc": "2026-10-07T18:02:00+00:00"}
              for k in range(7)]
    st = _rules(trades=trades, news_events=[{"time_utc": "2026-10-07T18:00:00+00:00", "event": "FOMC"}])
    assert st["Max open positions"] == "fail" and st["Positions per market group"] == "fail"
    assert st["News window (funded only: trades within 5 min of high-impact news)"] == "info"   # evaluation phase


def test_publisher_execute_stop_and_start(tmp_path):
    from dashboard import publisher as pb
    kill, flat, b2f = tmp_path / "K", tmp_path / "F", tmp_path / "B2F"
    st, msg = pb.execute_command({"action": "stop"}, kill=kill, flatten=flat, running=lambda: True, bot2_flatten=b2f)
    assert st == "done" and kill.exists() and "website emergency stop" in kill.read_text() and flat.exists()
    assert b2f.exists()                          # the emergency stop closes Bot 2's trades too
    started = []
    st, msg = pb.execute_command({"action": "start"}, kill=kill, flatten=flat, running=lambda: False,
                                 start_task=lambda: started.append(1))
    assert st == "done" and not kill.exists() and started == [1]


def test_publisher_start_refuses_to_override_safety_stop_without_force(tmp_path):
    from dashboard import publisher as pb
    kill = tmp_path / "K"
    kill.write_text("2026-10-06  prop controls: equity 8.6% below initial")
    st, _ = pb.execute_command({"action": "start"}, kill=kill, flatten=tmp_path / "F", running=lambda: True)
    assert st == "refused" and kill.exists()
    st, _ = pb.execute_command({"action": "start", "force": True}, kill=kill, flatten=tmp_path / "F", running=lambda: True)
    assert st == "done" and not kill.exists()


def test_order_blocks_pair_group_and_trend_filter():
    pos = [{"symbol": "BTCUSD", "type": "SELL"}]
    groups = {"BTCUSD": "Crypto", "ETHUSD": "Crypto", "NDX100": "Indices"}
    kw = dict(open_positions=pos, groups=groups)
    assert dd.order_blocks("BTCUSD", "SELL", max_per_group=2, regime=None, **kw) == ["SELL already open (one per pair)"]
    assert dd.order_blocks("ETHUSD", "SELL", max_per_group=2, regime=None, **kw) == []
    assert dd.order_blocks("ETHUSD", "SELL", max_per_group=1, regime=None, **kw) == \
        ["group limit: BTCUSD already open in Crypto (max 1)"]
    up = {"only": "BUY", "why": "daily close 31000 above EMA200 28000"}
    assert dd.order_blocks("NDX100", "SELL", max_per_group=1, regime=up, **kw) == \
        ["trend filter: buys only (daily close 31000 above EMA200 28000)"]
    assert dd.order_blocks("NDX100", "BUY", max_per_group=1, regime=up, **kw) == []
    assert dd.order_blocks("NDX100", "HOLD", max_per_group=1, regime=up, **kw) == []
    assert dd.order_blocks("NDX100", "BUY", max_per_group=1, regime={"only": None, "why": "no daily bars"}, **kw) == \
        ["trend filter: no daily bars"]


def test_add_blocks_uses_group_cap_from_env(monkeypatch):
    monkeypatch.setenv("MULTI_MAX_PER_GROUP", "1")
    mkt = {"symbols": {"BTCUSD": {"group": "Crypto", "readiness": {"decision": "SELL"}},
                       "ETHUSD": {"group": "Crypto", "readiness": {"decision": "SELL"}, "forming": {"decision": "SELL"}}}}
    dd.add_blocks(mkt, [{"symbol": "BTCUSD", "type": "SELL"}])
    assert mkt["symbols"]["ETHUSD"]["blocks"] == ["group limit: BTCUSD already open in Crypto (max 1)"]
    assert mkt["symbols"]["ETHUSD"]["blocks_forming"] == mkt["symbols"]["ETHUSD"]["blocks"]
    assert mkt["symbols"]["BTCUSD"]["blocks"] == ["SELL already open (one per pair)"]

def test_publisher_pause_keeps_trades(tmp_path):
    from dashboard import publisher as pb
    kill, flat = tmp_path / "K", tmp_path / "F"
    st, _ = pb.execute_command({"action": "pause"}, kill=kill, flatten=flat, running=lambda: True)
    assert st == "done" and "website pause" in kill.read_text() and not flat.exists()
    st, _ = pb.execute_command({"action": "start"}, kill=kill, flatten=flat, running=lambda: True)
    assert st == "done" and not kill.exists()                                              # pause is not protective


def test_publisher_bot1_pause_stop_start_are_bot1_only(tmp_path):
    from dashboard import publisher as pb
    kill, b1k, b1f = tmp_path / "K", tmp_path / "B1K", tmp_path / "B1F"
    # pause: only Bot 1's kill file, no flatten, shared kill untouched
    st, _ = pb.execute_command({"action": "bot1_pause"}, kill=kill, bot1_kill=b1k, bot1_flatten=b1f)
    assert st == "done" and "website pause (Bot 1)" in b1k.read_text() and not b1f.exists() and not kill.exists()
    # stop: Bot 1 kill + flatten, shared kill still untouched
    st, _ = pb.execute_command({"action": "bot1_stop"}, kill=kill, bot1_kill=b1k, bot1_flatten=b1f)
    assert st == "done" and b1k.exists() and b1f.exists() and not kill.exists()
    # start: clears Bot 1's files, starts the trader if down; shared kill left alone
    started = []
    st, msg = pb.execute_command({"action": "bot1_start"}, kill=kill, bot1_kill=b1k, bot1_flatten=b1f,
                                 running=lambda: False, start_task=lambda: started.append(1))
    assert st == "done" and not b1k.exists() and not b1f.exists() and started == [1]


class _Acct:
    def __init__(self, login, server, balance=5000.0, trade_mode=0):
        self.login, self.server, self.balance, self.currency, self.trade_mode = login, server, balance, "USD", trade_mode


class _Pos:
    def __init__(self, magic):
        self.magic = magic


class FakeMT5:
    def __init__(self, login=111, server="Old-Srv", positions=(), good_password="pw", close_after=None, new_mode=0):
        self.acct, self.positions, self.good, self.logins = _Acct(login, server), list(positions), good_password, []
        self.new_mode = new_mode                            # trade_mode of accounts logged in to with a password
        self.close_after = close_after                      # positions_get calls until the bot's trades are closed

    def initialize(self):
        return True

    def last_error(self):
        return (-6, "Authorization failed")

    def account_info(self):
        return self.acct

    def positions_get(self):
        if self.close_after is not None:
            self.close_after -= 1
            if self.close_after < 0:
                self.positions = []
        return tuple(self.positions)

    def login(self, login, password="", server="", timeout=0):
        self.logins.append((login, password, server))
        if password and password != self.good:
            return False
        self.acct = _Acct(login, server, balance=15000.0, trade_mode=self.new_mode if password else 0)
        return True


def _switch(fake, tmp_path, **cmd):
    from dashboard import account_switch as sw
    calls = []
    st, msg = sw.switch_account({"login": "222", "server": "New-Srv", "password": "pw", "account_type": "demo",
                                 "account_size": "15000", "phase": "1", **cmd},
                                mt5=fake, magics={7}, state=tmp_path, env=tmp_path / ".env", sleep=lambda s: None,
                                stop=lambda: calls.append("stop"), start=lambda: calls.append("start"))
    return st, msg, calls


def test_account_switch_logs_in_archives_state_and_stays_paused(tmp_path):
    for f in ("multi_live.sqlite", "multi_live_state.json", "challenge_state.json", "watchdog_state.json"):
        (tmp_path / f).write_text("old")
    fake = FakeMT5(positions=[_Pos(99)])                     # a manual trade (other magic) does not block
    st, msg, calls = _switch(fake, tmp_path)
    assert st == "done" and "Now on 222" in msg and "press Start" in msg
    assert fake.logins == [(222, "pw", "New-Srv")] and calls == ["stop", "start"]
    arch = [d for d in tmp_path.iterdir() if d.name.startswith("archive_111_")]
    assert len(arch) == 1 and (arch[0] / "multi_live.sqlite").read_text() == "old"
    assert not (tmp_path / "multi_live.sqlite").exists()
    assert "account switch" in (tmp_path / "KILL_SWITCH").read_text()
    saved = json.loads((tmp_path / "account.json").read_text())
    assert saved == {"login": 222, "server": "New-Srv", "switched_utc": saved["switched_utc"], "account_size": 15000, "phase": 1}
    assert "pw" not in (tmp_path / "account.json").read_text()


def test_account_switch_refuses_while_bot_has_trades(tmp_path):
    fake = FakeMT5(positions=[_Pos(7)])
    st, msg, calls = _switch(fake, tmp_path)
    assert st == "refused" and fake.logins == [] and calls == [] and not (tmp_path / "KILL_SWITCH").exists()


def test_account_switch_close_first_flattens_then_switches(tmp_path):
    fake = FakeMT5(positions=[_Pos(7)], close_after=2)
    st, msg, calls = _switch(fake, tmp_path, close_first=True)
    assert st == "done" and calls == ["stop", "start"] and not (tmp_path / "EMERGENCY_FLATTEN").exists()


def test_account_switch_bad_password_goes_back_to_old_account(tmp_path):
    (tmp_path / "multi_live.sqlite").write_text("old")
    fake = FakeMT5(good_password="right")
    st, msg, calls = _switch(fake, tmp_path, password="wrong")
    assert st == "failed" and "Still on 111" in msg and "wrong" not in msg
    assert fake.logins[-1] == (111, "", "Old-Srv") and fake.acct.login == 111
    assert (tmp_path / "multi_live.sqlite").read_text() == "old" and calls == ["stop", "start"]
    assert (tmp_path / "KILL_SWITCH").exists()


def test_account_switch_validates_and_skips_same_account(tmp_path):
    from dashboard import account_switch as sw
    assert sw.validate({"login": "abc", "server": "S", "password": "p"})[3]
    assert sw.validate({"login": "123", "server": "", "password": "p"})[3]
    st, msg, calls = _switch(FakeMT5(login=222, server="New-Srv"), tmp_path)
    assert st == "done" and "Already" in msg and calls == []


def test_account_switch_sets_live_account_mode_and_keeps_other_env_lines(tmp_path):
    env = tmp_path / ".env"
    env.write_text("LIVE_TRADING=true\n# LIVE_ACCOUNT_MODE=demo  (comment stays)\nLIVE_ACCOUNT_MODE=demo\nX=1\n")
    st, msg, _ = _switch(FakeMT5(new_mode=2), tmp_path, account_type="real")
    assert st == "done" and "REAL" in msg
    assert env.read_text().splitlines() == ["LIVE_TRADING=true", "# LIVE_ACCOUNT_MODE=demo  (comment stays)",
                                            "LIVE_ACCOUNT_MODE=real", "X=1"]


def test_account_switch_type_mismatch_is_undone(tmp_path):
    env = tmp_path / ".env"
    env.write_text("LIVE_ACCOUNT_MODE=demo\n")
    (tmp_path / "multi_live.sqlite").write_text("old")
    fake = FakeMT5(new_mode=0)                                # MT5 says DEMO
    st, msg, calls = _switch(fake, tmp_path, account_type="real")
    assert st == "failed" and "MT5 says account 222 is DEMO" in msg and "Still on 111" in msg
    assert fake.acct.login == 111 and env.read_text() == "LIVE_ACCOUNT_MODE=demo\n"
    assert (tmp_path / "multi_live.sqlite").read_text() == "old" and calls == ["stop", "start"]


def test_account_switch_requires_account_type(tmp_path):
    from dashboard import account_switch as sw
    assert "demo or real" in sw.validate({"login": "123", "server": "S", "password": "p"})[3]
    assert sw.validate({"login": "123", "server": "S", "password": "p", "account_type": "demo",
                        "account_size": "15000", "phase": "2"})[3] == ""


# ---- account size + phase on switch (loss limits measured from the bought size) ---------
def test_account_switch_requires_size_and_phase(tmp_path):
    from dashboard import account_switch as sw
    base = {"login": "123", "server": "S", "password": "p", "account_type": "demo"}
    assert "account size" in sw.validate({**base, "phase": "1"})[3]
    assert "account size" in sw.validate({**base, "account_size": "7000", "phase": "1"})[3]
    assert "phase" in sw.validate({**base, "account_size": "6000"})[3]
    assert "phase" in sw.validate({**base, "account_size": "6000", "phase": "3"})[3]


def test_account_switch_seeds_challenge_from_chosen_size(tmp_path):
    (tmp_path / "challenge_state.json").write_text('{"phase_start_balance": 5003.0}')     # old account's state
    st, msg, _ = _switch(FakeMT5(), tmp_path, phase="2")                                   # MT5 balance 15,000
    assert st == "done" and "$15,000 (phase 2)" in msg
    ch = json.loads((tmp_path / "challenge_state.json").read_text())
    assert ch["phase_start_balance"] == 15000.0 and ch["phase"] == 2 and ch["result"] == "in_progress"
    acct = json.loads((tmp_path / "account.json").read_text())
    assert acct["account_size"] == 15000 and acct["phase"] == 2
    arch = [d for d in tmp_path.iterdir() if d.name.startswith("archive_111_")]
    assert json.loads((arch[0] / "challenge_state.json").read_text())["phase_start_balance"] == 5003.0


def test_account_switch_wrong_size_is_undone(tmp_path):
    env = tmp_path / ".env"
    env.write_text("LIVE_ACCOUNT_MODE=demo\n")
    (tmp_path / "multi_live.sqlite").write_text("old")
    fake = FakeMT5()                                                                       # MT5 balance 15,000
    st, msg, calls = _switch(fake, tmp_path, account_size="6000")                          # 250 % of a $6k size
    assert st == "failed" and "$6,000 account" in msg and "15,000.00" in msg and "Still on 111" in msg
    assert fake.acct.login == 111 and env.read_text() == "LIVE_ACCOUNT_MODE=demo\n"
    assert (tmp_path / "multi_live.sqlite").read_text() == "old" and not (tmp_path / "challenge_state.json").exists()
    assert calls == ["stop", "start"]


# ---- next trade: side allowed, what is missing, when the bot looks next ---------------------------------
def _ready(decision="HOLD", buy=(True, True, False), sell=(False, False, True)):
    k = ("rsi", "momentum", "trend")
    return {"decision": decision, "buy": dict(zip(k, buy)), "sell": dict(zip(k, sell)),
            "needs": {"BUY": ["close above EMA96 83470 (now 83243)"], "SELL": ["RSI ≤ 40 (now 63.8)", "8-bar momentum down"]}}


NOW_NT = datetime(2026, 10, 9, 12, 25, tzinfo=timezone.utc)
NT_KW = dict(now=NOW_NT, open_positions=[], groups={"BTCUSD": "Crypto", "ETHUSD": "Crypto"}, max_per_group=1)


def test_next_trade_closest_side_and_next_hour():
    n = dd.next_trade("BTCUSD", {"readiness": _ready(), "tick_age_s": 1}, long_only=False, **NT_KW)
    assert n["side"] == "BUY" and n["next_check_utc"].startswith("2026-10-09T13:00")
    assert n["status"] == "BUY needs close above EMA96 83470 (now 83243)"


def test_next_trade_respects_buy_only_and_trend_filter():
    sell_close = _ready(buy=(False, False, False), sell=(True, True, False))
    n = dd.next_trade("NDX100", {"readiness": sell_close, "tick_age_s": 1}, long_only=True, **NT_KW)
    assert n["side"] == "BUY"                               # SELL is closer but the symbol is buy-only
    n = dd.next_trade("XAUUSD", {"readiness": _ready(), "tick_age_s": 1, "regime": {"only": "SELL", "why": "down"}},
                      long_only=False, **NT_KW)
    assert n["side"] == "SELL" and "RSI ≤ 40" in n["status"]
    n = dd.next_trade("USDJPY", {"readiness": _ready(), "tick_age_s": 1, "regime": {"only": "SELL", "why": "down"}},
                      long_only=True, **NT_KW)
    assert n["side"] is None and "no side allowed" in n["status"]


def test_next_trade_waits_for_group_and_closed_market():
    pos = [{"symbol": "BTCUSD", "type": "BUY"}]
    n = dd.next_trade("ETHUSD", {"readiness": _ready(), "tick_age_s": 1}, long_only=False,
                      **{**NT_KW, "open_positions": pos})
    assert n["status"].startswith("waiting: group limit: BTCUSD")
    n = dd.next_trade("XAUUSD", {"readiness": _ready(), "tick_age_s": 7200}, long_only=False, **NT_KW)
    assert n["status"].startswith("market closed")


def test_order_blocks_buy_only():
    kw = dict(open_positions=[], groups={}, max_per_group=1, regime=None)
    assert dd.order_blocks("NDX100", "SELL", long_only=True, **kw) == ["buy-only symbol (MULTI_LONG_ONLY_SYMBOLS)"]
    assert dd.order_blocks("NDX100", "BUY", long_only=True, **kw) == []


def test_snapshot_tests_table_lists_live_and_paper_rows(tmp_path):
    from pathlib import Path

    from dashboard import data
    (tmp_path / "multi_live_status.json").write_text('{"generated_utc": "2026-10-10T18:01:00", "closed_trades": 15, '
                                                     '"open_positions": [1], "expectancy_R": 0.017, "net_pl_usd": -10.02}')
    (tmp_path / "paper_ml_filter_status.json").write_text(
        '{"generated_utc": "2026-10-10T18:01:00", "open_scored": 1, "taken": {"closed": 5, "avg_R": -0.497, "total_R": -2.48}, '
        '"skipped": {"closed": 10, "avg_R": 0.273, "total_R": 2.73}, "verdict": "keep watching"}')
    t = data.tests_table(tmp_path)
    assert [r["group"] for r in t["rows"]] == ["LIVE", "paper ML filter", "paper ML filter"]
    assert t["rows"][1]["note"] == "keep watching" and "paper_ideas_status.json" in t["missing"]
    page = (Path(data.__file__).parent / "index.html").read_text(encoding="utf-8")
    assert 'id="tests"' in page and "renderTests" in page


def test_rules_panel_names_the_firm_from_the_tracker(monkeypatch):
    monkeypatch.setenv("PROP_CHALLENGE", "fundednext_2step")
    f = dd.firm_rules()
    assert f["name"] == "FundedNext Stellar 2-Step" and f["min_days"] == [5, 5] and f["daily_base"] == "initial"
    rows = dd.rules_check(challenge={"result": "in_progress", "phase": 1, "target_usd": 16200.0, "phase_start_balance": 15000.0,
                                     "profit_pct": 0.0, "trading_days": ["a"], "daily_loss_pct": 0.0},
                          account={"equity": 15000.0}, multi_status={}, trades=[], processes={}, kill_switch=None,
                          edge=None, news_events=[], now=datetime(2026, 10, 15, tzinfo=timezone.utc))
    firm = [r for r in rows if r["group"] == "Firm"]
    assert firm and not any("FundingPips" in str(r) for r in rows)
    assert {r["limit"] for r in firm} >= {"≥ 5", "< 5% of the starting balance, open + closed", "< 10% (never below $13,500)"}


def test_publisher_bot2_pause_stop_start_leave_bot1_alone(tmp_path):
    from dashboard import publisher as pb
    kill, flat, b2k, b2f = tmp_path / "K", tmp_path / "F", tmp_path / "B2K", tmp_path / "B2F"
    kw = dict(kill=kill, flatten=flat, running=lambda: True, bot2_kill=b2k, bot2_flatten=b2f)
    st, _ = pb.execute_command({"action": "bot2_pause"}, **kw)
    assert st == "done" and b2k.exists() and not b2f.exists() and not kill.exists()
    st, _ = pb.execute_command({"action": "bot2_stop"}, **kw)
    assert st == "done" and b2k.exists() and b2f.exists() and not kill.exists() and not flat.exists()
    started = []
    kill.write_text("x  website pause")
    st, msg = pb.execute_command({"action": "bot2_start"}, **kw, bot2_up=lambda: False, bot2_start=lambda: started.append(1))
    assert st == "done" and not b2k.exists() and not b2f.exists() and started == [1]
    assert kill.exists() and "main kill switch" in msg            # Bot 2's Start never clears the shared kill switch


def test_publisher_labels_positions_by_bot():
    from dashboard import publisher as pb
    assert pb.bot_of(26_100_000 + 12345) == 1 and pb.bot_of(27_100_003) == 2 and pb.bot_of(0) == 0 and pb.bot_of(None) == 0


# ---- trading journal (/journal) --------------------------------------------------------------------------
def _trade(ticket=101, **over):
    return {"id": ticket, "n": 1, "a": "Test account", "y": "XAUUSD", "s": "Buy", "l": 0.1, "o": "2026-01-05 10:00:00",
            "c": "2026-01-05 10:30:00", "e": 2000, "x": 2001.5, "sl": None, "tp": None, "g": 15.0, "k": -0.7, "w": 0,
            "net": 14.3, "i": "a.png", **over}


def _upload(*trades):
    return {"trades": list(trades) or [_trade()], "images": {"a.png": "data:image/jpeg;base64,AAAA"},
            "about": {"checked": "today", "points": ["made up"]}}


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setenv("DASHBOARD_PUSH_TOKEN", "tok"); monkeypatch.setenv("DASHBOARD_USER", "u"); monkeypatch.setenv("DASHBOARD_PASSWORD", "p")
    monkeypatch.setattr(ca, "DATA", tmp_path)
    monkeypatch.setattr(ca.time, "sleep", lambda s: None)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), ca.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_port, tmp_path
    srv.shutdown()
    srv.server_close()


BASIC = {"Authorization": "Basic " + base64.b64encode(b"u:p").decode()}
BEARER = {"Authorization": "Bearer tok", "Content-Encoding": "gzip"}
JSON = {**BASIC, "Content-Type": "application/json"}


def _call(port, method, path, body=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request(method, path, body=body, headers=headers or {})
    r = c.getresponse()
    data = r.read()
    c.close()
    return r.status, dict(r.getheaders()), data


def _post_upload(port, obj, headers=BEARER):
    return _call(port, "POST", "/api/journal", gzip.compress(json.dumps(obj).encode()), headers)[0]


def _post_note(port, obj, headers=JSON):
    return _call(port, "POST", "/api/journal/notes", json.dumps(obj).encode(), headers)[0]


def _get(port, path):
    status, _, data = _call(port, "GET", path, headers=BASIC)
    return status, json.loads(data)


def test_journal_needs_login(site):
    port, _ = site
    for path in ("/", "/journal", "/api/journal", "/api/journal/notes"):
        assert _call(port, "GET", path)[0] == 401
        assert _call(port, "GET", path, headers={"Authorization": "Bearer tok"})[0] == 401
    assert _call(port, "GET", "/healthz")[0] == 200
    assert _post_note(port, {"ticket": 101, "fields": {"why": "x"}}, {"Content-Type": "application/json"}) == 401
    assert _post_upload(port, _upload(), {**BASIC, "Content-Encoding": "gzip"}) == 401          # the login cannot upload
    assert _post_upload(port, _upload(), {"Authorization": "Bearer wrong", "Content-Encoding": "gzip"}) == 401


def test_journal_page_served_and_bot_endpoints_gone(site):
    port, _ = site
    status, headers, _ = _call(port, "GET", "/", headers=BASIC)
    assert status == 302 and headers["Location"] == "/journal"
    status, headers, page = _call(port, "GET", "/journal", headers=BASIC)
    assert status == 200 and headers["Content-Type"].startswith("text/html") and b"My Trading Dashboard" in page
    for path in ("/crypto", "/api/state", "/api/command", "/api/airdrops", "/api/tick"):
        assert _call(port, "GET", path, headers=BASIC)[0] == 404
    for path in ("/api/command", "/api/push", "/api/tick", "/api/airdrops", "/api/command/ack"):
        assert _call(port, "POST", path, b'{"action":"stop","confirm":"STOP"}', JSON)[0] == 404


def test_journal_upload_drops_account_ids(site):
    port, data = site
    assert _get(port, "/api/journal")[1]["trades"] == []
    assert _post_upload(port, _upload(_trade(aid=999, cyc=3, secret="x"))) == 200
    got = _get(port, "/api/journal")[1]
    assert got["trades"] == [_trade()] and got["uploaded_utc"] and got["about"]["points"] == ["made up"]
    assert "999" not in (data / "journal.json").read_text()


def test_journal_bad_uploads_keep_the_old_trades(site):
    port, _ = site
    assert _post_upload(port, _upload()) == 200
    bad = [[], {"trades": []}, _upload(_trade(), _trade()), _upload(_trade(id="1")), _upload(_trade(net="<b>")),
           _upload(_trade(i="missing.png")), {**_upload(), "images": {"a.png": "javascript:alert(1)"}}]
    for obj in bad:
        assert _post_upload(port, obj) == 400, obj
    assert _call(port, "POST", "/api/journal", b"not gzip", BEARER)[0] == 400
    bomb = gzip.compress(b" " * (ca.MAX_UNPACKED + 10))
    assert _call(port, "POST", "/api/journal", bomb, BEARER)[0] == 400
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)        # announce too much, send nothing
    c.putrequest("POST", "/api/journal")
    c.putheader("Authorization", "Bearer tok")
    c.putheader("Content-Length", str(ca.MAX_BODY + 1))
    c.endheaders()
    assert c.getresponse().status == 413
    c.close()
    assert [t["id"] for t in _get(port, "/api/journal")[1]["trades"]] == [101]


def test_journal_notes_save_merge_and_reload(site):
    port, data = site
    _post_upload(port, _upload())
    assert _get(port, "/api/journal/notes") == (200, {})
    assert _post_note(port, {"ticket": 101, "fields": {"setup": "sweep", "why": "<img src=x>"}}) == 200
    assert _post_note(port, {"ticket": 101, "fields": {"lesson": "wait"}}) == 200               # other fields stay
    assert _get(port, "/api/journal/notes")[1] == {"101": {"setup": "sweep", "why": "<img src=x>", "lesson": "wait"}}
    assert _post_note(port, {"ticket": 101, "fields": {"setup": ""}}) == 200                    # clearing is allowed
    assert ca.notes(data_dir=data)["101"]["setup"] == ""


def test_journal_notes_survive_a_new_upload(site):
    port, data = site
    _post_upload(port, _upload())
    _post_note(port, {"ticket": 101, "fields": {"lesson": "keep me"}})
    before = (data / "journal_notes.json").read_bytes()
    assert _post_upload(port, _upload(_trade(202))) == 200                                      # 101 no longer listed
    assert (data / "journal_notes.json").read_bytes() == before


def test_journal_notes_reject_bad_input(site):
    port, data = site
    _post_upload(port, _upload())
    ok = {"ticket": 101, "fields": {"why": "x"}}
    for bad in ([], {"ticket": 101}, {"ticket": "101", "fields": {"why": "x"}}, {"ticket": 101, "fields": {}},
                {"ticket": 101, "fields": {"admin": "x"}}, {"ticket": 101, "fields": {"why": 5}},
                {"ticket": 101, "fields": {"why": "x" * (ca.MAX_NOTE_FIELD + 1)}}, {**ok, "extra": 1},
                {"ticket": 101, "fields": {"why": "\ud800"}}):
        assert _post_note(port, bad) == 400, bad
    assert _post_note(port, {"ticket": 555, "fields": {"why": "x"}}) == 404
    assert _call(port, "POST", "/api/journal/notes", b"{oops", JSON)[0] == 400
    assert not (data / "journal_notes.json").exists()


def test_journal_notes_reject_other_websites(site):
    port, data = site
    _post_upload(port, _upload())
    ok = {"ticket": 101, "fields": {"why": "x"}}
    for headers in ({**BASIC, "Content-Type": "text/plain"}, BASIC,
                    {**JSON, "Origin": "https://evil.example"}, {**JSON, "Origin": "null"},
                    {**JSON, "Sec-Fetch-Site": "cross-site"}, {**JSON, "Sec-Fetch-Site": "same-site"}):
        assert _post_note(port, ok, headers) == 403, headers
    assert not (data / "journal_notes.json").exists()
    same = {**JSON, "Origin": f"http://127.0.0.1:{port}", "Sec-Fetch-Site": "same-origin"}
    assert _post_note(port, ok, same) == 200


def test_journal_unreadable_notes_are_never_overwritten(site):
    port, data = site
    _post_upload(port, _upload())
    for broken in (b"{half a fi", b"[1, 2]", b"\xff\xfe\x00"):
        (data / "journal_notes.json").write_bytes(broken)
        assert _call(port, "GET", "/api/journal/notes", headers=BASIC)[0] == 500
        assert _post_note(port, {"ticket": 101, "fields": {"why": "x"}}) == 500
        assert _post_upload(port, _upload()) == 200
        assert (data / "journal_notes.json").read_bytes() == broken


def test_journal_parallel_saves_lose_nothing(site):
    port, data = site
    _post_upload(port, _upload(*[_trade(i) for i in range(1, 21)]))
    ts = [threading.Thread(target=_post_note, args=(port, {"ticket": i, "fields": {"why": str(i)}})) for i in range(1, 21)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(ca.notes(data_dir=data)) == 20


def test_push_journal_builds_and_uploads(site, tmp_path_factory, capsys):
    from PIL import Image

    from tools import push_journal as pj
    port, _ = site
    src = tmp_path_factory.mktemp("src")
    (src / "charts").mkdir()
    Image.new("RGBA", (8, 8)).save(src / "charts" / "a.png")
    (src / "final.json").write_text(json.dumps([{
        "ticket": 7, "n": 1, "acct": "Test", "symbol": "XAUUSD", "type": 1, "lot": None, "o": "2026-01-05 10:00:00",
        "c": "2026-01-05 10:01:00", "open_price": 2000, "close_price": 1999, "profit": 10.0, "commission": -1.0,
        "swap": 0, "net": 9.0, "img": "a.png", "aid": 123456789, "cyc": 4}]))
    assert pj.main(["--dry-run", "--src", str(src)]) == 0
    assert "trades: 1" in capsys.readouterr().out
    built = pj.build(src)
    assert built["trades"][0]["s"] == "Sell" and "123456789" not in json.dumps(built)
    assert pj.upload(pj.pack(built)[0], url=f"http://127.0.0.1:{port}", token="tok")["trades"] == 1


def test_widget_journal_url(tmp_path):
    import sys
    sys.path.insert(0, str(ca.HERE.parent / "tools"))
    w = pytest.importorskip("mt5_widget")                    # untracked desktop tool; import does not touch MT5
    assert w.journal_url(tmp_path) == ""
    (tmp_path / ".env.dashboard").write_text('OTHER=1\nDASHBOARD_URL="https://example.test/"\n')
    assert w.journal_url(tmp_path) == "https://example.test/journal"


# ---- live accounts from the desktop widgets ----------------------------------------------------------------
def _deal(pid, entry, type_, volume, price, t, profit=0.0, commission=-1.0):
    from types import SimpleNamespace
    return SimpleNamespace(position_id=pid, entry=entry, type=type_, volume=volume, price=price, time=t, symbol="XAUUSD",
                           profit=profit, commission=commission, swap=0.0, fee=0.0)


def test_live_feed_closed_trades_from_deals():
    from tools import live_feed as lf
    deals = [_deal(1, 0, 0, 0.2, 100.0, 7200 + 10), _deal(1, 1, 1, 0.1, 110.0, 7200 + 20, profit=100),
             _deal(1, 1, 1, 0.1, 120.0, 7200 + 30, profit=200),              # closed in two parts
             _deal(2, 0, 1, 0.5, 100.0, 7200 + 40), _deal(2, 1, 0, 0.2, 90.0, 7200 + 50, profit=50),   # still partly open
             _deal(0, 0, 2, 0.0, 0.0, 5, profit=15000, commission=0)]       # deposit
    got = lf.closed_trades(deals, offset=7200)
    assert got == [{"ticket": 1, "symbol": "XAUUSD", "type": "BUY", "volume": 0.2, "time_open": 10, "time_close": 30,
                    "price_open": 100.0, "price_close": 115.0, "profit": 300.0, "commission": -3.0, "swap": 0.0, "net": 297.0}]


def _snap(login=111, **over):
    return {"login": login, "server": "Test-Server", "firm": "FundedNext", "time": 1.0, "equity": 15010.0, "balance": 15000.0,
            "positions": [], "history": [], "alerts": [], "meters": [], **over}


def test_live_endpoint_auth_store_and_read(site):
    port, _ = site
    ca._LIVE.clear()
    body = gzip.compress(json.dumps(_snap()).encode())
    assert _call(port, "GET", "/api/live")[0] == 401
    assert _call(port, "POST", "/api/live", body, {**BASIC, "Content-Encoding": "gzip"})[0] == 401
    assert _call(port, "POST", "/api/live", body, BEARER)[0] == 200
    for bad in ([], _snap(login="<x>"), _snap(equity="1"), _snap(positions=[1]), _snap(history=[{}] * 301)):
        assert _call(port, "POST", "/api/live", gzip.compress(json.dumps(bad).encode()), BEARER)[0] == 400, bad
    got = _get(port, "/api/live")[1]["accounts"]
    assert len(got) == 1 and got[0]["login"] == 111 and got[0]["age_s"] < 30
    for i in range(10):
        ca.store_live(_snap(1000 + i))
    assert len(ca._LIVE) == ca.MAX_ACCOUNTS
    ca._LIVE.clear()


def test_live_feed_saves_and_publishes(site, tmp_path_factory, monkeypatch):
    from tools import live_feed as lf
    port, _ = site
    ca._LIVE.clear()
    monkeypatch.setenv("DASHBOARD_URL", f"http://127.0.0.1:{port}")
    d = tmp_path_factory.mktemp("live")
    quiet = lf.LiveFeed("ftmo", False, live_dir=d, start=False)
    quiet.offer(_snap(222)); quiet.step()
    assert json.loads((d / "ftmo.json").read_text())["login"] == 222 and not ca._LIVE          # saved, not sent
    feed = lf.LiveFeed("fundednext", True, live_dir=d, start=False)
    feed.offer(_snap(333)); feed.step()
    assert feed.note == "web ✓" and "333" in ca._LIVE
    ca._LIVE.clear()


def test_bars_endpoint_auth_validation_and_read(site):
    port, _ = site
    ca._BARS.clear()
    good = {"login": 111, "symbols": {"XAUUSD": {"H1": [[1, 2.0, 3.0, 1.0, 2.5]]}}}
    pack = lambda o: gzip.compress(json.dumps(o).encode())
    assert _call(port, "GET", "/api/bars")[0] == 401
    assert _call(port, "POST", "/api/bars", pack(good), {**BASIC, "Content-Encoding": "gzip"})[0] == 401
    assert _call(port, "POST", "/api/bars", pack(good), BEARER)[0] == 200
    row = [1, 2, 3, 1, 2]
    for bad in ([], {"login": "<x>", "symbols": {}}, {"login": 1, "symbols": []}, {"login": 1, "symbols": {"<img>": {}}},
                {"login": 1, "symbols": {"A": {"H2": []}}}, {"login": 1, "symbols": {"A": {"H1": [row] * 401}}},
                {"login": 1, "symbols": {"A": {"H1": [[1, 2, 3, 1]]}}}, {"login": 1, "symbols": {"A": {"H1": [[1, "2", 3, 1, 2]]}}},
                {"login": 1, "symbols": {"A": {"H1": [[1, float("nan"), 3, 1, 2]]}}},
                {"login": 1, "symbols": {f"S{i}": {} for i in range(9)}}):
        assert _call(port, "POST", "/api/bars", pack(bad), BEARER)[0] == 400, bad
    assert _get(port, "/api/bars")[1]["accounts"]["111"]["symbols"] == good["symbols"]
    ca._BARS.clear()


def test_widget_bars_are_read_only_and_published(site, tmp_path_factory, monkeypatch):
    import sys
    from types import SimpleNamespace as NS
    sys.path.insert(0, str(ca.HERE.parent / "tools"))
    w = pytest.importorskip("mt5_widget")
    calls = []

    class Fake:
        def __getattr__(self, name):                       # anything but the candle read fails the test
            if name.startswith("TIMEFRAME_"):
                return name
            if name == "copy_rates_from_pos":
                def read(symbol, tf, start, count):
                    calls.append((symbol, tf, start, count))
                    return [{"time": 7200, "open": 1, "high": 2, "low": 0, "close": 1}] if symbol != "NOPE" else None
                return read
            raise AttributeError(name)

    monkeypatch.setitem(sys.modules, "MetaTrader5", Fake())
    src = w.LocalMT5()
    src.offset = 3600
    got = src._bars(["NOPE"] + [f"S{i}" for i in range(9)])
    assert list(got) == [f"S{i}" for i in range(6)] and got["S0"]["H1"] == [[3600, 1.0, 2.0, 0.0, 1.0]]
    assert set(got["S0"]) == set(w.live_feed.TIMEFRAMES) and all(c[2:] == (0, 300) for c in calls)
    assert w.LocalMT5().want_bars is False                  # nothing extra is read unless the widget publishes

    port, _ = site
    ca._LIVE.clear(); ca._BARS.clear()
    monkeypatch.setenv("DASHBOARD_URL", f"http://127.0.0.1:{port}")
    feed = w.live_feed.LiveFeed("fn", True, live_dir=tmp_path_factory.mktemp("bars"), start=False)
    feed.offer(_snap(555)); feed.offer_bars(555, got); feed.step()
    assert feed.note == "web ✓" and list(ca.bars()["accounts"]) == ["555"]
    ca._LIVE.clear(); ca._BARS.clear()


def test_dashboard_mcp_payout_and_trade_plan(tmp_path, monkeypatch):
    pytest.importorskip("mcp")
    import time
    from mcp_server import dashboard_mcp as dm
    monkeypatch.setattr(dm, "LIVE_DIR", tmp_path)
    monkeypatch.setattr(dm, "SRC", tmp_path)
    spec = {"tick_size": 0.01, "tick_value": 1.0, "vol_step": 0.01, "vol_min": 0.01}
    fn = _snap(111, time=time.time(), balance=16000.0, initial=15000.0, specs={"XAUUSD": spec},
               meters=[{"fraction": 0.2, "text": "Daily loss  150 / 750", "kind": "bad"}])
    (tmp_path / "fn.json").write_text(json.dumps(fn))
    got = dm.payout_estimate()
    assert (got["your_share"], got["processing_fee"], got["withdrawal_fee"], got["you_receive"]) == (800.0, 28.0, 10.0, 762.0)
    assert got["blockers"] == [] and dm.payout_estimate(news_profit=500)["profit_counted"] == 700.0
    plan = dm.trade_plan("XAUUSD", "buy", 4000, 3995, 4010, risk_pct=0.5)
    assert (plan["lots"], plan["loss_at_stop"], plan["profit_at_target"], plan["daily_room_left"]) == (0.15, 75.0, 150.0, 600.0)
    assert "error" in dm.trade_plan("XAUUSD", "buy", 4000, 4005) and "error" in dm.trade_plan("NOPE", "buy", 1, 0.5)
    (tmp_path / "ftmo.json").write_text(json.dumps(_snap(222, firm="FTMO 2-Step challenge · Swing", time=time.time(), balance=101000.0,
                                                         initial=100000.0, positions=[{"ticket": 1}])))
    assert "error" in dm.payout_estimate()                                    # two accounts: the login is needed
    ftmo = dm.payout_estimate("222")
    assert ftmo["you_receive"] == 800.0 and len(ftmo["blockers"]) == 2


def test_upload_carries_payouts(site):
    port, _ = site
    assert _post_upload(port, {**_upload(), "money": {"history": [{"amount": 5}]}}) == 200
    assert _get(port, "/api/journal")[1]["money"]["history"] == [{"amount": 5}]
    assert _post_upload(port, {**_upload(), "money": []}) == 400


def test_dashboard_mcp_reads_local_files_only(tmp_path, monkeypatch):
    pytest.importorskip("mcp")
    from mcp_server import dashboard_mcp as dm
    src = open(dm.__file__, encoding="utf-8").read()
    for bad in ("order_send", "MetaTrader5", "write_text", "subprocess", "urllib", "eval(", "exec("):
        assert bad not in src, bad
    monkeypatch.setattr(dm, "LIVE_DIR", tmp_path)
    monkeypatch.setattr(dm, "SRC", tmp_path)
    assert "error" in dm.live_accounts() and "error" in dm.payouts()
    (tmp_path / "fn.json").write_text(json.dumps(_snap(history=[{"ticket": 1}])))
    (tmp_path / "final.json").write_text(json.dumps([{"acct": "A", "net": 10.0, "c": "1", "aid": 5}, {"acct": "A", "net": -5.0, "c": "2"}]))
    assert dm.live_accounts()["accounts"][0]["login"] == 111
    assert dm.live_closed_trades()["accounts"][0]["trades"] == [{"ticket": 1}]
    assert dm.journal_summary()["all"] == {"trades": 2, "net_usd": 5.0, "win_rate_pct": 50.0, "profit_factor": 2.0}
    assert "aid" not in dm.journal_trades()["trades"][1]


def test_widget_reads_live_account_with_read_only_calls(monkeypatch):
    import sys
    import time
    from types import SimpleNamespace as NS
    sys.path.insert(0, str(ca.HERE.parent / "tools"))
    w = pytest.importorskip("mt5_widget")
    used = set()
    now = time.time()
    pos = NS(ticket=9, symbol="XAUUSD", type=0, volume=0.1, price_open=100.0, price_current=101.0, sl=99.0, tp=103.0,
             profit=10.0, swap=-0.5, time=now - 60)

    class Fake:
        def __getattr__(self, name):                       # only read calls exist; anything else fails the test
            if name.startswith("__"):
                raise AttributeError(name)
            replies = {"initialize": lambda *a, **k: True,
                       "account_info": lambda: NS(login=5, server="FTMO-x", currency="USD", equity=1010.0, balance=1000.0, margin=5.0),
                       "positions_get": lambda: [pos], "orders_total": lambda: 0,
                       "history_deals_get": lambda a, b: [_deal(1, 0, 0, 0.1, 100.0, now - 90), _deal(1, 1, 1, 0.1, 105.0, now - 30, profit=50)],
                       "symbol_info_tick": lambda s: None, "order_calc_profit": lambda *a: -10.0,
                       "symbol_info": lambda s: NS(digits=2, trade_tick_size=0.01, trade_tick_value=1.0, trade_contract_size=100,
                                                   volume_min=0.01, volume_step=0.01, bid=101.0, ask=101.2) if s == "XAUUSD" else None}
            used.add(name)
            return replies[name]

    monkeypatch.setitem(sys.modules, "MetaTrader5", Fake())
    src = w.LocalMT5()
    monkeypatch.setattr(src, "terminal_running", lambda: True)
    src._proc_t = 0
    d = src.read()
    assert d["status"] == "live" and d["history"][0]["net"] == 48.0 and d["specs"]["XAUUSD"]["tick_value"] == 1.0
    assert d["positions"][0]["swap"] == -0.5 and d["positions"][0]["pnl_at_sl"] == -10.0
    snap = w.live_feed.snapshot(d, "FTMO", [("red", "x")], {"daily": (0.1, "Daily", "bad")})
    assert json.dumps(snap) and snap["meters"][0]["text"] == "Daily" and "best_day" not in snap
    assert used <= {"initialize", "account_info", "positions_get", "orders_total", "history_deals_get",
                    "symbol_info_tick", "order_calc_profit", "symbol_info"}


def test_hidden_feed_uses_the_read_only_reader_and_saves_locally(tmp_path):
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
    import live_feed
    import mt5_feed
    import mt5_widget

    feed = live_feed.LiveFeed("t", publish=False, live_dir=tmp_path, start=False)
    cfg = {"firm": "auto", "fundednext": dict(mt5_widget.FN_DEFAULT), "ftmo": dict(mt5_widget.FTMO_DEFAULT)}
    assert mt5_feed.step(mt5_widget.Demo(), feed, cfg, []).startswith("reading account")
    feed.step()
    assert json.loads((tmp_path / "t.json").read_text())["positions"]

    class NoTerminal:
        def read(self, clock_for=None):
            return {"status": "nomt5"}

    assert mt5_feed.step(NoTerminal(), feed, cfg, []) == "waiting for MT5"
    stop = tmp_path / "stop"
    assert not mt5_feed.stop_asked(0, stop)
    stop.write_text("x")
    assert mt5_feed.stop_asked(0, stop) and not mt5_feed.stop_asked(stop.stat().st_mtime + 1, stop)
    source = (Path(__file__).resolve().parents[1] / "tools" / "mt5_feed.py").read_text(encoding="utf-8")
    assert not any(x in source for x in ("order_send", ".login(", "symbol_select", "import MetaTrader5"))


def test_start_button_link_only_runs_the_feed_script(tmp_path):
    import sys
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root / "tools"))
    import mt5_feed
    calls = []
    mt5_feed.launch(tmp_path, run=lambda cmd, **kw: calls.append(cmd))
    assert calls == [["cmd.exe", "/c", str(tmp_path / "start_mt5_feed.bat")]]
    reg = (root / "install_start_button.bat").read_text()
    assert "--launch" in reg and "%1" not in reg                      # nothing from the web link reaches the command
    page = (root / "dashboard" / "journal.html").read_text(encoding="utf-8")
    assert 'href="goldfeed://start"' in page


def test_closed_trades_from_the_feed_go_into_the_journal(tmp_path):
    t0 = int(datetime(2026, 12, 3, 9, 33, 12, tzinfo=timezone.utc).timestamp())          # 15:03:12 IST
    old = {"id": 1, "n": 5, "a": "Funded 15K", "y": "XAUUSD", "s": "Buy", "o": "2026-12-03 15:03:12", "c": "2026-12-03 15:24:41",
           "e": 1.0, "x": 2.0, "g": 10.0, "k": -1.0, "w": 0.0, "net": 9.0, "l": 0.5, "sl": None, "tp": None, "i": None}
    ca.store_journal({"trades": [old], "images": {}, "about": {}, "money": {}}, data_dir=tmp_path)
    ca.save_note({"ticket": 1, "fields": {"why": "keep me"}}, data_dir=tmp_path)

    def row(ticket, start, net, wrong=0):
        return {"ticket": ticket, "symbol": "XAUUSD", "type": "SELL", "volume": 0.5, "time_open": start + wrong, "time_close": start + 600 + wrong,
                "price_open": 4000.0, "price_close": 3999.0, "profit": net, "commission": 0.0, "swap": 0.0, "net": net}

    shift = 3 * 3600                                      # the PC sent broker time because its clock correction was missing
    snap = {"login": 123456, "server": "FundedNext-Server 2", "firm": "FundedNext", "initial": 15000.0,
            "positions": [{"ticket": 2, "sl": 4010.0, "tp": 0}],
            "history": [row(1, t0, 9.0, shift), row(2, t0 + 3600, -5.0, shift), row(3, t0 - 86400, 1.0, shift)]}
    assert ca.record_trades({**snap, "server": "FundingPips-Trial"}, data_dir=tmp_path) == 0
    assert ca.record_trades(snap, data_dir=tmp_path) == 1                               # not the older one
    assert ca.record_trades(snap, data_dir=tmp_path) == 0
    new = ca.journal(data_dir=tmp_path)["trades"][-1]
    assert (new["id"], new["n"], new["a"], new["o"], new["sl"], new["tp"]) == (2, 6, "Funded 15K", "2026-12-03 16:03:12", 4010.0, None)
    assert ca.save_note({"ticket": 2, "fields": {"why": "auto"}}, data_dir=tmp_path)[0] == 200
    ca.store_journal({"trades": [old], "images": {}, "about": {}, "money": {}}, data_dir=tmp_path)      # an old upload
    assert [t["id"] for t in ca.journal(data_dir=tmp_path)["trades"]] == [1, 2]
    assert ca.notes(data_dir=tmp_path)["2"]["why"] == "auto" and ca.notes(data_dir=tmp_path)["1"]["why"] == "keep me"
    other = {**snap, "login": 998877, "firm": "FTMO 2-Step funded", "initial": 100000.0, "history": [row(50, t0, 3.0)]}
    assert ca.record_trades(other, data_dir=tmp_path) == 1
    assert ca.journal(data_dir=tmp_path)["trades"][-1]["a"] == "FTMO 100K \u00b78877"
    (tmp_path / "journal.json").write_text("broken", encoding="utf-8")
    assert ca.record_trades(snap, data_dir=tmp_path) == 0
    assert (tmp_path / "journal.json").read_text(encoding="utf-8") == "broken"


def test_connect_tab_gives_claude_setup_commands():
    page = (__import__("pathlib").Path(__file__).resolve().parents[1] / "dashboard" / "journal.html").read_text(encoding="utf-8")
    assert 'data-tab="connect"' in page and 'id="tab-connect"' in page
    assert "claude mcp add trading-dashboard" in page and "mcp_server" in page


def test_remote_mcp_needs_the_key_and_is_read_only(site):
    port, tmp = site
    ca._LIVE.clear()
    ca.store_live(_snap())
    key = ca.mcp_key()
    assert len(key) == 40 and key == ca.mcp_key()
    assert _get(port, "/api/mcp")[1]["path"] == f"/mcp/{key}"
    assert _call(port, "GET", "/api/mcp")[0] == 401                           # the key itself is behind the login
    rpc = lambda m, path=f"/mcp/{key}", h=None: _call(port, "POST", path, json.dumps(m).encode(), h or {})
    assert rpc({"jsonrpc": "2.0", "id": 1, "method": "ping"}, "/mcp/wrong")[0] == 401
    assert rpc({"jsonrpc": "2.0", "id": 1, "method": "ping"}, "/mcp")[0] == 401
    assert rpc({"jsonrpc": "2.0", "id": 1, "method": "ping"}, "/mcp", {"Authorization": f"Bearer {key}"})[0] == 200
    st, _, body = rpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}})
    assert st == 200 and json.loads(body)["result"]["capabilities"] == {"tools": {}}
    assert rpc({"jsonrpc": "2.0", "method": "notifications/initialized"})[0] == 202
    tools = json.loads(rpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})[2])["result"]["tools"]
    assert {t["name"] for t in tools} == set(ca.MCP_TOOLS) and all(t["annotations"]["readOnlyHint"] for t in tools)
    call = lambda n, a=None: json.loads(json.loads(rpc({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": n, "arguments": a or {}}})[2])["result"]["content"][0]["text"])
    assert call("live_accounts")["accounts"][0]["login"] == 111 and "history" not in call("live_accounts")["accounts"][0]
    assert "accounts" in call("journal_summary") and "trades" in call("journal_trades", {"n": "x"})
    assert json.loads(rpc({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "rm"}})[2])["error"]["code"] == -32602
    assert _call(port, "GET", "/mcp/" + key)[0] == 405
    st, _, body = _call(port, "GET", "/mcp/" + key, headers={"Accept": "text/html"})
    assert st == 200 and b"This link works" in body
    assert _call(port, "GET", "/mcp/wrong", headers={"Accept": "text/html"})[0] == 405
    ca._LIVE.clear()


def test_connect_tab_is_two_steps_without_any_api_key():
    page = (__import__("pathlib").Path(__file__).resolve().parents[1] / "dashboard" / "journal.html").read_text(encoding="utf-8")
    assert 'id="capp"' in page and "Add custom connector" in page and "Developer mode" in page
    assert "api.anthropic.com" not in page and "sk-ant" not in page


def test_ask_the_website_finds_passages_and_answers(site, monkeypatch):
    port, tmp = site
    for v in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(v, raising=False)
    ca._LIVE.clear(); ca._ASKED.clear()
    post = lambda path, obj, h=None: _call(port, "POST", path, json.dumps(obj).encode(), h or {**JSON, "Origin": f"http://127.0.0.1:{port}"})
    assert post("/api/knowledge", {"title": "Acme 50K rules", "text": "Daily loss limit is 4 percent.\nMax drawdown 8 percent trailing.\nPayout split 90 percent monthly."})[0] == 200
    assert post("/api/knowledge", {"title": "Other firm", "text": "News trading is banned for two minutes."})[0] == 200
    assert post("/api/knowledge", {"title": "x", "text": "y" * 70_000})[0] == 413
    assert _call(port, "POST", "/api/ask", b"{}", {**JSON, "Sec-Fetch-Site": "cross-site"})[0] == 403                      # not from the page itself
    assert _call(port, "POST", "/api/ask", b"{}", {"Content-Type": "application/json"})[0] == 401
    st, _, body = post("/api/ask", {"question": "what is the payout split at Acme?"})
    got = json.loads(body)
    assert st == 200 and got["mode"] == "search" and "90 percent" in got["answer"] and got["sources"][0] == "Acme 50K rules"
    calls = []
    status, out = ca.ask("daily loss limit?", data_dir=tmp, llm=lambda q, p, k: calls.append((q, p, k)) or "4 percent [1]")
    assert out["mode"] == "search" and not calls                                             # no key -> no model call
    (tmp / "anthropic.key").write_text("sk-test")
    status, out = ca.ask("daily loss limit?", data_dir=tmp, llm=lambda q, p, k: calls.append((q, p, k)) or "4 percent [1]")
    assert out == {"mode": "ai", "answer": "4 percent [1]", "sources": ["Acme 50K rules"]} and calls[0][2] == "sk-test"
    status, out = ca.ask("daily loss limit?", data_dir=tmp, llm=lambda *a: 1 / 0)             # model down -> still answers from the passages
    assert out["mode"] == "search" and "4 percent" in out["answer"]
    assert ca.ask("", data_dir=tmp)[0] == 400
    assert post("/api/knowledge", {"title": "Other firm", "text": ""})[0] == 200               # empty text removes it
    assert [d["title"] for d in ca.knowledge_list(data_dir=tmp)] == ["Acme 50K rules"]
    ca._ASKED.clear()


class _FakeFN:
    """Pretends to be mcp.fundednext.com: sign-in endpoints and a tiny MCP server."""
    def __init__(self):
        self.calls, self.tokens, self.expired = [], 0, False

    def __call__(self, url, body=None, headers=None, method=None):
        headers = headers or {}
        self.calls.append(url)
        if url.endswith("/.well-known/oauth-authorization-server"):
            return 200, {}, json.dumps({"authorization_endpoint": "https://fn.test/oauth/authorize", "registration_endpoint": "https://fn.test/oauth/register"})
        if url == "https://fn.test/oauth/register":
            assert json.loads(body)["scope"] == "mcp:read"
            return 201, {}, json.dumps({"client_id": "cid-1"})
        if url.endswith("/oauth/token"):
            from urllib.parse import parse_qs
            f = {k: v[0] for k, v in parse_qs(body.decode()).items()}
            self.tokens += 1
            if f["grant_type"] == "authorization_code":
                assert f["code"] == "the-code" and f["code_verifier"] and f["client_id"] == "cid-1"
            return 200, {}, json.dumps({"access_token": f"tok{self.tokens}", "refresh_token": "ref", "expires_in": 3600})
        assert url.endswith("/mcp")
        if self.expired and headers.get("Authorization") == "Bearer tok1":
            return 401, {}, "{}"
        msg = json.loads(body)
        if msg["method"] == "initialize":
            return 200, {"mcp-session-id": "S1"}, json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {}})
        if "id" not in msg:
            return 202, {}, ""
        name, args = msg["params"]["name"], msg["params"]["arguments"]
        self.last = (name, args)
        data = {"get_accounts": {"data": [{"id": 77, "login": 14388537, "balance": 15001.7, "equity": 15001.7, "plan": {"title": "Stellar 2-Step 15K"}}]},
                "get_account_overview": {"objectives": {"daily_loss": {"daily_loss_till_now": 750.0}}},
                "get_account_payout_terms": {"profit_split": {"percentage": 80}},
                "get_payout_history_v2": {"payouts_data": {"data": [{"disbursed_at": "15 Dec 2026", "payment_method": "riseworks", "amount": 849.68, "status": "Disbursed", "login": 14388537}]}},
                "search_knowledge": {"results": [{"article_title": "Daily Loss Limit", "snippet": "5% per day", "article_url": "https://help"}]}}[name]
        return 200, {}, "event: message\ndata: " + json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {"content": [{"type": "text", "text": json.dumps(data)}]}}) + "\n\n"


def test_fundednext_signin_and_read_only_questions(tmp_path, monkeypatch):
    fake = _FakeFN()
    monkeypatch.setattr(ca, "fn_http", fake)
    monkeypatch.setattr(ca, "FN_BASE", "https://fn.test")
    ca._FN_STATE.clear(); ca._FN_SESSION.clear()
    assert ca.fn_status(data_dir=tmp_path) == {"connected": False, "scope": "mcp:read"}
    assert ca.fn_ask("balance?", data_dir=tmp_path)[0] == 409
    code, out = ca.fn_connect({"Host": "site.example"}, data_dir=tmp_path)
    assert code == 200 and "scope=mcp%3Aread" in out["url"] and "code_challenge_method=S256" in out["url"]
    from urllib.parse import parse_qs, urlsplit as us
    q = parse_qs(us(out["url"]).query)
    assert q["redirect_uri"] == ["https://site.example/oauth/fn/callback"]
    assert ca.fn_callback({"state": ["bad"], "code": ["the-code"]}, data_dir=tmp_path)[0] is False        # unknown state refused
    assert ca.fn_callback({"state": q["state"], "code": ["the-code"]}, data_dir=tmp_path) == (True, "")
    assert ca.fn_callback({"state": q["state"], "code": ["the-code"]}, data_dir=tmp_path)[0] is False     # state is single use
    assert ca.fn_status(data_dir=tmp_path)["connected"] is True
    status, out = ca.fn_ask("how much of my daily loss limit is left?", data_dir=tmp_path)
    titles = [b["title"] for b in out["blocks"]]
    assert status == 200 and "Account 14388537: limits and progress" in titles and "FundedNext knowledge base" in titles
    assert any("daily loss till now: 750.0" in ln for b in out["blocks"] for ln in b["lines"])
    status, out = ca.fn_ask("show my payout history", data_dir=tmp_path)
    lines = [ln for b in out["blocks"] for ln in b["lines"]]
    assert any("849.68" in ln for ln in lines) and any("profit split.percentage: 80" in ln for ln in lines)
    with pytest.raises(PermissionError):
        ca.fn_call("initiate_payout_withdrawal", {}, data_dir=tmp_path)                                       # nothing that moves money
    fake.expired = True                                                                                       # old token rejected -> refresh path
    d = ca._fn_load(tmp_path); d["expires_at"] = 0; ca._fn_save(d, tmp_path)
    assert ca.fn_ask("balance", data_dir=tmp_path)[0] == 200 and ca._fn_load(tmp_path)["access_token"] == "tok2"
    assert ca.fn_disconnect(data_dir=tmp_path)[0] == 200 and ca.fn_status(data_dir=tmp_path)["connected"] is False
    assert "access_token" not in ca._fn_load(tmp_path)


def test_payout_page_defaults_to_the_banks_real_rate():
    page = (__import__("pathlib").Path(__file__).resolve().parents[1] / "dashboard" / "journal.html").read_text(encoding="utf-8")
    assert "const BANK_RATE=90.11" in page and "fx=num('pi')||bankRate()||FXS.auto" in page


def test_fundednext_answers_in_unexpected_shapes_do_not_break_the_page(tmp_path):
    ca._fn_save({"client_id": "c", "access_token": "t", "refresh_token": "r", "expires_at": time.time() + 999}, tmp_path)
    shapes = ["plain text from FundedNext", {"payouts_data": "none yet"}, {"payouts_data": {"data": ["x", {"amount": 5, "status": "Disbursed"}]}},
              {"payouts_data": [{"amount": 7}]}, {"data": [{"amount": 9}]}, []]
    for shape in shapes:
        def call(tool, args, shape=shape):
            return {"data": [{"id": 1, "login": 5, "balance": 1, "equity": 1}]} if tool == "get_accounts" else shape
        status, out = ca.fn_ask("last payout", data_dir=tmp_path, call=call)
        assert status == 200 and out["blocks"], shape
        assert not any("object has no attribute" in n for n in out["notes"]), shape
    status, out = ca.fn_ask("last payout", data_dir=tmp_path, call=lambda t, a: [{"id": 1, "login": 5}] if t == "get_accounts" else "plain text from FundedNext")
    assert "plain text from FundedNext" in [ln for b in out["blocks"] for ln in b["lines"]]


def test_ask_uses_chatgpt_key_when_set_and_includes_fundednext(tmp_path, monkeypatch):
    for v in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(v, raising=False)
    ca.knowledge_save({"title": "Acme", "text": "Payout split 90 percent."}, data_dir=tmp_path)
    assert ca.ask_provider(data_dir=tmp_path) == ("", "")
    (tmp_path / "anthropic.key").write_text("sk-ant")
    assert ca.ask_provider(data_dir=tmp_path) == ("anthropic", "sk-ant")
    (tmp_path / "openai.key").write_text("sk-oai")
    assert ca.ask_provider(data_dir=tmp_path) == ("openai", "sk-oai")             # ChatGPT key wins
    seen = []
    fn = lambda q: (200, {"blocks": [{"title": "Payout history", "lines": ["15 Dec 849.68"]}]})
    st, out = ca.ask("payout split and history", data_dir=tmp_path, llm=lambda q, p, k: seen.append((p, k)) or "90% [2]", fn=fn)
    assert out["mode"] == "ai" and out["answer"] == "90% [2]" and seen[0][1] == "sk-oai"
    assert seen[0][0][0][0] == "FundedNext: Payout history" and any("849.68" in x for _, x in seen[0][0])
    ca._ASKED.clear()
    monkeypatch.setattr(ca, "call_openai", lambda q, p, k: "from openai")
    assert ca.ask("payout split", data_dir=tmp_path)[1]["answer"] == "from openai"   # default model call is OpenAI's
    ca._ASKED.clear()


def test_ai_key_can_be_saved_from_the_page_and_is_never_returned(site, monkeypatch):
    port, tmp = site
    for v in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(v, raising=False)
    post = lambda obj, h=None: _call(port, "POST", "/api/ai/key", json.dumps(obj).encode(), h or JSON)
    assert post({"provider": "openai", "key": "sk-" + "a" * 30}, {**JSON, "Sec-Fetch-Site": "cross-site"})[0] == 403
    assert _call(port, "POST", "/api/ai/key", b"{}", {"Content-Type": "application/json"})[0] == 401
    assert post({"provider": "gemini", "key": "x"})[0] == 400 and post({"provider": "openai", "key": "bad key!"})[0] == 400
    assert post({"provider": "openai", "key": "sk-" + "a" * 30})[0] == 200
    assert ca.ask_provider(data_dir=tmp) == ("openai", "sk-" + "a" * 30)
    st, body = _get(port, "/api/knowledge")
    assert body["provider"] == "openai" and "sk-aaa" not in json.dumps(body)
    assert post({"provider": "openai", "key": ""})[0] == 200 and ca.ask_provider(data_dir=tmp) == ("", "")


def test_search_only_mode_never_calls_the_model(tmp_path, monkeypatch):
    for v in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY"):
        monkeypatch.delenv(v, raising=False)
    ca.knowledge_save({"title": "Acme", "text": "Payout split 90 percent."}, data_dir=tmp_path)
    (tmp_path / "openai.key").write_text("sk-" + "a" * 30)
    calls = []
    st, out = ca.ask("payout split", data_dir=tmp_path, llm=lambda *a: calls.append(a) or "x", use_ai=False)
    assert out["mode"] == "search" and "90 percent" in out["answer"] and not calls and not out["answer"].startswith("No AI key")
    st, out = ca.ask("payout split", data_dir=tmp_path, llm=lambda *a: calls.append(a) or "x")
    assert out["mode"] == "ai" and len(calls) == 1
    ca._ASKED.clear()
