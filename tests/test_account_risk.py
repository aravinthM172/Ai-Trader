from risk import account_risk as ar


def pos(symbol="XAUUSD", side="BUY", vol=0.01, entry=4000.0, sl=3980.0, profit=0.0, ticket=1):
    return {"symbol": symbol, "type": side, "volume": vol, "price_open": entry, "sl": sl, "profit": profit, "ticket": ticket}


def vpu100(symbol, side, price):                               # gold: $100 per lot per $1
    return 100.0


KW = dict(base=15000, max_frac=0.025)                          # room = $375


def test_position_risk_is_loss_to_stop_or_floating_loss():
    assert ar.position_risk(pos(), 100) == 20                  # $20 move x 0.01 lot x $100
    assert ar.position_risk(pos(profit=-35), 100) == 35        # gapped past the stop: floating loss counts
    assert ar.position_risk(pos(side="SELL", entry=4000, sl=4030), 100) == 30
    assert ar.position_risk(pos(sl=4010), 100) == 0            # stop in profit: nothing at risk
    assert ar.position_risk(pos(sl=0), 100) is None


def test_bots_and_hand_trades_add_up_against_one_cap():
    ok, why, retry = ar.check([pos(vol=0.05)], vpu100, new_risk=50, symbol="ETHUSD", side="BUY", **KW)
    assert ok and not retry                                     # $100 + $50 of $375
    ok, why, retry = ar.check([pos(vol=0.15, ticket=i) for i in range(1, 4)], vpu100, new_risk=50, symbol="ETHUSD",
                              side="BUY", **KW)
    assert not ok and not retry and "account open risk $900" in why


def test_cap_counts_the_new_trade():
    book = [pos(vol=0.16)]                                     # $320
    assert ar.check(book, vpu100, new_risk=50, symbol="X", side="BUY", **KW)[0]
    assert not ar.check(book, vpu100, new_risk=60, symbol="X", side="BUY", **KW)[0]


def test_open_trade_without_stop_blocks_and_unvalued_retries():
    ok, why, retry = ar.check([pos(sl=0, ticket=7)], vpu100, new_risk=10, symbol="X", side="BUY", **KW)
    assert not ok and not retry and "#7 has no stop loss" in why
    ok, why, retry = ar.check([pos()], lambda *a: None, new_risk=10, symbol="X", side="BUY", **KW)
    assert not ok and retry


def test_one_sided_cap_only_when_set():
    book = [pos(vol=0.05, ticket=i) for i in range(1, 4)]      # 3 gold buys, $300
    assert ar.check(book, vpu100, new_risk=50, symbol="XAUUSD", side="BUY", base=15000, max_frac=0.03)[0]
    ok, why, _ = ar.check(book, vpu100, new_risk=50, symbol="XAUUSD", side="BUY", base=15000, max_frac=0.03,
                          symbol_side_frac=0.02)
    assert not ok and "one-sided cap" in why
    assert ar.check(book, vpu100, new_risk=50, symbol="XAUUSD", side="SELL", base=15000, max_frac=0.03,
                    symbol_side_frac=0.02)[0]


def test_off_when_cap_or_base_is_zero():
    assert ar.check([pos(sl=0)], vpu100, new_risk=1e6, symbol="X", side="BUY", base=15000, max_frac=0)[0]
    assert ar.check([pos(sl=0)], vpu100, new_risk=1e6, symbol="X", side="BUY", base=0, max_frac=0.025)[0]


def test_settings_read_env(monkeypatch):
    monkeypatch.setenv("ACCOUNT_RISK_BASE", "15000")
    monkeypatch.setenv("ACCOUNT_MAX_OPEN_RISK", "0.02")
    monkeypatch.delenv("ACCOUNT_MAX_SYMBOL_SIDE_RISK", raising=False)
    assert ar.settings() == {"base": 15000.0, "max_frac": 0.02, "symbol_side_frac": 0.0}
