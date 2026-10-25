# MNQ strategy research -- final report (generated 2026-10-25 19:13)

All numbers below were produced by `python -m research.mnq.run_research`; nothing is estimated by hand.

## Data
| check | value |
|---|---|
| price_minutes_total | 3638775 |
| duplicate_timestamps | 0 |
| bad_ohlc | 0 |
| sessions_in_range | 2775 |
| sessions_no_qqq_volume | 68 |
| sessions_too_few_minutes | 113 |
| early_close_sessions | 20 |
| rth_minutes_expected | 1008060 |
| rth_minutes_present | 1001852 |
| rth_minutes_missing_pct | 0.616 |
| minutes_without_qqq_volume_pct | 0.011 |
| zero_range_minutes_pct | 0.02 |
| sessions_used | 2594 |
| first_session | 2016-01-04 |
| last_session | 2026-10-16 |
| rth_close_vs_NQF_daily_return_corr | 0.9353 |
| NQF_comparison_days | 2589 |
| contract_rolls | not applicable: cash-index proxy (no back-adjustment, no roll jumps) |
| bid_ask | not available (OHLC only): spread + slippage modelled as ticks in config.costs |

Split by trading day: development 2016-01-04 - 2022-03-15 (1556), validation 2022-03-16 - 2024-09-13 (519), locked test 2024-09-16 - 2026-10-16 (519).

## Selection log
| strategy | configurations tried | frozen spec | decision |
|---|---|---|---|
| A | 3 | {"swing": 3, "rmult": 2.0} | adopted A_rmult2_swing3: best development R and beats the baseline on validation |
| B | 2 | {"L": 5, "rmult": 1.5} | adopted B_L5_rmult1.5: best development R and beats the baseline on validation |
| C | 2 | {"tol_ticks": 2, "rmult": 1.5} | adopted C_rmult1.5_tol_ticks2: best development R and beats the baseline on validation |
| D | 3 | {"gap": 0.75, "max_atr": 0.75, "rmult": 1.5} | adopted D_gap0.75_max_atr0.75_rmult1.5: best development R and beats the baseline on validation |
| E | 3 | {"adx": 20.0, "k": 2.0} | kept baseline (best on development) |

Total configurations evaluated for selection: 13.

## Frozen specifications by period (1 MNQ per trade, after base costs)
| strategy | period | trades | long | short | win % | net profit $ | profit factor | avg trade $ | expectancy R | p (mean R>0) | max drawdown $ | longest losing streak | trades / month | worst day $ | worst month $ | top 5 % trades share of net % |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| A | development | 1544 | 809 | 735 | 38.3 | -803 | 0.987 | -0.52 | -0.025 | 0.789 | 4,841 | 14 | 20.84 | -406 | -1,582 | nan |
| A | validation | 516 | 269 | 247 | 41.3 | 7,643 | 1.199 | 14.81 | 0.098 | 0.045 | 2,512 | 10 | 20.88 | -578 | -695 | 139.6 |
| A | test | 519 | 268 | 251 | 40.1 | -266 | 0.995 | -0.51 | 0.022 | 0.343 | 8,275 | 11 | 21 | -737 | -3,439 | nan |
| B | development | 1819 | 1013 | 806 | 42.8 | 327 | 1.005 | 0.18 | -0.045 | 0.966 | 5,634 | 13 | 24.55 | -510 | -1,833 | 7,659.5 |
| B | validation | 616 | 325 | 291 | 41.1 | -1,670 | 0.964 | -2.71 | -0.041 | 0.82 | 4,010 | 9 | 24.92 | -533 | -1,382 | nan |
| B | test | 611 | 341 | 270 | 44.4 | 3,225 | 1.054 | 5.28 | -0.004 | 0.54 | 8,018 | 9 | 24.72 | -758 | -2,994 | 529.9 |
| C | development | 664 | 384 | 280 | 34.2 | -2,980 | 0.685 | -4.49 | -0.298 | 1 | 3,279 | 16 | 8.96 | -143 | -439 | nan |
| C | validation | 224 | 123 | 101 | 36.2 | -999 | 0.825 | -4.46 | -0.164 | 0.986 | 1,756 | 12 | 9.06 | -139 | -343 | nan |
| C | test | 223 | 132 | 91 | 41.7 | -41 | 0.995 | -0.18 | -0.015 | 0.575 | 1,802 | 8 | 9.02 | -626 | -646 | nan |
| D | development | 87 | 39 | 48 | 54 | 2,894 | 1.679 | 33.27 | 0.174 | 0.068 | 997 | 6 | 1.17 | -312 | -494 | 65.2 |
| D | validation | 27 | 13 | 14 | 55.6 | 1,012 | 1.533 | 37.47 | 0.107 | 0.295 | 725 | 4 | 1.09 | -280 | -307 | 78.8 |
| D | test | 58 | 34 | 24 | 48.3 | 4 | 1.001 | 0.06 | -0.006 | 0.518 | 2,059 | 5 | 2.35 | -417 | -669 | 50,956.7 |
| E | development | 1400 | 670 | 730 | 31.4 | -3,204 | 0.809 | -2.29 | -0.217 | 1 | 3,262 | 21 | 18.89 | -215 | -387 | nan |
| E | validation | 469 | 231 | 238 | 32 | -1,572 | 0.845 | -3.35 | -0.2 | 0.998 | 2,486 | 18 | 18.98 | -177 | -627 | nan |
| E | test | 390 | 194 | 196 | 33.3 | -1,870 | 0.861 | -4.79 | -0.106 | 0.906 | 2,584 | 9 | 15.78 | -1,124 | -549 | nan |

## Screening verdict (locked test)
| strategy | name | test expectancy > 0 | test p < 0.01 (Bonferroni) | test PF >= 1.20 | test > 0 at 1.5x costs | test > 0 at 2x costs | test > 0 without top 5 % trades | development > 0 | validation > 0 | bootstrap p95 DD @$200 < $1,000 | PASS | test R | test PF | test p | bootstrap p95 DD @$200 (test) | prop pass % @$200 (test bootstrap) | EV per purchase @$200 $ |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| A | 15-min ORB | True | False | False | False | False | False | False | True | False | False | 0.022 | 0.995 | 0.343 | 5,752 | 31.8 | 309 |
| B | VWAP trend pullback | False | False | False | True | True | False | False | False | False | False | -0.004 | 1.054 | 0.54 | 10,543 | 5.8 | -114 |
| C | PDH/PDL breakout-retest | False | False | False | False | False | False | False | False | False | False | -0.015 | 0.995 | 0.575 | 6,652 | 9.8 | -62 |
| D | Opening gap continuation | False | False | False | False | False | False | True | True | False | False | -0.006 | 1.001 | 0.518 | 1,242 | 0 | -150 |
| E | VWAP mean reversion | False | False | False | False | False | False | False | False | False | False | -0.106 | 0.861 | 0.906 | 17,777 | 10.8 | -136 |

## Cost stress and stop / target variations (frozen spec)
| strategy | variation | period | trades | expectancy R | net profit $ | profit factor |
|---|---|---|---|---|---|---|
| A | costs x1.5 | development | 1544 | -0.055 | -2,879 | 0.955 |
| A | costs x1.5 | validation | 516 | 0.087 | 7,037 | 1.181 |
| A | costs x1.5 | test | 519 | 0.012 | -995 | 0.982 |
| A | costs x2.0 | development | 1544 | -0.079 | -4,812 | 0.926 |
| A | costs x2.0 | validation | 516 | 0.074 | 6,300 | 1.161 |
| A | costs x2.0 | test | 519 | 0.004 | -1,630 | 0.971 |
| A | target 1.0 R | development | 1544 | -0.086 | -7,843 | 0.854 |
| A | target 1.0 R | validation | 516 | 0.077 | 6,633 | 1.219 |
| A | target 1.0 R | test | 519 | 0.028 | 448 | 1.01 |
| A | target 2.0 R | development | 1544 | -0.025 | -803 | 0.987 |
| A | target 2.0 R | validation | 516 | 0.098 | 7,643 | 1.199 |
| A | target 2.0 R | test | 519 | 0.022 | -266 | 0.995 |
| A | stop +1 tick wider | development | 1544 | -0.019 | -142 | 0.998 |
| A | stop +1 tick wider | validation | 516 | 0.098 | 7,782 | 1.203 |
| A | stop +1 tick wider | test | 519 | 0.02 | -381 | 0.993 |
| A | neighbour A_rmult1.5_swing3 | test (report only) | 519 | 0.058 | 3,256 | 1.062 |
| A | neighbour A_rmult1.5_swing1 | test (report only) | 519 | -0.054 | -3,264 | 0.905 |
| B | costs x1.5 | development | 1815 | -0.073 | -2,331 | 0.967 |
| B | costs x1.5 | validation | 616 | -0.053 | -2,569 | 0.946 |
| B | costs x1.5 | test | 611 | -0.012 | 2,492 | 1.041 |
| B | costs x2.0 | development | 1812 | -0.098 | -4,583 | 0.936 |
| B | costs x2.0 | validation | 616 | -0.063 | -3,359 | 0.93 |
| B | costs x2.0 | test | 611 | -0.02 | 1,759 | 1.029 |
| B | target 1.0 R | development | 1901 | -0.072 | -1,135 | 0.982 |
| B | target 1.0 R | validation | 649 | -0.045 | -1,865 | 0.957 |
| B | target 1.0 R | test | 649 | -0.009 | 3,357 | 1.06 |
| B | target 2.0 R | development | 1778 | -0.027 | 2,938 | 1.041 |
| B | target 2.0 R | validation | 602 | -0.015 | 911 | 1.019 |
| B | target 2.0 R | test | 594 | -0.044 | -616 | 0.99 |
| B | stop +1 tick wider | development | 1811 | -0.044 | -20 | 1 |
| B | stop +1 tick wider | validation | 616 | -0.041 | -1,611 | 0.966 |
| B | stop +1 tick wider | test | 611 | -0.004 | 3,209 | 1.053 |
| B | neighbour B_L3_rmult1.5 | test (report only) | 650 | 0.024 | 1,764 | 1.033 |
| C | costs x1.5 | development | 664 | -0.355 | -3,876 | 0.619 |
| C | costs x1.5 | validation | 224 | -0.212 | -1,440 | 0.76 |
| C | costs x1.5 | test | 223 | -0.041 | -283 | 0.965 |
| C | costs x2.0 | development | 664 | -0.408 | -4,809 | 0.56 |
| C | costs x2.0 | validation | 224 | -0.245 | -1,734 | 0.721 |
| C | costs x2.0 | test | 223 | -0.094 | -815 | 0.904 |
| C | target 1.0 R | development | 664 | -0.269 | -2,882 | 0.647 |
| C | target 1.0 R | validation | 224 | -0.204 | -1,543 | 0.699 |
| C | target 1.0 R | test | 223 | -0.022 | 152 | 1.023 |
| C | target 2.0 R | development | 664 | -0.323 | -3,412 | 0.674 |
| C | target 2.0 R | validation | 224 | -0.212 | -1,135 | 0.817 |
| C | target 2.0 R | test | 223 | 0.005 | -81 | 0.991 |
| C | stop +1 tick wider | development | 664 | -0.292 | -3,040 | 0.686 |
| C | stop +1 tick wider | validation | 224 | -0.154 | -1,079 | 0.814 |
| C | stop +1 tick wider | test | 223 | -0.013 | -35 | 0.996 |
| C | neighbour C_rmult1.5_tol_ticks0 | test (report only) | 218 | -0.002 | 165 | 1.021 |
| D | costs x1.5 | development | 87 | 0.158 | 2,792 | 1.647 |
| D | costs x1.5 | validation | 27 | 0.1 | 978 | 1.511 |
| D | costs x1.5 | test | 58 | -0.011 | -73 | 0.989 |
| D | costs x2.0 | development | 87 | 0.142 | 2,691 | 1.614 |
| D | costs x2.0 | validation | 27 | 0.093 | 944 | 1.488 |
| D | costs x2.0 | test | 58 | -0.017 | -151 | 0.977 |
| D | target 1.0 R | development | 87 | 0.096 | 2,222 | 1.588 |
| D | target 1.0 R | validation | 27 | 0.192 | 1,246 | 1.77 |
| D | target 1.0 R | test | 58 | -0.039 | -661 | 0.896 |
| D | target 2.0 R | development | 87 | 0.237 | 3,384 | 1.775 |
| D | target 2.0 R | validation | 27 | 0.191 | 1,467 | 1.774 |
| D | target 2.0 R | test | 58 | 0.015 | 406 | 1.062 |
| D | stop +1 tick wider | development | 87 | 0.174 | 2,898 | 1.677 |
| D | stop +1 tick wider | validation | 27 | 0.107 | 1,011 | 1.532 |
| D | stop +1 tick wider | test | 58 | -0.006 | -1 | 1 |
| D | neighbour D_gap0.25_max_atr0.75_rmult1.5 | test (report only) | 195 | -0.027 | -1,075 | 0.953 |
| D | neighbour D_gap0.5_max_atr0.75_rmult1.5 | test (report only) | 92 | -0.011 | 256 | 1.023 |
| E | costs x1.5 | development | 1397 | -0.28 | -5,108 | 0.718 |
| E | costs x1.5 | validation | 469 | -0.232 | -2,216 | 0.791 |
| E | costs x1.5 | test | 390 | -0.136 | -2,405 | 0.826 |
| E | costs x2.0 | development | 1397 | -0.332 | -7,025 | 0.641 |
| E | costs x2.0 | validation | 469 | -0.26 | -2,860 | 0.742 |
| E | costs x2.0 | test | 390 | -0.162 | -2,940 | 0.793 |
| E | stop +1 tick wider | development | 1394 | -0.208 | -3,309 | 0.806 |
| E | stop +1 tick wider | validation | 468 | -0.191 | -1,572 | 0.847 |
| E | stop +1 tick wider | test | 389 | -0.095 | -1,793 | 0.867 |
| E | neighbour E_adx25_k2 | test (report only) | 713 | -0.131 | -1,795 | 0.921 |
| E | neighbour E_adx20_k2.5 | test (report only) | 201 | -0.194 | -2,638 | 0.644 |

## Anchored walk-forward (re-selected each year from earlier data only)
| strategy | year | chosen | trades | net $ | avg R |
|---|---|---|---|---|---|
| A | 2019 | A_rmult2_swing3 | 249 | 557 | 0.065 |
| A | 2020 | A_rmult2_swing3 | 252 | -49 | -0.019 |
| A | 2021 | A_rmult2_swing3 | 252 | 2,847 | 0.117 |
| A | 2022 | A_rmult2_swing3 | 250 | 4,230 | 0.111 |
| A | 2023 | A_rmult2_swing3 | 140 | -188 | -0.05 |
| A | 2024 | A_rmult2_swing3 | 248 | 3,041 | 0.143 |
| A | 2025 | A_rmult2_swing3 | 250 | 3,136 | 0.063 |
| A | 2026 | A_rmult2_swing3 | 197 | -3,639 | -0.067 |
| B | 2019 | B_L5_rmult1.5 | 289 | 728 | 0.008 |
| B | 2020 | B_L5_rmult1.5 | 299 | -2,648 | -0.097 |
| B | 2021 | B_L5_rmult1.5 | 293 | 2,284 | 0.035 |
| B | 2022 | B_L5_rmult1.5 | 292 | 2,764 | 0.08 |
| B | 2023 | B_L5_rmult1.5 | 168 | -1,407 | -0.062 |
| B | 2024 | B_L5_rmult1.5 | 299 | -116 | -0.056 |
| B | 2025 | B_L5_rmult1.5 | 284 | -7,691 | -0.103 |
| B | 2026 | B_L5_rmult1.5 | 241 | 10,367 | 0.094 |
| C | 2019 | C_rmult1.5_tol_ticks0 | 94 | -514 | -0.378 |
| C | 2020 | C_rmult1.5_tol_ticks0 | 105 | -1,182 | -0.237 |
| C | 2021 | C_rmult1.5_tol_ticks0 | 105 | -687 | -0.193 |
| C | 2022 | C_rmult1.5_tol_ticks0 | 107 | -710 | -0.211 |
| C | 2023 | C_rmult1.5_tol_ticks2 | 64 | -147 | -0.086 |
| C | 2024 | C_rmult1.5_tol_ticks2 | 103 | -190 | -0.124 |
| C | 2025 | C_rmult1.5_tol_ticks2 | 110 | -1,281 | -0.152 |
| C | 2026 | C_rmult1.5_tol_ticks2 | 84 | 980 | 0.075 |
| D | 2019 | D_gap0.25_max_atr0.75_rmult1.5 | 95 | 408 | 0.052 |
| D | 2020 | D_gap0.25_max_atr0.75_rmult1.5 | 95 | 2,321 | 0.142 |
| D | 2021 | D_gap0.75_max_atr0.75_rmult1.5 | 14 | 1,238 | 0.421 |
| D | 2022 | D_gap0.75_max_atr0.75_rmult1.5 | 13 | 1,409 | 0.494 |
| D | 2023 | D_gap0.75_max_atr0.75_rmult1.5 | 6 | -172 | -0.223 |
| D | 2024 | D_gap0.75_max_atr0.75_rmult1.5 | 21 | 215 | 0.055 |
| D | 2025 | D_gap0.75_max_atr0.75_rmult1.5 | 23 | 719 | 0.105 |
| D | 2026 | D_gap0.75_max_atr0.75_rmult1.5 | 27 | -983 | -0.186 |
| E | 2019 | E_adx25_k2 | 329 | -643 | -0.281 |
| E | 2020 | E_adx25_k2 | 384 | -781 | -0.075 |
| E | 2021 | E_adx25_k2 | 358 | -2,272 | -0.245 |
| E | 2022 | E_adx25_k2 | 347 | -2,509 | -0.182 |
| E | 2023 | E_adx20_k2 | 138 | -1,416 | -0.401 |
| E | 2024 | E_adx20_k2 | 251 | -862 | -0.18 |
| E | 2025 | E_adx25_k2 | 372 | 28 | -0.114 |
| E | 2026 | E_adx25_k2 | 226 | -1,695 | -0.178 |

## FundedNext Futures Rapid Pro 50K -- block bootstrap of the locked-test days
| strategy | risk $ | pass % | pass 95% CI | breach % | median days to pass | pass within 90d % | pass within 252d % | funded breach % (of passed) | P(any payout) % | expected net payout per purchase $ |
|---|---|---|---|---|---|---|---|---|---|---|
| A | 100 | 0 | (np.float64(0.0), np.float64(0.0)) | 0 | nan | 0 | 0 | nan | 0 | -150 |
| A | 150 | 18.4 | (np.float64(17.6), np.float64(19.1)) | 15.2 | 188 | 0.8 | 18.4 | 31.6 | 14.9 | 107 |
| A | 200 | 31.8 | (np.float64(30.9), np.float64(32.8)) | 49.2 | 144 | 5.8 | 31.8 | 84 | 23.5 | 309 |
| A | 250 | 39.5 | (np.float64(38.6), np.float64(40.5)) | 59.4 | 85 | 21.7 | 39.5 | 96 | 26.8 | 381 |
| A | 300 | 28.2 | (np.float64(27.3), np.float64(29.1)) | 71.8 | 53 | 23.5 | 28.2 | 98.3 | 15.1 | 110 |
| B | 100 | 0 | (np.float64(0.0), np.float64(0.0)) | 0 | nan | 0 | 0 | nan | 0 | -150 |
| B | 150 | 0.2 | (np.float64(0.1), np.float64(0.3)) | 66.2 | 193 | 0 | 0.2 | 81.2 | 0.1 | -150 |
| B | 200 | 5.8 | (np.float64(5.3), np.float64(6.2)) | 86.3 | 132 | 1.5 | 5.8 | 96.2 | 2.6 | -114 |
| B | 250 | 17.1 | (np.float64(16.4), np.float64(17.9)) | 81.4 | 95 | 7.9 | 17.1 | 98.5 | 8.4 | -26 |
| B | 300 | 26.4 | (np.float64(25.5), np.float64(27.2)) | 73.6 | 56 | 21.1 | 26.4 | 98.1 | 13.3 | 79 |
| C | 100 | 0 | (np.float64(0.0), np.float64(0.1)) | 9.3 | 167 | 0 | 0 | 0 | 0 | -150 |
| C | 150 | 2 | (np.float64(1.8), np.float64(2.3)) | 45.7 | 195 | 0 | 2 | 56.4 | 1.2 | -137 |
| C | 200 | 9.8 | (np.float64(9.3), np.float64(10.4)) | 68.4 | 169 | 1 | 9.8 | 85 | 6.1 | -62 |
| C | 250 | 12.5 | (np.float64(11.8), np.float64(13.1)) | 82 | 133 | 2.8 | 12.5 | 98.3 | 6.3 | -60 |
| C | 300 | 14.6 | (np.float64(13.9), np.float64(15.3)) | 84.5 | 91.5 | 7.1 | 14.6 | 99.3 | 6.8 | -45 |
| D | 100 | 0 | (np.float64(0.0), np.float64(0.0)) | 0 | nan | 0 | 0 | nan | 0 | -150 |
| D | 150 | 0 | (np.float64(0.0), np.float64(0.0)) | 0 | nan | 0 | 0 | nan | 0 | -150 |
| D | 200 | 0 | (np.float64(0.0), np.float64(0.0)) | 0 | nan | 0 | 0 | nan | 0 | -150 |
| D | 250 | 0 | (np.float64(0.0), np.float64(0.0)) | 1.1 | nan | 0 | 0 | nan | 0 | -150 |
| D | 300 | 0.1 | (np.float64(0.0), np.float64(0.1)) | 5 | 214 | 0 | 0.1 | 0 | 0 | -150 |
| E | 100 | 3 | (np.float64(2.7), np.float64(3.4)) | 74.6 | 145 | 0.6 | 3 | 79.7 | 0.5 | -144 |
| E | 150 | 6.6 | (np.float64(6.2), np.float64(7.1)) | 91.9 | 89 | 3.4 | 6.6 | 96.7 | 1 | -138 |
| E | 200 | 10.8 | (np.float64(10.3), np.float64(11.5)) | 89.1 | 53 | 8.8 | 10.8 | 96.6 | 1.1 | -136 |
| E | 250 | 13.5 | (np.float64(12.8), np.float64(14.2)) | 86.5 | 36 | 12.8 | 13.5 | 97.7 | 1.3 | -134 |
| E | 300 | 13.8 | (np.float64(13.1), np.float64(14.5)) | 86.2 | 23 | 13.7 | 13.8 | 98.8 | 0.7 | -141 |

Full prop tables (historical starts, full-sample scope, confidence intervals): prop_challenge_sim.csv.
