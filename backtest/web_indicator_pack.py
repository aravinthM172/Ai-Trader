"""
Indicator / strategy pack from the 2026-10-22 web scrape (owner: "all strategies A to Z, all indicators, don't leave anything").

Sources: StockCharts ChartSchool indicator list + "trading strategies and models", Wikipedia Category:Technical indicators,
TradingView community favourites (LazyBear squeeze, SSL + QQE, UT Bot), BabyPips / Forex Factory system lists, Raschke /
Connors "Street Smarts" (Holy Grail, 80-20, Momentum Pinball, Turtle Soup).  Only what strategy_round7.rules and the
all_pairs_verified families do NOT already test.  Same contract as strategy_round7.rules: name -> (buy, sell, 'T' | 'M'),
every array at bar j uses bars <= j only; the grid exits (stop / target in ATR) are applied by fam_webpack.

Not codeable as fixed rules (left out on purpose): harmonic patterns, Elliott waves, Wyckoff phases, Gann angles (subjective);
volume indicators (OBV, MFI, CMF, A/D, force index, VWAP-volume) -- the CFD data has no real volume; breadth / put-call /
Hindenburg (need market-wide data); pre-holiday effect (needs an exchange calendar per market).
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from backtest import all_pairs_verified as ap
from backtest import full_reassessment as fr
from backtest import strategy_round5 as r5
from backtest import strategy_round7 as r7
from backtest.btc_strategies import base_atr
from backtest.strategy_round7 import cross_up, ema, hi, lo, prev, rsi, sma, wilder


def wma(x, n):
    w = np.arange(1, n + 1, dtype=float)
    return pd.Series(x).rolling(n).apply(lambda v: np.dot(v, w) / w.sum(), raw=True).to_numpy()


def roc(x, n):
    return 100 * (x / prev(x, n) - 1)


def stoch(x, n):
    s = pd.Series(x)
    mn, mx = s.rolling(n).min(), s.rolling(n).max()
    return ((s - mn) / (mx - mn).replace(0, np.nan)).to_numpy()


def _flip_line(c, up_stop, dn_stop):
    """ATR-trailing-stop style line: long while close stays above the trailing long stop, short while below the short stop."""
    n = len(c)
    d = np.zeros(n)
    line = np.full(n, np.nan)
    for j in range(1, n):
        if not (np.isfinite(up_stop[j]) and np.isfinite(dn_stop[j])):
            continue
        if d[j - 1] >= 0:
            prev_line = line[j - 1] if d[j - 1] > 0 and np.isfinite(line[j - 1]) else up_stop[j]
            ln = max(up_stop[j], prev_line) if d[j - 1] > 0 else up_stop[j]
            if c[j] < ln:
                d[j], line[j] = -1, dn_stop[j]
            else:
                d[j], line[j] = 1, ln
        else:
            ln = min(dn_stop[j], line[j - 1]) if np.isfinite(line[j - 1]) else dn_stop[j]
            if c[j] > ln:
                d[j], line[j] = 1, up_stop[j]
            else:
                d[j], line[j] = -1, ln
    return d


def _turns(d):
    pd_ = np.concatenate([[0], d[:-1]])
    return (d > 0) & (pd_ <= 0), (d < 0) & (pd_ >= 0)


def rules(o, h, l, c, times=None) -> dict:
    A = base_atr(h, l, c, 14)
    e13, e20, e200 = ema(c, 13), ema(c, 20), ema(c, 200)
    s200 = sma(c, 200)
    up, dn = c > e200, c < e200
    med = (h + l) / 2
    R = {}
    X = lambda a, b: (cross_up(a, b), cross_up(b, a))

    # --- moving-average families
    dema = lambda n: 2 * ema(c, n) - ema(ema(c, n), n)
    tema = lambda n: 3 * ema(c, n) - 3 * ema(ema(c, n), n) + ema(ema(ema(c, n), n), n)
    zlema = lambda n: ema(c + (c - prev(c, (n - 1) // 2)), n)
    R["dema_20_50_cross"] = (*X(dema(20), dema(50)), "T")
    R["tema_20_50_cross"] = (*X(tema(20), tema(50)), "T")
    R["zlema_20_50_cross"] = (*X(zlema(20), zlema(50)), "T")
    rib = [ema(c, n) for n in (8, 13, 21, 34, 55)]
    bull = np.all([rib[k] > rib[k + 1] for k in range(4)], axis=0)
    bear = np.all([rib[k] < rib[k + 1] for k in range(4)], axis=0)
    R["ma_ribbon_align"] = (bull & ~prev(bull.astype(float)).astype(bool), bear & ~prev(bear.astype(float)).astype(bool), "T")
    smma = lambda x, n: wilder(x, n)
    jaw, teeth, lips = prev(smma(med, 13), 8), prev(smma(med, 8), 5), prev(smma(med, 5), 3)
    ab, ad = (lips > teeth) & (teeth > jaw), (lips < teeth) & (teeth < jaw)
    R["alligator_awake"] = (ab & ~prev(ab.astype(float)).astype(bool), ad & ~prev(ad.astype(float)).astype(bool), "T")
    md = 0.0
    mg = np.full(len(c), np.nan)
    for j in range(len(c)):                     # McGinley dynamic, 14
        md = c[j] if j == 0 or not np.isfinite(md) else md + (c[j] - md) / (14 * (c[j] / md) ** 4)
        mg[j] = md
    R["mcginley_cross"] = (*X(c, mg), "T")
    R["gann_hilo_flip"] = (*_turns(np.where(c > prev(sma(h, 3)), 1, np.where(c < prev(sma(l, 3)), -1, 0)).astype(float)), "T")
    ssl_d = np.zeros(len(c))
    sh, sl_ = sma(h, 10), sma(l, 10)
    for j in range(1, len(c)):
        ssl_d[j] = 1 if c[j] > sh[j] else -1 if c[j] < sl_[j] else ssl_d[j - 1]
    R["ssl_channel_flip"] = (*_turns(ssl_d), "T")

    # --- trailing-stop flips (UT Bot, Chandelier, ATR trailing stop)
    A10 = base_atr(h, l, c, 10)
    R["ut_bot_flip"] = (*_turns(_flip_line(c, c - 1 * A10, c + 1 * A10)), "T")
    A22 = base_atr(h, l, c, 22)
    R["chandelier_flip"] = (*_turns(_flip_line(c, hi(h, 22) - 3 * A22, lo(l, 22) + 3 * A22)), "T")
    R["atr_trailing_3_flip"] = (*_turns(_flip_line(c, c - 3 * A, c + 3 * A)), "T")

    # --- momentum oscillators
    ao = sma(med, 5) - sma(med, 34)
    R["awesome_osc_zero"] = (*X(ao, 0 * c), "T")
    rcma = lambda a, b: sma(roc(c, a), b)
    kst = rcma(10, 10) + 2 * rcma(15, 10) + 3 * rcma(20, 10) + 4 * rcma(30, 15)
    R["kst_signal_cross"] = (*X(kst, sma(kst, 9)), "T")
    mom = c - prev(c)
    tsi = 100 * ema(ema(mom, 25), 13) / ema(ema(np.abs(mom), 25), 13)
    R["tsi_signal_cross"] = (*X(tsi, ema(tsi, 7)), "T")
    cop = wma(roc(c, 14) + roc(c, 11), 10)
    R["coppock_turn"] = ((cop < 0) & (cop > prev(cop)) & (prev(cop) <= prev(cop, 2)),
                         (cop > 0) & (cop < prev(cop)) & (prev(cop) >= prev(cop, 2)), "T")
    macd = ema(c, 23) - ema(c, 50)
    st1 = 100 * pd.Series(stoch(macd, 10)).ewm(alpha=0.5, adjust=False).mean().to_numpy()
    stc = 100 * pd.Series(stoch(st1, 10)).ewm(alpha=0.5, adjust=False).mean().to_numpy()
    R["schaff_trend_cycle"] = (cross_up(stc, 25 + 0 * c), cross_up(75 + 0 * c, stc), "T")
    v = 2 * np.nan_to_num(stoch(med, 10)) - 1
    v = pd.Series(v).ewm(alpha=0.33, adjust=False).mean().clip(-0.999, 0.999).to_numpy()
    fish = pd.Series(0.5 * np.log((1 + v) / (1 - v))).ewm(alpha=0.5, adjust=False).mean().to_numpy()
    R["fisher_transform_cross"] = (*X(fish, prev(fish)), "T")
    macdv = 100 * (ema(c, 12) - ema(c, 26)) / base_atr(h, l, c, 26)
    R["macd_v_50"] = (cross_up(macdv, 50 + 0 * c), cross_up(-50 + 0 * c, macdv), "T")
    r14 = rsi(c, 14)
    rs = ema(r14, 5)
    dar = wilder(wilder(np.abs(rs - prev(rs)), 27), 27) * 4.236
    qd = np.zeros(len(c))
    tr = np.full(len(c), np.nan)
    for j in range(1, len(c)):
        if not np.isfinite(dar[j]):
            continue
        lo_b, hi_b = rs[j] - dar[j], rs[j] + dar[j]
        t0 = tr[j - 1] if np.isfinite(tr[j - 1]) else lo_b
        if qd[j - 1] >= 0:
            tr[j] = max(lo_b, t0) if rs[j - 1] > t0 else lo_b
            qd[j] = -1 if rs[j] < tr[j] else 1
            if qd[j] < 0:
                tr[j] = hi_b
        else:
            tr[j] = min(hi_b, t0) if rs[j - 1] < t0 else hi_b
            qd[j] = 1 if rs[j] > tr[j] else -1
            if qd[j] > 0:
                tr[j] = lo_b
    R["qqe_flip"] = (*_turns(qd), "T")
    pdi, mdi, adx = r7.dmi(h, l, c)
    R["adx_rising_20"] = (cross_up(adx, 20 + 0 * c) & (pdi > mdi), cross_up(adx, 20 + 0 * c) & (mdi > pdi), "T")
    sl = (sma(c, 20) - prev(sma(c, 20), 5)) / A
    xs = pd.Series(np.arange(len(c), dtype=float))
    r2 = pd.Series(c).rolling(50).corr(xs).to_numpy() ** 2
    lt = (r2 > 0.6) & (sl > 0)
    st_ = (r2 > 0.6) & (sl < 0)
    R["linreg_r2_trend"] = (lt & ~prev(lt.astype(float)).astype(bool), st_ & ~prev(st_.astype(float)).astype(bool), "T")
    chop = 100 * np.log10(pd.Series(base_atr(h, l, c, 1)).rolling(14).sum().to_numpy() /
                          (hi(h, 14) - lo(l, 14))) / np.log10(14)
    was = pd.Series(chop > 61.8).rolling(10).max().to_numpy() > 0
    R["chop_breakout"] = ((chop < 38.2) & was & (e20 > prev(e20)), (chop < 38.2) & was & (e20 < prev(e20)), "T")

    # --- volatility squeeze / range breakouts
    sd20 = pd.Series(c).rolling(20).std(ddof=0).to_numpy()
    bbu, bbl = sma(c, 20) + 2 * sd20, sma(c, 20) - 2 * sd20
    kcu, kcl = ema(c, 20) + 1.5 * A, ema(c, 20) - 1.5 * A
    sq = (bbu < kcu) & (bbl > kcl)
    fired = prev(sq.astype(float)).astype(bool) & ~sq
    mval = c - ((hi(h, 20) + lo(l, 20)) / 2 + sma(c, 20)) / 2
    mlin = pd.Series(mval).rolling(20).apply(lambda y: np.polyfit(np.arange(20), y, 1)[1] + 19 * np.polyfit(np.arange(20), y, 1)[0], raw=True).to_numpy()
    R["ttm_squeeze_fire"] = (fired & (mlin > 0), fired & (mlin < 0), "T")
    bw = (bbu - bbl) / sma(c, 20)
    low_bw = bw <= pd.Series(bw).rolling(120).min().to_numpy() * 1.05
    recent = pd.Series(low_bw).rolling(10).max().to_numpy() > 0
    R["bb_squeeze_breakout"] = (recent & cross_up(c, bbu), recent & cross_up(bbl, c), "T")
    rng = h - l
    nr7 = rng <= pd.Series(rng).rolling(7).min().to_numpy()
    R["nr7_breakout"] = (prev(nr7.astype(float)).astype(bool) & (c > prev(h)), prev(nr7.astype(float)).astype(bool) & (c < prev(l)), "T")
    R["atr_band_breakout"] = (cross_up(c, sma(c, 20) + 2 * A), cross_up(sma(c, 20) - 2 * A, c), "T")
    R["donchian10_breakout"] = (c > prev(hi(h, 10)), c < prev(lo(l, 10)), "T")
    tk, kj = (hi(h, 9) + lo(l, 9)) / 2, (hi(h, 26) + lo(l, 26)) / 2
    sa, sb = prev((tk + kj) / 2, 26), prev((hi(h, 52) + lo(l, 52)) / 2, 26)
    top, bot = np.fmax(sa, sb), np.fmin(sa, sb)
    R["ichimoku_cloud_break"] = (cross_up(c, top) & (tk > kj), cross_up(bot, c) & (tk < kj), "T")
    upf = (prev(h, 2) > prev(h, 4)) & (prev(h, 2) > prev(h, 3)) & (prev(h, 2) > prev(h, 1)) & (prev(h, 2) > h)
    dnf = (prev(l, 2) < prev(l, 4)) & (prev(l, 2) < prev(l, 3)) & (prev(l, 2) < prev(l, 1)) & (prev(l, 2) < l)
    lastup = pd.Series(np.where(upf, prev(h, 2), np.nan)).ffill().to_numpy()
    lastdn = pd.Series(np.where(dnf, prev(l, 2), np.nan)).ffill().to_numpy()
    R["fractal_breakout"] = (cross_up(c, lastup) & (ao > 0), cross_up(lastdn, c) & (ao < 0), "T")

    # --- classic named setups
    K = sma(100 * np.nan_to_num(stoch(c, 14)), 3)
    macd12 = ema(c, 12) - ema(c, 26)
    R["moving_momentum"] = ((sma(c, 20) > sma(c, 150)) & cross_up(K, 20 + 0 * c) & (macd12 > ema(macd12, 9)),
                            (sma(c, 20) < sma(c, 150)) & cross_up(80 + 0 * c, K) & (macd12 < ema(macd12, 9)), "T")
    gr_b = (adx > 30) & (adx > prev(adx)) & (pdi > mdi) & (prev(l) <= prev(e20)) & (c > prev(h))
    gr_s = (adx > 30) & (adx > prev(adx)) & (mdi > pdi) & (prev(h) >= prev(e20)) & (c < prev(l))
    R["holy_grail"] = (gr_b, gr_s, "T")
    R["stochastic_pop"] = (cross_up(K, 80 + 0 * c) & (adx < 20), cross_up(20 + 0 * c, K) & (adx < 20), "T")
    tpx = (h + l + c) / 3
    mad = lambda n: pd.Series(tpx).rolling(n).apply(lambda v: np.mean(np.abs(v - v.mean())), raw=True).to_numpy()
    cci20, cci100 = (tpx - sma(tpx, 20)) / (0.015 * mad(20)), (tpx - sma(tpx, 100)) / (0.015 * mad(100))
    R["cci_correction"] = ((cci100 > 0) & cross_up(cci20, -100 + 0 * c), (cci100 < 0) & cross_up(100 + 0 * c, cci20), "M")
    eb, er = h - e13, l - e13
    R["elder_ray"] = ((e13 > prev(e13)) & (er < 0) & (er > prev(er)), (e13 < prev(e13)) & (eb > 0) & (eb < prev(eb)), "M")

    # --- mean reversion (Connors and friends)
    streak = np.zeros(len(c))
    for j in range(1, len(c)):
        streak[j] = (max(streak[j - 1], 0) + 1) if c[j] > c[j - 1] else (min(streak[j - 1], 0) - 1) if c[j] < c[j - 1] else 0
    pr = pd.Series(roc(c, 1)).rolling(100).apply(lambda v: (v[:-1] < v[-1]).mean() * 100, raw=True).to_numpy()
    crsi = (rsi(c, 3) + rsi(streak, 2) + pr) / 3
    R["connors_rsi"] = ((crsi < 10) & (c > s200), (crsi > 90) & (c < s200), "M")
    srsi = sma(np.nan_to_num(stoch(r14, 14)), 3)
    R["stoch_rsi"] = (cross_up(srsi, 0.2 + 0 * c) & up, cross_up(0.8 + 0 * c, srsi) & dn, "M")
    bp = c - np.fmin(l, prev(c))
    trr = np.fmax(h, prev(c)) - np.fmin(l, prev(c))
    avg = lambda n: pd.Series(bp).rolling(n).sum().to_numpy() / pd.Series(trr).rolling(n).sum().to_numpy()
    uo = 100 * (4 * avg(7) + 2 * avg(14) + avg(28)) / 7
    R["ultimate_osc"] = (cross_up(uo, 30 + 0 * c), cross_up(70 + 0 * c, uo), "M")
    R["connors_rsi4_25"] = ((rsi(c, 4) < 25) & (c > s200), (rsi(c, 4) > 75) & (c < s200), "M")
    R["double_7s"] = ((c <= lo(c, 7)) & (c > s200), (c >= hi(c, 7)) & (c < s200), "M")
    lbr = rsi(roc(c, 1), 3)
    R["momentum_pinball"] = ((lbr < 30) & up, (lbr > 70) & dn, "M")
    rr = np.where(h > l, (prev(o) - prev(l)) / np.where(prev(h) > prev(l), prev(h) - prev(l), np.nan), np.nan)
    rc = (prev(c) - prev(l)) / np.where(prev(h) > prev(l), prev(h) - prev(l), np.nan)
    R["raschke_80_20"] = ((rr >= 0.8) & (rc <= 0.2) & (l < prev(l)) & (c > prev(l)),
                          (rr <= 0.2) & (rc >= 0.8) & (h > prev(h)) & (c < prev(h)), "M")
    R["key_reversal"] = ((l < prev(l)) & (c > prev(c)) & (c > o) & up, (h > prev(h)) & (c < prev(c)) & (c < o) & dn, "M")
    R["outside_bar_reversal"] = ((h > prev(h)) & (l < prev(l)) & (c > prev(h)), (h > prev(h)) & (l < prev(l)) & (c < prev(l)), "T")
    mi = pd.Series(ema(h - l, 9) / ema(ema(h - l, 9), 9)).rolling(25).sum().to_numpy()
    bulge = pd.Series(mi > 27).rolling(20).max().to_numpy() > 0
    R["mass_index_bulge"] = (bulge & cross_up(26.5 + 0 * c, mi) & (e20 < prev(e20, 10)),
                             bulge & cross_up(26.5 + 0 * c, mi) & (e20 > prev(e20, 10)), "M")
    gap = (o - prev(c)) / A
    R["gap_fade"] = ((gap < -0.5) & (c > o), (gap > 0.5) & (c < o), "M")
    hi_d = (h - l) > 0
    R["rei_extreme"] = (cross_up(-60 + 0 * c, _rei(h, l, c)) & hi_d, cross_up(_rei(h, l, c), 60 + 0 * c) & hi_d, "M")
    if times is not None and len(times) > 2 and pd.Series(times).diff().median() >= pd.Timedelta(hours=20):
        t = pd.DatetimeIndex(times)
        m = t.to_period("M")
        tom = np.append(m[1:] != m[:-1], False)        # last daily bar of each month (signal at its close)
        R["turn_of_month_buy"] = (tom, np.zeros(len(c), bool), "M")
    return R


def _rei(h, l, c):
    """DeMark range expansion index (8)."""
    d1 = h - prev(h, 2)
    d2 = l - prev(l, 2)
    ok1 = (h >= prev(l, 5)) | (h >= prev(l, 6)) | (prev(h, 2) >= prev(c, 7)) | (prev(h, 2) >= prev(c, 8))
    ok2 = (l <= prev(h, 5)) | (l <= prev(h, 6)) | (prev(l, 2) <= prev(c, 7)) | (prev(l, 2) <= prev(c, 8))
    num = np.where(ok1 & ok2, d1 + d2, 0.0)
    s = pd.Series(num).rolling(8).sum().to_numpy()
    a = pd.Series(np.abs(d1) + np.abs(d2)).rolling(8).sum().to_numpy()
    return 100 * s / np.where(a > 0, a, np.nan)


def fam_webpack(df, tf, cf):
    """Same loop as all_pairs_verified.fam_grid, with this pack's rules."""
    res = {}
    pieces = [df] if tf == "D1" else [p for p in fr.segments(df) if len(p) > 300]
    for p in pieces:
        p = p.reset_index(drop=True)
        o, h, l, c = (p[k].to_numpy(float) for k in ("open", "high", "low", "close"))
        A = base_atr(h, l, c, 14)
        with np.errstate(all="ignore"):
            rs = rules(o, h, l, c, p.time.dt.tz_localize(None) if p.time.dt.tz is not None else p.time)
        for name, (buy, sell, _k) in rs.items():
            buy, sell = np.nan_to_num(np.asarray(buy, float)) > 0, np.nan_to_num(np.asarray(sell, float)) > 0
            buy, sell = buy & ~np.concatenate([[False], buy[:-1]]), sell & ~np.concatenate([[False], sell[:-1]])
            for sl, tp in ap.EXITS[tf]:
                s = r5._put(r5._sig(len(c)), buy, sell, c - sl * A, c + sl * A, c + tp * A, c - tp * A)
                t = r5.simulate_piece(p, dict(s, hold=ap.HOLD[tf]), dict(cost_frac=cf, swap_long=0.0, swap_short=0.0))
                if len(t):
                    res.setdefault(f"{name} sl{sl:g} tp{tp:g}", []).append(t)
    return {k: pd.concat(v, ignore_index=True) for k, v in res.items()}
