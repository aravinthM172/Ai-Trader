# MNQ futures strategy research

Tests whether any of five predefined MNQ (Micro E-mini Nasdaq-100) intraday strategies has a repeatable edge after
realistic costs, with a strict chronological 60 / 20 / 20 protocol, robustness checks and a FundedNext Futures
**Rapid Pro 50K** challenge simulation. Historical data only: there is no paper or demo trading stage.

## Setup and run

```
venv\Scripts\python.exe -m pip install numpy pandas numba scipy matplotlib     # plus the repo's requirements
venv\Scripts\python.exe -m research.mnq.run_research                         # full protocol, ~10-15 min
venv\Scripts\python.exe -m pytest tests/test_mnq_research.py                 # 8 tests
```

Python 3.11+ (uses `tomllib`). The random seed is in `config.toml` (`[montecarlo] seed`).

## Data requirements (what was used)

| Need | Source used | Notes |
|---|---|---|
| 1-min OHLC | `data/zips/m1_NDX100.pkl`: HistData NSXUSD via `tools/zip_history.load_m1` (UTC, converted to America/New_York) | **Nasdaq-100 cash-index CFD proxy, not MNQ futures prices.** Verified earlier against Dukascopy. RTH daily returns vs Yahoo `NQ=F`: correlation 0.93 (`output/data_quality.csv`). |
| Volume for VWAP | `data/alpaca/QQQ_m1.pkl`: Alpaca QQQ 1-min share volume | Used only as VWAP weights, joined on the minute. 2016-01 onward, so the study starts 2016-01-04. |
| Bid/ask | none | The spread and slippage are modelled as ticks in `config.toml`. |
| Contract rolls | n/a | The proxy is a continuous cash index with no rolls or back-adjustment, so there is no roll look-ahead. Real MNQ trades at a small basis to cash (about 0.03 % median) that moves slowly. |

To redo this on real MNQ futures, you need 1-min CME MNQ or NQ bars with volume, plus the roll dates. For example,
Databento `GLBX.MDP3` `ohlcv-1m` for `NQ.v.0` / `MNQ.v.0`, saved in the same columns as `minutes`. Then point `data.load_raw` at that file.

## Files

| File | Purpose |
|---|---|
| `config.toml` | Fees, slippage, session times, risk limits, split, verified prop-firm rules (with sources) |
| `data.py` | Loading, ET conversion, RTH sessions, NYSE early closes, quality checks, causal VWAP and bands, 5/15-min bars, EMA20 / ADX14, daily ATR14 and previous-day levels |
| `strategies.py` | The five strategies with **pre-registered** definitions and the only variants allowed (see its docstring) |
| `simulator.py` | 1-min execution simulator (numba) and the whole-contract risk engine |
| `metrics.py` | All performance metrics, regimes, monthly table, block-bootstrap drawdowns |
| `prop.py` | FundedNext Rapid Pro 50K challenge + funded-stage simulator (historical starts and block bootstrap) |
| `run_research.py` | The protocol: development, then validation selection, freeze, a single locked test, walk-forward, robustness, prop simulation, plots and report |
| `tests/test_mnq_research.py` | Indicator causality, signal timing, sizing, stop/target/gap/flatten handling, drawdown floor and lock, intraday breach, payout rules |

## Execution model

- **Entry:** the open of the first minute of the next 5-min bar, plus 1 tick.
- **Inside the trade:** stops and targets are checked on 1-min bars, **stop first** when one minute touches both.
- **Gaps:** a gap through the stop fills at that minute's open minus 1 tick. Targets fill AT the target, never better.
- **Forced exit:** 15:55 ET, or 12:55 ET on early closes.
- **Costs:** FundedNext all-in commission of $0.95 per contract per side (FundedNext MCP instrument data), plus 1 tick of slippage on the entry and on stop/flatten exits (an assumption). Stress runs at 1.5× and 2×.
- **Strategy evaluation:** 1 MNQ per signal. The prop simulation uses the risk engine: risk budget ÷ (stop distance × $2 + costs), whole micros, max 40, rejected if 0.

## Protocol

1. Every declared configuration is run on development (first 60 % of trading days).
2. The best development configuration (≥ 50 trades) replaces the baseline only if it also beats the baseline on validation (next 20 %).
3. The specification is frozen.
4. The locked test (last 20 %) runs once.

The selection log is in `output/protocol_log.json`. An anchored walk-forward re-selects each year from 2019 using earlier data only.

## Outputs (`output/`)

| File | Content |
|---|---|
| `final_report.md` | Generated summary tables |
| `results_by_period.csv` | All metrics for every configuration and period |
| `verdict.csv` | Pass/fail on each screening criterion |
| `trades_<S>_frozen.csv` | Full trade logs with equity and drawdown |
| `robustness.csv` | Costs ×1.5/×2, 1R/2R targets, a wider stop, neighbour settings |
| `walk_forward.csv`, `by_year.csv`, `by_regime.csv` | Stability over time and market regimes |
| `monthly_net_1mnq.csv` | Monthly results |
| `bootstrap_drawdown_1mnq.csv` | Bootstrapped drawdowns |
| `prop_challenge_sim.csv` | Pass/breach/time-to-pass, payout probabilities, EV per purchase with 95 % intervals, for $100–$300 risk |
| `equity_drawdown.png`, `expectancy_by_period.png` | Plots |
| `data_quality.csv` | Data checks |

## Known limitations

- **Proxy prices:** the strategies run on a cash-index proxy with ETF volume weights, not on traded MNQ prices or CME volume.
- **Costs:** slippage is an assumption, and there is no queue or partial-fill model. Signals use bar closes, and fills use the next minute's open.
- **Daily loss:** FundedNext's optional $1,000 daily-loss add-on is not modelled (it is off by default).
- **Lock rule:** "locks at $50,100" is interpreted as the floor stops trailing once it reaches $50,100.
- **Payout timing:** a payout is taken as soon as it is allowed. Benchmark-day details for Rapid Pro funded accounts are not published in the article used.
- **Missing days:** 131 sessions with large data gaps (< 300 RTH minutes) are skipped.
- **Bootstrap:** it assumes the locked-test period is representative. It is a resampling of history, not a forecast.
