# Addendum to the 2026-10-26 forward protocol: Bot 1 (Phase 6, 2026-10-27)

Applies on top of `../2026-10-26_swing_forward/PROTOCOL.md` (Option B). Fixed before any forward trade is seen.

## A. What changed since 2026-10-26
- The FVG entry filter went live on 2026-10-27 (BTC / ETH / gold / USDJPY). The 26 Oct freeze therefore no longer
  matches the live bot; this addendum and `manifest.json` replace its Appendix A.
- The live bot is NOT frozen. If its code or settings change, its trades stop counting from that moment
  (detected via `code_sha256` / settings in each export). The frozen version keeps being evaluated by replay on
  broker bars (shadow), so the test continues regardless.

## B. Units, metric, sources
- Unit: one closed Bot 1 trade (magic 26_100_000-26_199_999) opened at or after the registered start.
- Primary metric: net R = realised net P&L (incl. commission + swap) / risk_usd at entry.
- Secondary: profit factor, max drawdown in R, win rate, daily-R Sharpe, cost per trade in R (commission + swap
  + slippage vs the signal price), all by instrument and pooled.
- Correlated trades: 5-day block bootstrap for every CI; design effect 1.32 already in the sample sizes.
- Missing / invalid data: a trade without risk_usd, or with no MT5 deal match, is reported and counted at its
  MT5 deal P&L with risk from the bot's SL distance; trades closed by hand count as they closed (no
  re-simulation). No trade is ever removed for performance reasons.

## C. Baselines (same timestamps, same SL / TP distances, same costs, same broker bars)
1. Random direction: each live trade replayed with a coin-flip side (1,000 draws).
2. Simple trend: side = sign of the H1 EMA50 slope at entry.
3. No trade: 0 R.
Reported next to Bot 1; they do not change the decision rule.

## D. Power at realistic effects (sigma 1.77 R, design effect 1.32, one-sided alpha 0.05)
| true edge | power at 1,153 trades | trades for 80 % power |
|---|---|---|
| +0.163 R (historical) | ~0.80 | 1,153 (design) |
| +0.10 R | ~0.45 | ~2,700 |
| +0.05 R | ~0.20 | ~11,000 |
| +0.03 R (2025-26 level) | ~0.13 | ~28,000 |
The test can confirm only an edge near its historical size. A real but small edge (≤ +0.05 R) will most
likely end as futility / inconclusive; that outcome must not be read as proof of no edge.

## E. Verdict at each look / the end (fixed now)
1. Positive forward evidence: the Option B efficacy bound is crossed.
2. Negative forward evidence: the binding futility bound is crossed AND the upper 95 % CI of mean R < +0.05.
3. Inconclusive: futility crossed with upper CI ≥ +0.05, or n_max reached without crossing the efficacy bound.
Positive net P&L alone is never a verdict.

## F. No changes
No parameter optimisation, no risk increase on the basis of interim results, no retroactive start date.
