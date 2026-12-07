# Strategy candidates from the three supplied transcripts

These are proposed experiments, not verified results. The transcripts do not
provide complete datasets, executable rules, fee records, or independently
reproducible performance. They do not change the primary account's safety limits.

## 1. Liquidity sweep and fair-value-gap reversal

Hypothesis: after a mechanically identified sweep and reversal, the corresponding
binary contract may be priced below a calibrated estimate of its chance of
settling in the money.

Needed before testing: timestamped underlying OHLC or tick data, a fixed lookback,
objective sweep and gap definitions, a confirmation rule using only completed
candles, and contemporaneous Kalshi depth. Thresholds must be frozen before the
holdout period. A retrospective drawing on a chart is not an executable signal.

The source sometimes confuses down contracts with an above-target settlement.
Quant Lab must use the exact contract's YES/NO rule. A five-cent contract paying
one dollar returns 20 times entry cost before fees; that is not a 20-times net
profit or evidence it is undervalued. Expected value requires a probability
estimate and executable entry/exit prices after costs. Fair-value gaps do not
provide certainty. No reversal module controls paper orders in this version.

## 2. Final-minute settlement-aware favourite

Hypothesis: an estimate of the final 60-second benchmark average, conditioned on
elapsed benchmark observations and remaining volatility, may disagree with the
executable contract price enough to cover fees and latency.

This is the most directly relevant transcript to these contracts. Useful design
ideas already carried over: compare the correct averages, use market close_time
rather than ticker text, assess both book depth and fees, reserve for slippage,
record decision and receipt timestamps, and distinguish forecasts from fills.

A credible experiment needs the correct CF Benchmarks series, target-average
precision, timestamped settlement-window observations, and depth/trade recordings
at sufficient resolution. A Coinbase spot price is a proxy, not the settlement
index. REST snapshots cannot validate a claim of 54–81 ms execution.

The existing primary strategy deliberately stops new entries 60 seconds before
close. This transcript's final-minute strategy is therefore NOT active. Test it
in a separate research policy with a declared clock and data-quality requirements,
not by quietly removing the cutoff. Model trade-through fills only when real
public trades support them; do not equate a touched quote with a maker fill.

The reported results (including 45 live trades and positive average return) are
unverified source claims and are not Quant Lab performance. Maker fees must be
verified per series/event and date; never hardcode a blanket free-maker rule.

## 3. Opening range breakout and retest

The demonstration concerns gold/XAUUSD, not Kalshi BTC/ETH event contracts. The
shared 15-minute chart interval does not make the products equivalent.

A BTC/ETH research adaptation would first define the session in America/New_York,
build a fixed opening range from completed candles, wait for a completed breakout
candle and a mechanically defined retest, then estimate the event-contract outcome
probability relative to its target and close time. A directional spot signal alone
does not establish a binary-contract edge.

Increasing size after adverse moves and grid/backup baskets are not enabled. They
can compound exposure and cannot bypass the $2 per-trade, $4 aggregate and $5 daily
risk ceilings. Any independent re-entry would require a new eligible opportunity
and the same aggregate ledger checks; the initial account allows one unsettled
position per asset and one entry per market.

## Evaluation protocol before promoting any candidate

1. Freeze the signal, entry clock, exit policy, fee schedule, latency assumption,
   data eligibility and minimum edge before the evaluation window.
2. Compare with 50%, market-implied probability, frequency, and logistic baselines
   on the same markets and decision times. Use chronological, non-overlapping
   validation/holdout periods; purge overlapping event windows.
3. Report calibration, Brier score, log loss, fill rate, rejected opportunities,
   net P&L after fees, drawdown, exposure and confidence intervals. Analyze tail
   losses, not only the number of winners.
4. Stress higher fees, slower decisions, missing data and reduced available depth.
   Archive the original inputs/configuration hashes. Prospective paper collection
   is preferable to retrospective LLM forecasts that may know past outcomes.
5. Run candidate accounts separately from the primary account. No candidate is
   profitable or ready for real money merely because it wins many trades.

All three proposed candidates remain research-only. The deployed paper account
continues to use the regularized logistic model after prospective warm-up.
