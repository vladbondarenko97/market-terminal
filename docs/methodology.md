# Methodology

An index of every computed value the pipeline stores, with its owner, its version constant and where its full
specification lives. This page summarises and links to the detail; it does not repeat it. If this page and the code
disagree, the code is right and this page is the bug.

All models run in the pipeline and write into the run's snapshot. Each one returns
`{"status": "missing", "reason": …}` instead of a number when its inputs are missing
([status contract](forecast-lab.md#status-contract)). When a value changes meaning, its version is bumped and the
change is logged in [value-changes](value-changes.md).

## Forecast Lab (`core/forecast.py`, `VERSION = "forecast_v3"`)

| Card | Value | Method | Detail |
|---|---|---|---|
| 1 | Market-implied range and odds | Breeden-Litzenberger: density = e^{rT} ∂²C/∂K², using a quadratic total-variance smile fitted to out-of-the-money bid/ask mids | [Cards](forecast-lab.md#cards) |
| 2 | Volatility forecast | HAR-RV (Corsi 2009), direct multi-horizon OLS. Level or log form chosen on a validation slice. Parkinson plus gap daily variance. | same |
| 3 | Trend / CTA | Time-series momentum over 1, 3, 6 and 12 months (Moskowitz, Ooi & Pedersen 2012), with the price at which each lookback flips | same |
| 4 | Positioning | CFTC COT index (3-year) by trader group, plus SLV trust ounces | same |
| 5 | Silver fair value | Weekly regression on gold, 10-year TIPS real yield, DXY, copper and industrial production. Gap measured in standard deviations, with a half-life. | same |
| 6 | Macro regime | NY Fed yield-curve recession probit, NFCI, Sahm rule (≥ 0.5), high-yield spread | same |
| 7 | Calendar and event drift | Release-day and window returns, graded by the evidence gate | [Details](forecast-lab.md#details-worth-knowing) |
| 8 | Mechanical flows | Vol-control deleveraging, leveraged-ETF rebalance, dealer gamma hedging, CTA sensitivity for moves of 1% to 5% | [Cards](forecast-lab.md#cards) |
| 9 | Scorecard | Logged forecasts graded after their target date by hit rate, 68% coverage and Brier score, plus backtests (card 2 a single 60/20/20 holdout, card 3 a historical signal test, card 5 in-sample) | [Scorecard](forecast-lab.md#scorecard) |

## Market-wide models

| Value | Owner and version | Method |
|---|---|---|
| Chaos / Peace index | `core/chaos.py`, `chaos_v1` | 50 × the mean z-score of up to 12 stress components (VIX, VIX/VIX3M, VVIX, SKEW, MOVE, HY spread, SPY 20-day realised vol and drawdown, EPU, equity put/call, VIX9D/VIX6M, SPY short-sale share). Each z-score uses that component's own trailing 3 years. Limited to ±100. Regimes at −30, 30 and 60 (fixed, uncalibrated). Daily history back to 1930 (most of it an index of 5 to 9 components; the HY spread, equity put/call and SPY short volume only enter in 2026, with 9 components until 2026-07-28, 11 from then and 12 from 2026-09-16), plus an onset study of four early-warning conditions and an election event study. The four conditions were fixed in code on 2026-10-10 and have not been tuned since; VIX >= VIX3M can only be tested from 2006-07-17, and VIX3M before its 2007 launch is back-filled. [Card 14](forecast-lab.md#details-worth-knowing) |
| Diesel and refining | `core/refining.py`, `refining_v1` | Crack spreads, EIA runs and stocks, a 10-year seasonal maintenance path, Texas refinery outage filings (TCEQ), CFTC ULSD positioning (cards 10 and 11) |
| Market regime (card R) | `core/regime.py`, `regime_v1` | First matching rule of recession-type bear, credit stress, liquidity squeeze, panic unwinding, volatility shock, calm, with the cut-offs printed beside each reading; forced-selling rows reuse card 8's flows; playbook rows are the operator's tranche conditions; THE READ is model text checked against its facts. Conditions, not advice |
| Forced-flow projection (card R) | `core/flowproj.py`, `flowproj_v1` | ESTIMATE. Price scenarios -10..+5% from spot by source: leveraged ETFs AUM x L(L-1) x move; CTA = change of the replicated trend exposure (card 3) x $100B (range $50-150B), a window flipping when price crosses its flip level; dealer gamma linear in price through zero at the zero-gamma level (net GEX is stored at spot only), hedge = minus its integral; vol-control min(10% / max(1m, 3m RV), 1.5) x $400B (range $300-500B) with the move added. Time paths: 30 NYSE sessions of alternating moves (0.8%/day, last 5 sessions' RMS, 2%/day); re-leveraging = the session after the lowest exposure when +$5B or more follows. History: the same models day by day, leveraged ETFs and gamma only where a stored run has their inputs |
| Bitcoin tab | `core/bitcoin.py`, `bitcoin_v1` | 200-week MA = mean of the last 1,400 daily closes; Mayer multiple = price / 200-day MA; realized cap = market cap / MVRV (Coin Metrics withholds CapRealUSD), realized price = realized cap / supply; **MVRV Z-score = (market cap - realized cap) / sample standard deviation of market cap over all days up to that day** (expanding, no look-ahead; needs 365 days); hash ribbons = 30-day vs 60-day mean hash rate; checklist rows and a verdict that counts only rows graded on history (none yet), NO CALL under half the rows available. Conditions, not a price call |
| Fed and Treasury operations | `core/fedops.py`, `fed_ops_v4` | NY Fed repo and reverse repo, SOFR, TGCR, BGCR, EFFR, Treasury buybacks and auction results (card 15) |
| MMRI (Mannarino Market Risk Indicator) | `core/metrics.py`, `mmri_v1` | (DXY × 10Y ÷ 1.61), by Gregory Mannarino, in his four bands (below 100 low, 100 to 200 moderate, 200 to 300 high, 300 and above extreme). It is the first factor of the VMRI below, stored under its own name. |
| VMRI macro risk | `core/metrics.py`, `vmri_v1` | Extends Mannarino's MMRI with credit spreads and volatility: (DXY × 10Y ÷ 1.61) × (HY OAS ÷ 4) × (VIX ÷ 20), in four tiers. A heuristic composite kept for continuity, not a fitted model. |

## Options and flow (`core/metrics.py`)

| Value | Version | Method |
|---|---|---|
| Dealer gamma (GEX) profile and walls | `gex_v2` | Net GEX by strike over the 3 nearest listed expirations (`GEX_PARAMS["expirations"] = 3`) from the captured chains; for SPY those are 0 to 2 DTE daily expiries, so monthly open interest is not included. One parameter set for every ticker. |
| Zero-gamma level | `zero_gamma_v1` | The spot price at which aggregate net GEX changes sign, with IV held fixed |
| Max pain | `max_pain_v2` | Contracts with unknown open interest are excluded and the coverage is recorded |
| Block flow | `block_flow_v3` | SIP trades (Alpaca) of the previous complete session at or above 10,000 shares; the off-exchange share is the block volume with SIP exchange code D (FINRA ADF/TRF). The tape has no aggressor side, so the bias is the price-against-VWAP heuristic, labelled as such; the execution engine still weighs it at full weight. Databento sides (A = sell, B = buy) before v3. |
| OI divergence | `oi_divergence_v2` | Institutional against retail open-interest trends |
| Execution engine | `execution_v2` | A legacy confluence scorer (VIX regime, breadth, flow, gamma, max pain) that outputs a ticket or CASH. A vote whose inputs are missing is recorded as missing, not as zero. It does **not** pass through either evidence gate, and Signal Watch's engine row never says Buy ("No trade on this alone; use as confirmation"). Its tickets are marked at +1d, +1w and +2w (`core/positions.py`, `horizons_v2`). |

## Silver

| Value | Version | Method |
|---|---|---|
| Shanghai–COMEX spread | `shanghai_dated_v1` | Each SGE benchmark fix paired with the SI=F close and the USD/CNY close **of the same date**, shown before and after the 13% VAT. Nothing is carried forward. |
| Silver Eagle premium | `eagle_premium_v1` | Retail price over futures from the same run, with 90-day statistics |
| Paper:physical ratio | `paper_physical_history_v1` | COMEX open interest in ounces ÷ registered ounces, against its own recorded range |

## Evidence gate (rule cards)

There are two gates.

1. `core/watch.py grade()`, used by the Day Scanner and Edge Lab. It requires n ≥ 8 (`thin` below 30), a better result
   than the baseline in both halves of the history, t ≥ 2, and an up-rate at least `min_up` points above the baseline.
   `min_up` is 0 for some edges in `core/edges.py` (turn of month, overnight).
2. `core/forecast.py _edge()`, used by the fair-value, momentum and positioning rows of Signal Watch. It requires a
   win rate 5 points above the baseline and n ≥ 30 for `tested` (`thin` below 30), with no t-test and no halves test.

Signal Watch rows graded `tested` say "Buy · standard size" and rows graded `thin` say "Buy · half size (small sample)".
A rule that fails says "no measured edge". [For quants → How evidence is graded](for-quants.md#how-evidence-is-graded).

## Scenario fans (`core/fans.py`, `FANS_VERSION = "fans_v2"`)

For each series, 100 simulated paths over 20 NYSE trading days (daily series, holidays skipped) or 8 weeks (EIA series), from two sources.
- **Kronos** (Kronos-small, MIT, a foundation model for candlesticks; T 1.3, top_p 0.9, lookback 400 bars, 512 context). It is fed returns, not prices:
  each bar as log(open, high, low, close / previous close), and its predicted close returns are compounded from the last close. The log spread around
  the median is then widened by 1.15 at step 5 and 1.10 at step 20 (fitted on 2015-19; daily series only, weekly EIA fans are not widened). 100 independent samples
  (one window repeated 100 times with `sample_count=1`; averaging would erase the spread). Weekly EIA series are fed as single values
  (open = high = low = close, volume 0) and marked experimental. Derived series (crack spreads, days of supply) have no Kronos fan until the legs can be sampled jointly.
- **Baseline.** Daily: bootstrap of the trailing 504 daily log returns. Weekly: each step resamples a historical week-over-week change from the same week of year (plus or minus one week), last 10 years.
  Crack spreads resample the same historical days for HO, RB and CL, so the legs stay correlated; days of supply (stocks / 4-week average product supplied) resample the same historical weeks for both.
  Seeded per run date.

The fans are scenarios, not forecasts: the quantiles describe the spread of the simulation. `scripts/backtest_fans.py` measures it (p10 to p90 hit rate, CRPS as a percentage of price,
direction hit) walk-forward, and the live `kronos_fan_v2` / `baseline_fan_v1` log grades it as time passes. Out of sample (2020-26, 12 daily series) Kronos
loses to the baseline: 1-month CRPS 8.4% vs 6.3% of price, 80% band hit 74% vs 83%, direction 47%. It is shown as a comparison, not a forecast.

## Fixed model parameters

These are constants, not fitted values:

- `R = 0.05` in `core/forecast.py`, the rate in the Breeden-Litzenberger density (card 1). There is no dividend yield, so
  the SPY forward is biased up.
- `risk_free_rate = 0.05` in `GEX_PARAMS` (`core/metrics.py`), used for the gamma calculation.
- `VOL_CONTROL_AUM = 400e9` in `core/forecast.py`, the assumed vol-control equity notional (card 8).

## Lineage

`python main_pipeline.py catalog [--run RUN_ID]` prints each snapshot metric with its source, its derivation and its
path in the snapshot.
