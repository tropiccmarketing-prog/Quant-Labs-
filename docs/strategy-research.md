# Strategy candidates from the three supplied transcripts

These are prospective paper experiments, not verified results. The transcripts do not
provide complete datasets, executable rules, fee records, or independently
reproducible performance. They do not change the primary account's safety limits.

## 1. Liquidity sweep and fair-value-gap reversal

Hypothesis: after a mechanically identified sweep and reversal, the corresponding
binary contract may be priced below a calibrated estimate of its chance of
settling in the money.

Implemented hypothesis `sweep-fvg-v1`: the 20 one-minute bars preceding a
three-bar formation define the prior low/high. The first formation bar must
sweep a prior extreme and close back inside. The third must leave a directional
gap relative to the first (third low > first high for bullish, inverse for
bearish). All 23 bars must be completed and consecutive. Buy one YES contract for
bullish or NO for bearish with ask <=20c, 60–600 seconds before close.
These parameters are our frozen interpretation, not supplied performance data.

The source sometimes confuses down contracts with an above-target settlement.
Quant Lab must use the exact contract's YES/NO rule. A five-cent contract paying
one dollar returns 20 times entry cost before fees; that is not a 20-times net
profit or evidence it is undervalued. Expected value requires a probability
estimate and executable entry/exit prices after costs. Fair-value gaps do not
provide certainty. This rule can control research paper entries only.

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

Implemented hypothesis `opening-range-v1`: use America/New_York 09:30–09:45
with all 15 completed one-minute bars to fix the high/low. Between 09:45 and 16:00,
require a subsequent completed, aligned five-minute candle closing outside the
range. A later completed one-minute bar must touch that boundary and close back
outside. The breakout expires after 30 minutes. Buy one contract in the breakout
direction at ask <=90c, 60–600 seconds before event close. There is no holiday or
weekday filter for this crypto adaptation. A directional spot signal alone does
not establish a binary-contract edge; probability/EV are explicitly unknown.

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

The primary paper account continues to use regularized logistic regression after
prospective warm-up. Research has a separate $100 portfolio, shared across all
candidates, with one contract per signal, one entry per strategy/market and one
unsettled position per strategy/asset. It shares the primary account's $4 exposure
and $5 daily loss limits. Research trades need not pass the primary positive-EV
gate: they test unvalidated rules without pretending to know their probabilities.
The final-minute benchmark strategy remains blocked; it is not silently replaced
by Coinbase prices. A separate `favourite-control-v1` buys the >=80c bid side,
ask <=97c, 60–120 seconds before close. It is a market-based control, not the
video's settlement-average strategy.

## Collection, supervisor and limitations

Coinbase's public Exchange candle endpoint supplies one-minute BTC-USD/ETH-USD
features. Reject invalid, duplicate, gapped (where needed), forming or stale bars.
At most 90 seconds may elapse since the last completed bar. Persist 30 days of
candles. Exact signal inputs are frozen in the decision record. Feed/API runtime
compatibility still needs a real network check in this environment.

A signal may fill only on fresh executable depth received after the configured
one-second latency and within ten seconds of decision time. Use current verified
Kalshi fee metadata, one integer contract and the primary conservative taker-fee
rounding/reserve. No touched-quote maker fills, guaranteed exits, compounding or
size escalation. Record resource-limited skips rather than fabricating trades.

The deterministic supervisor uses fixed asset/volatility/spread bins to summarize
recurring conditions. Its win-rate intervals and net-return bounds are exploratory;
correlated outcomes, opportunity selection, small samples and multiple testing
prevent treating them as proof. It declares no winner, never changes strategy
parameters and has no paid inference loop. Even 100 settled trades does not itself
establish profitability. Collect separate chronological holdout evidence, matched
opportunities, calibration and fee/latency stress tests before promoting a rule.
The UI reports the current implementation cohort, while portfolio cash/history
retain all versions. A source change pauses research without resetting the ledger.

Research economics are forward paper records; the existing replay command covers
the primary statistical models, not these new candidates. Candle-only historical
backtests cannot establish their achievable Kalshi execution or net performance.
No live experiment has completed here, and no profitability ranking is justified.

Coinbase references (public endpoint implementation; live verification pending):
- https://docs.cdp.coinbase.com/exchange/reference/exchangerestapi_getproductcandles
- https://api.exchange.coinbase.com/products/BTC-USD/candles?granularity=60
