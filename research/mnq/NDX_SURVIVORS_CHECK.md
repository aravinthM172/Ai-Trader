# Check of the 4 Nasdaq futures "survivors" (2026-10-25)

These are the rules the earlier futures sweep kept (`backtest/futures_candidate_check.py`; trades in
`reports/futures_candidate_trades.pkl`):
- H2 Bollinger breakout, stop 1 / target 3 ATR
- M30 gap continuation, stop 2 / target 3 ATR
- buy before FOMC days
- H1 Wyckoff SOS

H4 Heikin-Ashi is also shown. All are MNQ long only.

**Why there is no locked test:** the rules were picked from more than 72,000 variants tested on the full 2010–2026
history, so no untouched data remains. These checks replace it.

## 1. Luck test: what the search finds in markets with no edge

| Long rules on | Variants | Best "unseen" t |
|---|---|---|
| Nasdaq (survivors' market) | 5,718 | 3.30 |
| S&P 500 | 5,713 | 3.27 |
| Silver | 5,715 | 3.63 |
| Gold | 5,714 | 3.22 |
| Oil | 5,711 | 2.61 |

The survivors' t-values (2.3–3.3) equal the best draws in markets with no edge.

## 2. The same rules on the most similar markets

| Rule | Nasdaq unseen R (t) | S&P 500 unseen R (t) | Dow unseen R (t) |
|---|---|---|---|
| H2 Bollinger 1/3 | +0.149 (2.27) | −0.003 (−0.05) | −0.065 (−0.93) |
| M30 gap 2/3 | +0.332 (3.04) | +0.063 (0.62) | – |
| H4 Heikin-Ashi 1/6 | +0.127 (2.29) | +0.000 (0.01) | −0.054 (−0.90) |

The rules don't carry over to markets that move almost the same way. Nasdaq's stronger 2018–26 rise is the more
likely source.

## 3. Stability over time (R per trade)

| Rule | 2010–2017 | 2018–2021 | 2022–2026 | Last 12 months |
|---|---|---|---|---|
| H2 Bollinger | +0.040 (t 0.6) | +0.139 | +0.167 | +0.002 (t 0.0) |
| M30 gap | −0.103 | +0.328 | +0.269 | +0.154 (t 0.6) |
| H4 Heikin-Ashi | +0.081 | +0.169 | +0.113 | +0.090 (t 0.7) |
| Pre-FOMC | +0.001 | +0.030 | +0.055 | −0.011 |
| Wyckoff SOS | +0.060 (19 trades) | +0.204 (10) | +0.116 (11) | +0.085 (6) |

Little or nothing before 2018, and flat in the latest year.

## 4. FundedNext Rapid Pro 50K, best combination

This is the H2 Bollinger + M30 gap + pre-FOMC + Wyckoff rules, one position at a time, $250 risk, 2018+, 10,000-path
bootstrap. It counts closed trades only, so it is optimistic.

| | Pass | Breach | EV per purchase |
|---|---|---|---|
| As found (+0.171 R / trade) | 49.0 % | 24.6 % | +$450 |
| Zero-edge copy | 13.7 % | 66.6 % | −$91 |

The difference only shows that the challenge result rests on that in-sample average. It does not show the average is
real, because the average was the thing selected for.

## Verdict

**Not validated.**
- The luck test shows the survivors are no stronger than chance.
- The rules fail on S&P 500 and Dow.
- They are weak before 2018 and flat in the last 12 months.

The only remaining independent evidence would be new data from after 2026-10-16, and forward trading is outside this
project's scope. Do not buy a futures challenge on these rules.
