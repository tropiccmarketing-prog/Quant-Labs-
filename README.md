# Quant Lab — standalone paper trading research

An independent Python web app for researching Kalshi's 15-minute Bitcoin and
Ethereum prediction markets. It includes its own dashboard, password login,
collector, SQLite ledger, statistical models and captured-depth replay.

**Paper only.** $100 simulated starting cash; at most $2 possible loss per trade,
$4 total unsettled exposure, and $5 daily loss allowance. No Kalshi credentials,
exchange order client or funding operations exist. No strategy has been shown
profitable. AI comparisons are optional and disabled by default.

## Run locally

If you received a private Mac export containing `data/quant-lab/quant_lab.sqlite3`,
extract the entire ZIP and open **Start Quant Lab.command**. It requires Python
3.11+, backs up the saved database, pauses both entry switches, disables optional
paid AI, starts on loopback port 3000 and opens your local browser. Keep Terminal
open; Control+C stops it and pauses entries. If macOS blocks opening the script,
use Terminal in the extracted folder: `bash "Start Quant Lab.command"`.
Do not run the export and Cloud copy with automated entries enabled at once;
they are independent copies with separate histories after export. The launcher
refuses to replace a missing ledger or reuse a busy port. Local market access
still depends on your network and the public APIs.

Requires Python 3.11+ (Docker and CI use Python 3.12). No Python packages or frontend
build are needed.

```sh
python -m quant_lab serve
```

Open http://127.0.0.1:8766. Local mode binds to loopback; only that local binding
can run without a dashboard password. Collection starts automatically, while
paper entries start paused on a new database. Ctrl+C stops the service.

To use a local password, set `QUANT_LAB_PASSWORD` to a private value of at least
16 characters before starting. `.env.example` is a reference; this app does not
automatically load shell variables from `.env`.

## Deploy as its own Render service

1. Connect **this standalone repository** to a new Render Blueprint using the
   root `render.yaml`. Alternatively create a Docker Web Service with repository
   root directory, `./Dockerfile`, build context `.`, one instance, and health
   check `/health`.
2. Select an always-on plan supporting persistent disks. This incurs an
   additional hosting cost. Attach a new disk at `/quant-data` (1 GB initially).
3. Set **`QUANT_LAB_PASSWORD`** to a strong private password of at least 16
   characters in Render's secure environment settings. This is the only required
   user-supplied runtime secret. Keep it out of Git and chat.
4. Deploy and open the service's own HTTPS URL. Render supplies `PORT` and
   `RENDER_EXTERNAL_URL`; the image supplies `QUANT_LAB_HOST=0.0.0.0`,
   `QUANT_LAB_DATA_DIR=/quant-data` and its config path.
5. Sign in with your dashboard password. Check that both assets show verified
   contracts and fresh quotes. Once healthy, click **Enable paper entries**.
   The statistical model still needs 100 settled observations per asset before
   its first eligible entry. Warm-up can take more than a day. No trade is
   guaranteed after warm-up.

This standalone app does not use `QUANT_LAB_URL`, a shared service token, the City
login, Walmart storage or a sourcing worker. Public startup refuses to serve an
unprotected dashboard. Login sessions expire after eight hours and after restart.

On another host, also set `QUANT_LAB_PUBLIC_ORIGIN` to the exact HTTPS origin and
use a trusted reverse proxy that supplies `X-Forwarded-Proto: https`. Keep one
instance per disk. The container initializes ownership of its separate mount,
then runs the app as non-root UID 10001.

## Put it in a separate Codex Cloud environment

Create a new environment in **Settings → Codex Cloud → Environments** and attach
this repository at `/workspace/Quant-Lab`, branch `main`. Do not attach sourcing
repositories or sourcing credentials. Select the environment in a new task.

Allow outbound HTTPS to `external-api.kalshi.com`. Allow `docs.kalshi.com` and
`assets.kalshi.com` for official documentation. Research spot candles require
`api.exchange.coinbase.com`; reference documentation is at `docs.cdp.coinbase.com`.
Optional AI comparisons also need
`api.openai.com`. Keep standard proxy settings and TLS verification enabled.
No trading credentials or Google Sheets credentials are needed.

The current task's restored sourcing environment does not allow Kalshi domains.
A copy of the code in a folder is not a newly provisioned cloud machine; the
separate environment must be created/selected through the environment controls.
Live market readiness has not been verified from that future environment.

## Readiness and troubleshooting

- `/health` is public process liveness only. It does not prove trading readiness.
- Sign in and inspect `/api/ready` for specific readiness blockers. It returns 503
  when the collector or either asset's current data is unavailable/stale.
- `/api/snapshot` contains the full private dashboard state; no exchange keys or
  dashboard password are included. `/api/history?offset=0` paginates 100 trades.
- The dashboard displays connectivity/contract failures, quotes, predictions,
  cash/equity/P&L, reserved risk, win rate, drawdown, model scores, replay runs and
  simulated trade history. Missing executable marks yield unknown equity/P&L.
- `python -m quant_lab doctor` checks public Kalshi connectivity without opening
  the ledger or needing credentials. Check the dashboard's actual rule and
  freshness gates too; a connection check alone is insufficient.
- A public startup error mentioning `QUANT_LAB_PASSWORD` means the password is
  absent/short. An origin error means Render's external URL or your HTTPS origin
  is missing/invalid. A market-data connection error means outbound access failed.
- Unsupported rules, targets, tick structure or fees block entries. Do not disable
  those gates to make a status indicator turn green. BTC/ETH schema compatibility
  must be verified against actual current responses after network access works.

## Configuration and paper accounting

`config/paper.toml` contains safe defaults. Use `QUANT_LAB_CONFIG` or `--config`
for another file. Changes pause paper entries without resetting money or trades.
The CLI rejects live mode and risk settings above the built-in ceilings.

Each entry is priced against observed executable depth after one-second latency,
using integer contracts, at most 20 per trade. It requires a fresh book (at most
three seconds), a forecast at most ten seconds old, positive EV after fees and a
reserve, and at least 60 seconds until the market's actual close time. Metadata is
validated for CF Benchmarks averaging, the target, equality and payout conditions.
Use exact API timestamps, never the local time encoded in a ticker.

Risk includes entry cost, estimated fees and an extra execution cushion. The
cushion is reserved against risk, not falsely recorded as a paid fee. Losing
settlements and open worst-case exposure consume the daily allowance in
America/Chicago; profits do not replenish this conservative loss budget. One
unsettled position per asset and one entry per market prevent stacking/duplicates.

Positions are held to the official final result. Pausing stops entries while
settlement collection continues. The persistent ledger records debit and payout
atomically and idempotently. A process lock prevents two workers owning a disk.
Failures block entries, and restarts reconcile existing exposure before new work.

Fees use quadratic taker calculations with current series/event fee metadata.
The model conservatively rounds each depth level's total debit up to a cent,
without accumulator rebates; it may overstate fees and is not an exact direct-
member fee emulator. Missing fee metadata blocks entry. No maker fills are claimed.

## Models and research scope

Compare constant 50%, market midpoint, smoothed outcome frequency and regularized
logistic regression on the same timestamped features. Logistic training only uses
outcomes known before prediction time, requires both outcome classes, and waits
for the configured number of settled captured observations. Report Brier score,
log loss, calibration bins, and accuracy alongside simulated economics.

Inputs currently use market midpoint, spread, book imbalance and time remaining.
The research supervisor additionally records Coinbase spot candles, explicitly
marked as a proxy, not the settlement index. An exact CF Benchmarks feed, boosted
models and formal holdout calibration are later research work. No result implies the market
can be beaten. Win rate alone does not establish profitability.

## Video strategies and research supervisor

[Strategy research](docs/strategy-research.md) specifies the fixed experimental
rules derived from the three supplied transcripts. **Enable research entries**
controls a separate $100 simulated portfolio shared by these candidates:

- Liquidity sweep plus three-candle gap reversal on completed one-minute candles.
- New York opening-range breakout/retest, adapted from the gold demonstration.
- A market-favourite control for comparison.
- The benchmark-aware final-minute candidate stays blocked until the correct
  timestamped CF Benchmarks feed and an explicit probability model are available.

The transcripts leave parameters unspecified; these are testable adaptations,
not reproductions of the developers' claimed results. The deterministic Python
supervisor groups outcomes by asset, prior volatility and spread. It tracks win
rate with uncertainty, estimated fees, net results, drawdown, skipped decisions,
positions and history. It neither tunes rules nor promotes a winner automatically.
No language-model calls are made by this supervisor. Optional AI forecasts above
are a different, disabled-by-default feature.

The primary cash/history stay unchanged. Primary and research accounts **jointly**
obey the $4 exposure and $5 daily loss ceilings; every trade obeys the $2 ceiling.
Research uses one contract, later executable depth, verified fee metadata and a
reserve, holding to official settlement. Initial cash is $100 **per portfolio**,
not a combined $100. Cash is not real money. Research entries also start paused.
Paper entry decisions for these unvalidated rules intentionally have no invented
probability or expected value; prospective net results are the experiment.

Rules and source are fingerprinted. A research implementation change pauses new
research entries without resetting money/positions. Leaderboards use the current
fingerprint; the cash and history include earlier versions. Shared risk limits can
cause candidates to skip opportunities and bias direct comparisons. Show skips;
do not interpret the leaderboard as a matched, unconstrained experiment. Require
a new chronological holdout before concluding any observed edge is repeatable.
The original primary model and captured-depth replay remain available.

No video strategy has live results in this environment yet: outbound market-data
access is blocked. Synthetic tests validate behavior, not strategy profitability.
Claims of 20x returns and win streaks remain unverified. Averaging down and size
escalation are disabled.

For optional paid AI comparisons, set `QUANT_LAB_AI_API_KEY` (an OpenAI API key)
and `QUANT_LAB_AI_MODELS` (up to two comma-separated supported Responses API model
IDs). Models must support JSON-object output. Configure provider billing limits.
This can produce up to roughly 384 model calls/day for two assets and two models.
Calls record token usage, actual model and input hashes, but not unverified dollar
cost estimates. AI results are research comparisons only and do not control the
primary account. No tools or external browsing are supplied to these models.

## Backtesting, records and backup

```sh
python -m quant_lab backtest --model logistic-v1
python -m quant_lab backtest --model market-v1
python -m quant_lab import-history
python -m quant_lab status
```

Supply the running service's `--data-dir` and `--config` when different. Captured-
depth replay uses recorded forecasts, historical rules/fees, post-latency quotes,
and official outcome availability. It runs the same risk/ledger engine in a
separate temporary account; source balances are untouched. Dataset/configuration
hashes identify each report in `ql_runs` and on the dashboard. Missing original
inputs cause explicit skips. Changed configuration must be restored for that run.

REST snapshots do not prove actual execution, priority or maker fills. Replay
maximum drawdown is explicitly unknown because continuous mark history is not
replayed. Live drawdown is sampled from fresh executable marks, excluding gaps.
Historical AI forecasts may leak memorized outcomes; prospective paper records are
stronger evidence. Candles do not contain executable book depth.

Archive import reads Kalshi's cutoff and stores a bounded sample of up to 100
historical markets per asset, retaining cursors. It is not complete history and
does not bypass prospective warm-up. Keep depth for longer studies before its
retention window expires. Quote retention defaults to three days, preserving
prediction/fill input quotes. Monitor disk growth and maintain private backups.

Use SQLite's online backup API for `quant_lab.sqlite3`. Do not delete the disk to
reset an indicator or repair a worker. If you have an older paper account, stop
its worker and take a consistent SQLite backup before a private transfer to this
app's separate disk. No account data or credentials have been copied automatically.

## Verification

```sh
python -m unittest discover -s tests -v
node --check quant_lab/static/dashboard.js
node --check quant_lab/static/login.js
docker build -t quant-lab-paper .
```

Tests use temporary synthetic data and never submit exchange orders. Runtime
Python dependencies are standard library only. Node is only an optional syntax
check for the bundled JavaScript, not a production dependency. CI checks tests
and syntax on every push and pull request.

## Official references

Endpoint/rule implementations originated from the November 4, 2026 inspection;
recheck current documentation and actual payloads before accepting readiness:

- [Public market data](https://docs.kalshi.com/getting_started/quick_start_market_data)
- [API environments](https://docs.kalshi.com/getting_started/api_environments)
- [Order book](https://docs.kalshi.com/api-reference/market/get-market-orderbook)
- [Historical data](https://docs.kalshi.com/getting_started/historical_data)
- [Series fees](https://docs.kalshi.com/api-reference/exchange/get-series-fee-changes)
- [Event fees](https://docs.kalshi.com/api-reference/events/get-event-fee-changes)
- [Fee schedule](https://kalshi.com/docs/kalshi-fee-schedule.pdf)
- [Fee rounding](https://docs.kalshi.com/getting_started/fee_rounding)
