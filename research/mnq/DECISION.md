# MNQ research: final decision (2026-10-25)

Source of every number: `output/` files from `python -m research.mnq.run_research`, plus
`output/prop_zero_edge_benchmark.csv`. Strategy figures are for **1 MNQ per trade after base costs**. The locked test
runs from **2024-09-13 to 2026-10-16** (516 sessions), and it was run once, after the specifications were frozen.

## Bottom line

**None of the five strategies passed.** No strategy is validated, and none is recommended for a FundedNext Futures
challenge.

| | A 15-min ORB | B VWAP pullback | C PDH/PDL retest | D Gap continuation | E VWAP mean reversion |
|---|---|---|---|---|---|
| Frozen spec | 3-bar swing stop, **2.0 R** target (validation-selected) | **L = 5** (validation-selected) | **2-tick** retest tolerance (validation-selected) | **gap ≥ 0.75 ATR** (validation-selected) | baseline |
| Development R / trade | −0.025 | −0.046 | −0.298 | **+0.174** (87 trades) | −0.217 |
| Validation R / trade | **+0.098** | −0.041 | −0.164 | **+0.107** (27 trades) | −0.200 |
| **Locked test R / trade** | **+0.022** (p 0.34) | −0.004 | −0.015 | −0.006 (58 trades) | **−0.106** |
| Test net (1 MNQ) | −$266 | +$3,225 | −$41 | +$4 | −$1,870 |
| Test profit factor | 0.995 | 1.054 | 0.995 | 1.001 | 0.861 |
| Test at 2× costs | −$1,630 | +$1,759 (R < 0) | −$815 | −$151 | −$2,940 |
| Bootstrap p95 drawdown, test, 1 MNQ | $13,057 | $11,763 | $3,112 | $3,540 | $5,416 |

Configurations tried for selection: 13 in total (A 3, B 2, C 2, D 3, E 3). Robustness variants were reported only and
never used for selection.

## Answers

1. **Which strategies passed the untouched out-of-sample test?** None. Only A had a positive test expectancy
   (+0.022 R), and it is far from significant (p = 0.34; the Bonferroni bar is p < 0.01). Its profit factor is 0.995,
   and it loses money in dollars at 1 MNQ.
2. **Which failed, and why?**
   - **C and E** are negative in all three periods. E, mean reversion to VWAP in low ADX, loses −0.11 to −0.22 R per
     trade everywhere.
   - **B** is about zero to negative in every period. Its small positive test dollars come from a few large trades:
     without the top 5 % of trades it is −$13,863.
   - **D** looked good in development and validation, but on only 87 and 27 trades. On the locked test it is flat
     (−0.006 R, 58 trades); the 0.25 and 0.50 gap neighbours are flat or negative too.
   - **A** was negative in development and positive only in validation. On the test it is about zero, and negative
     after 1.5× costs.
3. **Profitable after realistic and stressed costs?** No. At 1.5× and 2× costs every strategy's test expectancy in R is
   ≤ +0.012 or negative. B's dollar total stays positive only because of trade-size effects, while its R is negative.
4. **Stable across years and regimes?** No.
   - A's yearly R flips between −0.15 and +0.14: positive in 2019, 2021, 2022, 2024 and 2025; negative in 2016–2018,
     2020, 2023 and 2026 to date.
   - Anchored walk-forward with yearly re-selection on earlier data is positive in 5 of 8 years for A, 4/8 for B,
     1/8 for C, 6/8 for D and 1/8 for E. D's positive years come from very few trades.
   - By volatility regime, A only works in the middle volatility tercile.
5. **Worst drawdowns:**
   - Observed on the test at 1 MNQ: A $8,275, B $8,018, D $2,059.
   - Bootstrap 95th percentile on the test: A $13,057, B $11,763, E $5,416.
   - At the $200 risk budget, every strategy's bootstrap p95 drawdown is far above the account's **$2,000** limit:
     A $5,752, B $10,543, D $1,242 (but D rejects 43 % of trades at that budget), C $6,652, E $17,777.
6. **Suitable for further consideration under Rapid Pro 50K?** None as a validated strategy.
   - The prop simulation of A gives a 31.8 % pass rate and +$309 per purchase at $200 risk (bootstrap of test days).
   - **But a zero-edge version of the same trades still shows +$45 per purchase** (`prop_zero_edge_benchmark.csv`).
     The fee caps the loss while payouts add upside, so the payout structure alone produces a positive "EV" for
     random trading.
   - A's extra EV comes from an insignificant test-period average. The historical-start pass rate is 38.9 % at $200.
   - At $100 risk nothing passes within the horizon. Up to 45 % of A's trades and 75 % of D's are rejected because one
     micro risks more than the budget.
7. **Remaining uncertainty:**
   - Pass and payout probabilities assume the 2024–26 test days repeat, and they depend on the proxy data (cash index
     with QQQ-volume VWAP, not CME MNQ), on assumed slippage, and on interpreting the "$50,100 lock" and payout timing.
   - The 95 % intervals in `prop_challenge_sim.csv` cover only resampling noise, not model error.
8. **What would reject a strategy, and did:**
   - Test expectancy ≤ 0 or not significant after multiple-testing correction.
   - Profit factor < 1.2.
   - Losses at 1.5× costs.
   - Profit that depends on the top 5 % of trades.
   - Negative development or validation results.
   - A drawdown distribution that breaches the $2,000 limit at a workable size.

   **Every strategy hit at least four of these.**

## Executed vs not executed

| Status | Items |
|---|---|
| **Executed** | Data checks; development, validation, frozen spec, single locked test for all 5 strategies; anchored walk-forward; cost stress 1.5× / 2×; target 1 R / 2 R; a wider stop; neighbouring settings; yearly and regime splits; top-trade dependence; block-bootstrap drawdowns and losing streaks; FundedNext Rapid Pro 50K simulation at $100–$300 risk (historical starts + 10,000 bootstrap paths per setting); a zero-edge benchmark; 8 unit tests (all pass) |
| **Not executed** | Tests on real CME MNQ/NQ prices and futures volume (not on disk; Databento `ohlcv-1m` would supply them); queue / partial-fill modelling; FundedNext's optional $1,000 daily-loss add-on; paper or demo trading (excluded by request) |
| **Verified** | Rapid Pro 50K rules (FundedNext help centre articles 17229677 and 17229713, updated 2026-09-30, checked 2026-10-25); MNQ tick and commission (FundedNext instrument data) |
| **Assumptions** | 1 tick of slippage on entries and on stop/flatten exits; targets fill exactly at the target; "locks at $50,100" read as the floor stops trailing there; payouts taken at the first eligible day end |

## Recommendation

Do not buy a futures challenge for these five strategies. If research continues:

1. Rerun this exact pipeline on real CME MNQ 1-minute data with volume (Databento `ohlcv-1m`, small cost). The proxy is
   a known limitation.
2. Treat any new idea the same way: pre-register it, freeze it, and use one locked test. A 10–15 % pass rate from
   noise alone is the bar to beat, along with the zero-edge EV of about +$45 per purchase.

The futures studies earlier today (memory: futures-backtest-2026-10-25) found the same thing: intraday MNQ rules at
prop-firm costs show no repeatable edge.
