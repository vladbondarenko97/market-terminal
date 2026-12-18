# Value changes

This file records every change to **how a value is computed**. A reader comparing two runs, a chart that spans a
change, or an old email against a new one should be able to explain any jump from this page.

## Rule

When you change how a stored value is computed:

1. Bump the version constant of that model (table below). The version is stored with the value in each snapshot, so
   old and new runs stay distinguishable.
2. Add a bullet under [Changes](#changes): what the value was, what it is now, and why.
3. Do not edit old snapshots. They keep the old version and the old value. See
   [Architecture: design rules](architecture.md#design-rules).

## Model versions

| Constant | Current value | Covers |
|---|---|---|
| `VMRI_VERSION` (`core/metrics.py`) | `vmri_v1` | VMRI formula and tiers |
| `MMRI_VERSION` (`core/metrics.py`) | `mmri_v1` | MMRI (Gregory Mannarino): (DXY x 10Y yield) / 1.61, tiers 100/200/300 |
| `GEX_VERSION` (`core/metrics.py`) | `gex_v2` | Dealer gamma exposure and walls |
| `ZERO_GAMMA_VERSION` (`core/metrics.py`) | `zero_gamma_v1` | Zero-gamma level |
| `FLOW_VERSION` (`core/metrics.py`) | `block_flow_v3` | Block flow: SIP trades (Alpaca) with the off-exchange share; Databento sides before v3 |
| `MAX_PAIN_VERSION` (`core/metrics.py`) | `max_pain_v2` | Max pain and top contracts |
| `DIVERGENCE_VERSION` (`core/metrics.py`) | `oi_divergence_v2` | OI divergence |
| `EXECUTION_VERSION` (`core/metrics.py`) | `execution_v2` | Execution engine votes and ticket |
| `FEATURES_VERSION` (`core/metrics.py`) | `features_v1` | `<model_features>` block in the tactical XML |
| `VERSION` (`core/forecast.py`) | `forecast_v3` | Forecast Lab cards 1–9 |
| `VERSION` (`core/refining.py`) | `refining_v1` | Diesel & refining and EIA inventory models (cards 10–11) |
| `INTRADAY_VERSIONS` (`core/chartfans.py`) | `kronos_fan_intraday_v1`, `baseline_fan_intraday_v1` | CHART tab 1h (24 steps) and 5m (48 steps) fans of SPY and SLV, stored in `chart.db` `v2_chart_fans` (not in the snapshot) |
| `FANS_VERSION` (`core/fans.py`) | `fans_v2` | Scenario fans (`fans` snapshot block) and the `kronos_fan_v2` / `baseline_fan_v1` forecast log rows |
| `CHAOS_VERSION` (`core/chaos.py`) | `chaos_v1` | Chaos / Peace index (card 14) |
| `STUDY_VERSION` (`core/chaos.py`) | `regime_study_v2` | The regime study of card 14 (`chaos.long.study`: base rates, early-warning onsets) |
| `BITCOIN_VERSION` (`core/bitcoin.py`) | `bitcoin_v2` | BITCOIN tab block: price and cycle, on-chain, leverage, flows, checklist rows and verdict |
| `REGIME_VERSION` (`core/regime.py`) | `regime_v2` | R · Market Regime / Shock Reader block (`regime`): the regime, its readings, the forced-selling rows, the playbook rows and THE READ |
| `FLOWPROJ_VERSION` (`core/flowproj.py`) | `flowproj_v1` | The forced-flow projection of card R (`regime.flow_projection`): price scenarios, 30-session time paths, the rebuilt daily history |
| `FEDOPS_VERSION` (`core/fedops.py`) | `fed_ops_v4` | Fed / Treasury operations block and its summaries (card 15) |
| `SHANGHAI_VERSION` (`core/metrics.py`) | `shanghai_dated_v1` | Date-paired Shanghai silver spread (`shanghai.dated`) |
| `EAGLE_VERSION` (`core/metrics.py`) | `eagle_premium_v1` | Silver Eagle premium statistics, units-sold flow and dealer-book summary (`ebay.premium`, `ebay.flow`, `ebay.book`) |
| `PAPER_PHYSICAL_HISTORY_VERSION` (`core/metrics.py`) | `paper_physical_history_v1` | Paper:physical ratio history statistics (`paper_physical.history`) |
| `SCHEMA_VERSION` (`core/lake.py`) | `v2.1` | SQLite `v2_*` schema, stored on every `v2_runs` row |
| `HORIZON_VERSION` (`core/positions.py`) | `horizons_v2` | Engine ticket +1D / +1W / +2W values. Not stored in a snapshot: positions are priced when the terminal asks, so the version is returned as `_version` inside each ticket's `horizons` dict. |

Each run also stores `code_version` (the short git commit, with `-dirty` if the tree had uncommitted changes) in
`v2_runs`, so any snapshot can be traced to the code that produced it.

## Changes

Newest first, then the changes that came with the v2 pipeline.

- **Bitcoin price no longer read from a stopped chart store** (`bitcoin_v2`, 2026-12-17): `bitcoin.price` (and `bitcoin.history.price`) uses Coin Metrics PriceUSD whenever its newest day is more than a day later than the stored BTC-USD daily bars (before: only when the bars were missing or shorter than 1,400 days). The Mac's chart store stopped on 2026-11-16 when the CHART tab moved to Oracle, so runs from then to this fix show the 2026-11-15 close ($65,305) as the price and compute the drawdown, 200-week MA comparison, Mayer multiple and 30-day return from it. `bitcoin.price.status` is now `stale` (with a `reason`) when the newest close is more than 3 days old, as `bitcoin.onchain` already was. A `stale` price or on-chain part now leaves the checklist rows built from it `missing` with its reason (before: they were graded on the old values), and makes the block `partial`.
- **Block flow from the SIP tape** (`block_flow_v3`, 2026-12-12): `flow.SPY`, `flow.SLV`, `flow.SPY_5d` and
  `/api/darkpool` read Alpaca's free SIP trades (every US venue) instead of Databento `DBEQ.BASIC` (a few exchanges;
  the account answered HTTP 402 from 2026-11-13, so those blocks were `missing` until this change). What changes
  meaning: (1) the session is the previous complete NYSE session (a New York calendar day, extended hours
  included); Databento's T+1 window was the UTC day before yesterday on most days. (2) Coverage is the whole tape,
  so block volume, notional, VWAP and the largest block include off-exchange prints that DBEQ.BASIC never had;
  values are not comparable with earlier rows. (3) The tape has no aggressor side: every print is `N`, buy and sell
  aggressor volume are 0 and the bias is always the VWAP heuristic (it already was for SLV). (4) New keys
  `off_exchange_volume` and `off_exchange_share` (block volume with SIP exchange code `D`, FINRA ADF/TRF),
  `trades_scanned`, and `source` `alpaca:sip` (on `trade.block` observations too). (5) `flow.SPY_5d` is the latest
  session's fetch plus the blocks earlier runs stored for the 4 sessions before it (`sessions_held`; `partial`
  until five sessions are stored, or when the latest fetch failed), not one 7-day request. No request limit: every
  trade of the session is read and only blocks are kept, so `limit_hit` no longer occurs. (6) A block is a regular
  print: corrected or cancelled trades and average-price (W), derivatively priced (4), qualified contingent (7),
  contingent (V), prior reference (P) and official open/close (M, Q) prints are left out. (7) `trades_captured` is
  the trades read for the session (was the trades returned, up to the limit); `first_trade` and `last_trade` are
  now the first and last block.
- **Forced-flow projection on card R** (`regime_v2`, `flowproj_v1`, 2026-11-21): new key `regime.flow_projection`; no earlier value changes meaning. ESTIMATES from stored data (`core/flowproj.py`): extra forced flow for SPY moves of -10..+5% in 0.5% steps from spot (leveraged-ETF rebalance AUM x L(L-1) x move; the CTA position change of card 3's replicated model x $100B for a full position, range $50-150B; dealer hedging as minus the integral of a gamma linear in price through zero at the zero-gamma level, constant without one, because the snapshot stores net GEX at spot only; vol-control re-targeted with the move added, $400B, range $300-500B), each relative to an unchanged next close; vol-control exposure over the next 30 NYSE sessions under alternating daily moves of 0.8%, the last 5 sessions' root-mean-square move and 2%, with the re-leveraging date (the session after the path's lowest exposure when it buys +$5B or more from there); the CTA exposure held at a flat price; and the daily estimate rebuilt over the last 252 sessions (vol-control and CTA from the closes; leveraged ETFs and dealer gamma only on days a stored live run has their inputs). The regime's version moves to `regime_v2` because THE READ's facts now carry the projection's summary, the -2/-5/-10% totals and the re-leveraging dates. `forecast.vol_control_exposure()` is card 8's formula moved to module level (no value changes). The CHART tab's series `regime.forced_flow` reads the rebuilt daily total.
- **Market Regime / Shock Reader added** (`regime_v1`, 2026-11-20): new snapshot key `regime`; no earlier value changes meaning. New values, all thresholds fixed in code
  (`core/regime.py`, printed next to each reading): the regime is the first matching rule of RECESSION-TYPE BEAR (credit stress and Sahm >= 0.5 or 12-month recession probability >= 30%),
  CREDIT STRESS (HY OAS > 4.5% or +1 pt in 3 months), LIQUIDITY SQUEEZE (net liquidity 20-day change <= -2.5% of its level, or SOFR - EFFR >= 0.10 pt, or Standing Repo Facility take-up >= $10B),
  PANIC UNWINDING (the previous run was a shock or an unwinding, VIX/VIX3M < 1, Chaos down 3+ points on the day), VOLATILITY SHOCK (VIX up 20%+ on the day, or VIX/VIX3M > 1, or VVIX >= 120;
  "no credit/recession confirmation" only with HY OAS < 4%, recession probability < 30% and Sahm < 0.5, else "credit/recession watch"), else CALM. The forced-selling rows reuse the Forecast
  Lab flows (card 8) unchanged and add status cut-offs (vol-control 5-session estimate beyond +-$10B, leveraged-ETF rebalance beyond +-$1B, a 1M CTA flip level within 3%, negative dealer gamma).
  The playbook rows are Vlad's tranche conditions; "retest without a new low" = the 30-session low of SPY closes is 5+ sessions old, price rebounded 3%+ since and now sits 0-2% above it.
  THE READ is model text (the picked local model, else Sonnet), stored with the model's name; its numbers are checked against the facts it was given.

- **Bitcoin free feeds added** (`bitcoin_v1`, 2026-11-21): new parts `onchain_delayed`, `leverage.liq_live`, `oi_live`, `funding_live`, `bgeo`; the Deribit funding part no longer carries the `liquidations` text. No existing value changes meaning; the new rows are not graded.
- **Bitcoin tab added** (`bitcoin_v1`, 2026-11-20): new snapshot key `bitcoin` and observation `bitcoin.ibit_shares`; no earlier value changes meaning. New values: the
  200-week MA (mean of the last 1,400 daily closes), the Mayer multiple (price / 200-day MA), the realized cap (market cap / MVRV, because Coin Metrics' free API refuses
  `CapRealUSD`), the realized price (realized cap / supply) and the **MVRV Z-score = (market cap - realized cap) / sample standard deviation (ddof 1) of market cap over all days to that date**
  (expanding window, so a past day's Z never uses later data; no value before 365 days of history). Hash ribbons use 30- and 60-day means of the hash rate; "recovery" means the
  30-day mean crossed back above the 60-day within 30 days. The verdict counts only rows graded on history (none until phase 4), so it is NO CALL or HOLD. Signal Watch gets two `BTC` rows.

- **CHART tab fans** (`kronos_fan_intraday_v1`, `baseline_fan_intraday_v1`, 2026-11-10): new, not a change to an existing value.
  `bars --fans` builds 1h and 5m fans for SPY and SLV from the stored Parquet bars (the last 401 bars; the baseline bootstraps
  the trailing 504 bar returns, overnight gaps included; Kronos gets naive New York times and no spread widening, which was
  fitted on daily series only), on a 04:00-20:00 New York trading-day grid of future bars. They are not backtested. The daily
  fans for symbols and series the snapshot does not forecast reuse `kronos_fan_v2` / `baseline_fan_v1` unchanged.

- **Kronos fans fed returns** (`fans_v2`, 2026-11-03): Kronos now sees each bar as log(open/high/low/close / previous
  close) instead of raw prices, samples at T 1.3 (was 1.0), and its log spread around the median is widened by 1.15 at
  step 5 and 1.10 at step 20 (linear between). Raw prices z-scored over a trending 400-bar window made the fans drift
  (ULSD median -22%). T and the widening were picked on 2015-19 and tested once on 2020-26 (12 daily series, 516
  origins): 1-month CRPS 8.4% of price (price-fed v1 settings: 13.5%; baseline 6.3%), 80% band hit 74% (v1: 26%;
  baseline 83%). Kronos still loses to the baseline, and the card says so (`kronos.verdict`). The forecast log model is
  now `kronos_fan_v2`; `kronos_fan_v1` rows stay as they are and are no longer graded. Backtest and live-score observations are now
  tagged with the model version (`derivation` = `kronos_fan_v2` / `baseline_fan_v1`), and `GET /api/fans/scorecard`
  reads only current versions: the baseline keeps its v1 scores, Kronos shows scores again after
  `scripts/backtest_fans.py` is re-run. Weekly EIA Kronos fans are fed returns too but not widened (fitted on daily
  series only). Baseline fans are unchanged (`baseline_fan_v1`).
- **Scenario fans added** (`fans_v1`, 2026-10-31): new snapshot key `fans`: per series 100 simulated paths and p10/p25/p50/p75/p90
  per step from Kronos-small (T 1.0, top_p 0.9, 400-bar lookback, independent samples) and from a baseline (bootstrap of the
  trailing 504 daily log returns; seasonal week-over-week resampling for EIA series; joint bootstrap for the crack spreads and
  days of supply). Values are rounded to 4 significant digits and seeded per run date, so `replay` of a snapshot is exact. Live runs also log
  `kronos_fan_v1` / `baseline_fan_v1` rows (1w = step 5, 1m = step 20) into `v2_forecasts`. Snapshots before this change have no
  `fans` key. Side effect: `^VIX` and `^TNX` daily history is now fetched for 5 years instead of 1, so `price_stats` for `VIX` and
  `TNX` reports a larger `bars`; the 252-day percentile windows (`VIX_1y`, `TNX_1y`) are unchanged.
- **MMRI added** (`mmri_v1`, 2026-10-31): the Mannarino Market Risk Indicator, `(DXY x 10Y yield) / 1.61`, credited to
  Gregory Mannarino, with his tiers (below 100 LOW RISK, below 200 MODERATE RISK, below 300 HIGH RISK, else EXTREME
  RISK). It is the `base_stress` component of `vmri_v1` stored under its own name from the same inputs, so the two
  agree on every run where both exist. Snapshots committed before this change have no `mmri` key; their MMRI history
  is the same number, recomputed by `/api/vmri_history` from the stored DXY and 10Y_Yield columns. `vmri_v1` is
  unchanged.
- **Chaos / Peace regime study** (`regime_study_v2`, 2026-10-30, found by an audit): a day that was already above the
  start bound (30) but not yet in an episode, because an episode starts on its third day above the line, no longer counts
  as an onset or as a base day. Those days were near-certain hits. On the history up to 2026-10-30, VIX ≥ VIX3M goes
  from `tested` (n 38, 44.7% vs 13.5%) to `none` (n 23, 21.7% vs 12.1%), breadth from 45.0% (n 60) to 37.0% (n 46),
  momentum from 17.2% to 13.1%, and the 20-day base rate from 13.8% to 12.3%. "Score 15 to 30" keeps 38.9% (n 54). The
  score itself (`chaos_v1`) does not change. The study block now carries `version`. On a day already above 30 but
  not yet in an episode, the conditions read as not active (`null`), because the hit rates do not describe such days.
- **Signal Watch, engine row** (`forecast_v3`, 2026-10-30): the row's evidence grade is `none` instead of a hard-coded
  `thin`. A fired engine ticket now reads "No trade on this alone; use as confirmation" instead of "Buy … · half size
  (small sample)", and its phone alert is no longer a high-priority Buy. The engine passes no evidence gate.
- **Evidence gate** (`core/watch.py` `grade()`, 2026-10-30): the "better than baseline in both halves" test now needs
  cases in both halves. Before, a rule whose cases all fell in one half passed that test by default. This affects the
  Day Scanner, Edge Lab, the regime study (`regime_study_v2`) and card 14's election and lever studies. Those two stay
  under `chaos_v1`, because that constant is also the stored key of the daily score history (`chaos.score` rows are read
  back by `derivation`), so bumping it would orphan the history. Compare their grades across this date with this note
  in mind.

- **Fed / Treasury operations** (`fed_ops_v4`, October 2026): new keys only: `repo.markets.*.peak_12m` and `peak_all_time`,
  `repo.rrp_trend` (a sentence), `auctions.by_tenor.*.last_direct_pct` and `last_indirect_pct`. The terminal rebuilds an
  older block from the stored rows, so these are there before the next run.
- **Fed / Treasury operations** (`fed_ops_v3`, October 2026): `repo.monthly` keys renamed: `rrp_bn` and `repo_bn` (the
  month's mean daily balance) are now `rrp_avg_bn` and `repo_avg_bn`, next to the new `*_max_bn`, `*_last_bn` and `*_last_date` (the period's last day with an operation); the
  rate means are `sofr_avg`, `tgcr_avg`, `bgcr_avg`, `effr_avg` and SOFR volume is `sofr_volume_avg_bn`. New: `repo.yearly`
  (same fields per year), `ago` on each market and rate, `buybacks.this_year_vs_last_year_same_dates`.
- **Fed / Treasury operations** (`fed_ops_v2`, October 2026): `auctions.upcoming` now comes from the newest captured
  auction calendar, without auctions that already have a stored result, and `auctions.upcoming_status` is `fresh`, `stale`
  (that run's fetch failed: the earlier calendar is shown, with `as_of`) or `missing` (no calendar captured). In `fed_ops_v1`
  a failed fetch gave an empty list with status `missing`. New keys, no other change of meaning: `buybacks.largest_5`,
  `buybacks.yearly[].by_operation_type`, `auctions.by_tenor[].by_year`.
- **Fed / Treasury operations** (`fed_ops_v1`, new, October 2026): snapshot key `fed_ops` and observations `fedops.repo_day`,
  `fedops.ref_rate`, `fedops.buyback`, `fedops.auction`; no earlier value changes meaning.
- **Chaos / Peace Treasury-supply levers** (`chaos_v1`, October 2026): the "Treasury bills offered" and "Treasury coupons
  offered" lever rows were always `missing` ("no auction records") because the fetcher read an `auctionDate` field TreasuryDirect
  does not send. The auction date is now the competitive close date, so both rows carry values from the next run. They sit
  outside the score, so the score is unchanged and the version stays `chaos_v1`.

- **Chaos / Peace long history** (`chaos_v1`, October 2026): new key `chaos.long` (history span, eras, stress episodes, the regime study,
  chart markers) and new observations `chaos.score`, one per day back to 1930. `chaos.election` now follows the next general election
  and carries `kind` (it reads 2026-11-03 until 60 trading days after it, as before); `chaos.event_study` gained presidential rows, rows
  for the score itself and the keys `kind` and `unit`, with the midterm rows unchanged. The score formula and every existing value are
  unchanged, so the version stays `chaos_v1`. The run makes up to nine more requests when its long captures are over 30 days old
  (full daily histories of SPY and seven volatility indices, and FRED `USEPUINDXD` and `USREC`).
- **Card statistics moved into the run** (`eagle_premium_v1`, `paper_physical_history_v1`, October 2026): the Silver Eagle premium statistics,
  the units-sold flow, the dealer-book summary and the paper:physical history statistics are computed by the pipeline and stored
  (`ebay.premium`, `ebay.flow`, `ebay.book`, `paper_physical.history`). They were worked out per request by `/api/arbitrage_history` and in the browser. Same definitions and the same
  numbers; they now carry a version and can be replayed. The cards show them from the first run made with this code. No existing stored
  value changed.
- **Shanghai silver spread** (`shanghai_dated_v1`, October 2026): new snapshot key `shanghai.dated`. It pairs each SGE silver benchmark with the
  SI=F close and the CNY=X close of the same date; terminal panel 14 shows it. The older values (`shanghai.premium_tax_adj`,
  `shanghai.raw_spread`, the ledger column `SHFE_Premium`) are computed as before: the newest fix the source returns, which is 2 to 8 days old,
  against the run-time COMEX quote. No existing stored value changed. The run makes one more request (CNY=X, 5 years of daily closes).
- **SLV / SPY flow sides in the terminal** (`/api/institutional_history`, panel 9, October 2026): the route adds the stored side information
  per row. The ledger columns `DP_Bull_Vol` and `DP_Bear_Vol` are unchanged: they are the volume whose trade side the feed reported, which is 0
  for SLV in every run since 2026-09-29, so the panel now also draws the unknown-side volume, split by price against VWAP and marked as a guess.
- **Silver Eagle premium history** (`/api/arbitrage_history`, terminal panel 5, October 2026): every premium is now the retail price over the
  silver futures price recorded by the same pipeline run (`macro_master_ledger`: `Retail_Silver_Cheapest`, `Retail_Silver_Avg`, `COMEX_Silver`).
  The route used to serve the premium columns of `physical_arbitrage_ledger.csv`, whose benchmark was a fixed $67.80 in 69 rows and a stale
  price in many more before 2026-09-29: that series ran from -2.1% to +39.0%, the paired one runs from 8.2% to 20.7%. Rows of the last
  two weeks are identical in both. `labels` now carry the year (`YYYY-MM-DD HH:MM`), and scans started by hand with the Silver Eagle
  button no longer appear in the history (they are still appended to the CSV). No stored value and no model version changed.

- **Forecast Lab card 7 (`forecast_v2`)**: `calendar.effects` gained `payrolls_day`, `ppi_day`, `gdp_day`, `pce_day`,
  `retail_sales_day` and `fomc_minutes_day` rows (release-day close-to-close, each also graded with `core.watch.grade()`), and a
  `fed_speaker_day` row (days with at least one speech by a Fed Board member: Chair, Vice Chair or Governor, from the Fed's speech list; same grading).
  Existing rows and `upcoming_7d` are computed as before; no existing value changed.
- **News section and release calendar**: new snapshot key `news` and `calendar.upcoming_releases`; `/api/macro_news` now reads
  the stored `news` section instead of one live Yahoo feed. No existing stored value changed.
- **Chaos / Peace index** (`CHAOS_VERSION` `chaos_v1`, new): snapshot key `chaos`; no earlier value changes meaning. The ^VIX history
  behind `price_stats.VIX` stays 1 year; the index fetches its own 3-year ^VIX and the six new volatility series.

- **Terminal live routes** (computed per request, never stored; listed here because the numbers on screen move):
  - `/api/gex` computes zero gamma with the pipeline's `gex_profile()` (`gex_v2`, `zero_gamma_v1`) instead of
    returning spot; walls and strikes come from the same profile.
  - `/api/darkpool` reads Databento sides the pipeline's way (`block_flow_v2`: `B` buy, `A` sell, `N` unknown), so its
    bias and BUY/SELL labels are the opposite of before. It uses the VWAP heuristic when less than half the block
    volume has a known side, and says which method it used.
  - Time Arbitrage: the oscillator is the mean of the components that have data (it divided by 3 even when GEX and
    DIX were empty); IV bleed, vanna and charm use the 15 strikes nearest spot and the probability matrix the 5
    nearest (they used the lowest strikes); contracts with unknown open interest are skipped, not weighted as 1.
  - `/api/option_calc` uses the requested ticker's realised volatility (it always used SPY's) and reports
    `market_price: null` when there is no quote (it showed the Black-Scholes price as if it were one).
  - No invented fallbacks: where these routes used VIX 20, IV 0.20, a 5% rate, 15% volatility or zero gamma 0.5%
    below spot, the value is now `null` with a reason.
- **Engine ticket horizon marks** (`HORIZON_VERSION` `horizons_v1` to `horizons_v2`): the `market` basis of the
  +1D / +1W / +2W values used the **first** mark recorded on the target day (the opening run's chain). It now uses the
  **last** one (`positions._market_mark()`), the run closest to the close. Tickets whose target day had both a
  morning and an afternoon run change value; days with one run do not. The change applies to every ticket the next
  time the terminal asks, old ones included, because these values are computed on request and never stored.
- **Macro ledger `GEX`**: the column was written empty by every run. It now holds SPY's net dealer gamma from the run's
  snapshot (`options.SPY.gex.net_gex`, USD of delta change per $1 move, the same figure and unit as
  `institutional_ledger.Net_Gamma`), and stays empty when the run has no GEX. `DIX` is still always empty (no data
  source). Rows already written stay empty. The terminal's oscillator reads this column, so its GEX component starts
  to take part once a few live runs have filled it (30-day baseline).
- **Which snapshot is "latest"**: `v2_latest_snapshot` used to be the newest committed snapshot of any run, so an
  `--offline` test run replaced the live run in the terminal, `replay` and the legacy wrapper scripts. It is now the
  newest committed **live** snapshot, and the newest of any other mode only when no live one exists. No stored value
  changes; the view definition is replaced in place by `lake.migrate()`.
- **CME volume backfill**: a run now requests every listed workbook the lake does not hold (newest first, still capped
  by `--cme-max-files`), including trade dates older than the newest one held; it used to request only newer dates.
  When an old gap fills, series that look back over history (percentiles, divergence baselines, the 30-session
  window) can move on the next run. Nothing already stored changes.
- **Forecast Lab without inputs**: with no price history the build used to raise and the whole `forecast` block was
  stored as `error`; every card is now `missing` with its reason and the block is `partial`. The `positioning` block's
  top-level `status` is `missing` (it was `fresh`) when neither COT group nor the SLV trust reading is available. No
  number changes, so `forecast_v1` is unchanged.
- **Imports**: `daily_market_report.txt` in a daily folder is no longer imported as a payload (the rule meant to skip
  rendered reports never ran). No stored value changes.

These changes came with the v2 pipeline, against the legacy scripts it replaced.

- **Databento sides**: `A` = sell aggressor, `B` = buy aggressor, `N` = unknown (was reversed). DBEQ.BASIC
  prints ≥ 10,000 shares carry `N`, so "DP Sentiment" uses the legacy price-vs-VWAP rule for those prints and
  is labelled *VWAP heuristic*. `DP_Bull_Vol`/`DP_Bear_Vol` now hold provider aggressor volume only. The section
  is labelled a block-flow proxy (venue not verified).
- **Zero gamma**: computed (spot where net GEX flips sign, ±10%), else null with a reason. It no longer copies spot.
  This applies to the pipeline snapshot, and the terminal's live `/api/gex` route now computes it with the same
  function (`metrics.gex_profile()`); it used to return spot there.
- **GEX walls**: one window (±10%, first 3 expirations) for SPY and SLV (SLV used ±15% before).
- **Max pain / top contracts**: contracts with unknown OI/volume are excluded, not counted as 0.
- **COMEX**: display in M oz (`99.21M oz`, previously `99,207,707.60M oz`); rows keyed by the report date inside
  the workbook (downloads were labelled with the download date); adjustments shown separately.
- **Calendar**: this week + next week feeds, one dataset for both sections; times converted from UTC (they were
  labelled EST); a failed feed says "unavailable", never "no events".
- **eBay benchmark**: the run's SI=F quote; no hardcoded $67.80 fallback.
- **Execution engine**: same weights; a vote whose inputs are missing is shown as missing (not 0).
- **War Room tiers**: the card now uses the same four tiers as the server and the ledger (below 150 low, 150–250
  moderate, 250–350 elevated, 350+ systemic). The card used to call 150–250 "elevated" and 250+ "systemic". The
  decorative bell curve is replaced by a histogram of the VMRI scores actually recorded in `macro_master_ledger.csv`.
- **Days of supply**: crude now has one (commercial stocks ÷ 4-week average refinery crude runs); it was blank before.
- **Charts**: single-axis panels, true date windows, legacy PNG names; stale inputs are marked; charts 9–11
  use the local formulas found in `visualize_volume.py`.

