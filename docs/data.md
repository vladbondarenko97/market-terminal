# Data

How the project stores what it collects: the SQLite tables and views in `portfolio.db`, the snapshot, the legacy
ledgers, every file in the data folder and in each daily folder, and what the upload sends. For contributors who
read or write storage, and for operators who back up or move the data folder. For where the folder lives see
[Configuration](configuration.md#data-folder); for the commands that create these files see
[Operations](operations.md).

## Overview

The data folder (`CME_Data/`) is never part of the repository: it sits next to it, or inside it and git-ignored
(see [Configuration](configuration.md#data-folder)). Its main file is `portfolio.db`, one SQLite database
with two kinds of content:

- **Legacy ledger tables.** The original append-only history (`macro_master_ledger`, `comex_inventory_history`
  and others). Most also exist as CSV files next to the database. See [Legacy ledgers](#legacy-ledgers).
- **The v2 lake.** Eight `v2_*` tables, one view, two triggers and three indexes that keep every raw provider
  response, typed observations, run records and one immutable snapshot per run. See
  [SQLite: v2 lake](#sqlite-v2-lake).

The lake is additive. `lake.migrate()` in `core/lake.py` runs `CREATE ... IF NOT EXISTS` and `ALTER TABLE ADD
COLUMN`; it never drops or rewrites a table, a column or a row. The one exception is the view
`v2_latest_snapshot`, which holds no data: `migrate()` replaces it, atomically, when the definition stored in the
database differs from the one in the code. Every writer calls `migrate()` first, so the schema appears on first
use. All lake writes take one process-wide lock and use short transactions; none is held open across a network
call. The code never sets `journal_mode`: a new database uses SQLite's default rollback journal.

**Read-only reads.** `lake.connect_readonly(path)` opens the database with `mode=ro` and the same row factory as
`lake.connect()`. It cannot write or create anything: a missing file or a missing table raises
`sqlite3.OperationalError`. The terminal's `/api/positions` and `/api/forecast` use it, and `positions.list_live()`
and `forecast.scorecard()` run no DDL, so on a database no pipeline run has migrated yet they raise
`OperationalError` (the routes turn that into a 503) instead of creating tables from a GET request.

## SQLite: v2 lake

Defined in `core/lake.py` (`MIGRATIONS`). Timestamps are ISO-8601 text.

| Object | Kind | Holds | Written by |
|---|---|---|---|
| `v2_runs` | table | One row per run, including replays: `run_id`, `mode` (`live`, `offline`, `replay`), `trigger`, `status`, start and finish time, `run_folder`, `code_version` (git short hash, `-dirty` if modified), stage and source summaries, `artifacts_json` (file hashes, chart outcomes), `delivery_status` and `delivery_detail`, `error`, `parent_run_id` (replays) | `lake.create_run()`, `lake.update_run()` from `main_pipeline.py` (`run`, `replay`, `resend`) |
| `v2_payloads` | table | Raw captures, one row per unique content (`sha256` is unique, so identical responses are stored once). Content is zlib-compressed except `xlsx`, `png`, `zip`, `gzip`. Also `kind`, `source`, request, `source_date`, a parsed copy, coverage and `status` (`ok`, `invalid`, `rejected`). Credentials are removed from text formats before hashing. | `lake.store_payload()`: `SourceSession.fetch()` in `core/sources.py`, `acquire_cme()` in `core/collect.py`, `core/importer.py`, `main_pipeline.py run` (report text and `email.eml`) |
| `v2_fetch_log` | table | One row per provider request: source, request, elapsed time, `outcome` (`ok`, `error`, `login_required`, ...), HTTP status, `payload_id`, redacted detail | `lake.log_fetch()` |
| `v2_observations` | table | Typed facts: `metric_id`, `entity`, `dims_json`, `observed_at`, `value_num` / `value_text` / `value_json`, `unit`, `status`, `reason`, `source`, `payload_id`, `run_id`, `derivation`. `identity` (a hash of metric, entity, dimensions, time, source, value, status, derivation) is unique and inserts use `INSERT OR IGNORE`, so a repeated fact is stored once while a revised value at the same time is kept as a new row. | `lake.record_observations()`: the capture step of every run (`collect.context_observations()`), `acquire_cme()`, the importer, refinery event capture |
| `ix_v2_obs_metric`, `ix_v2_obs_run` | index | `v2_observations` on (`metric_id`, `entity`, `observed_at`) and on `run_id` | created by `migrate()` |
| `v2_snapshots` | table | One immutable report document per run: `context_json`, `context_sha256`, `schema_version` (`v2.1`). `run_id` is unique. | `lake.commit_snapshot()` |
| `ix_v2_snap_time` | index | `v2_snapshots(created_at)` | created by `migrate()` |
| `v2_snapshots_immutable` | trigger | Aborts any `UPDATE` on `v2_snapshots` (`v2_snapshots rows are immutable`). | created by `migrate()` |
| `v2_snapshots_no_delete` | trigger | Aborts any `DELETE` on `v2_snapshots` (`v2_snapshots rows cannot be deleted`). | created by `migrate()` |
| `v2_latest_snapshot` | view | One row: the newest snapshot of a **live** run whose status is `committed`, `completed` or `completed_with_warnings`. Only when no live run has such a snapshot does it fall back to the newest of any other mode (an offline run), so an offline test run never hides a live one. Ordered by (`mode = 'live'` first, then newest `created_at`). `lake.load_snapshot()`, `replay`, `resend`, `catalog`, the legacy wrapper scripts and the terminal read this. | created (or replaced when its definition changed) by `migrate()` |
| `v2_imports` | table | Log of imported files: `path`, `sha256`, size, `kind`, `parser_version`, `status`, rows. Unique on (`path`, `sha256`, `parser_version`), which makes `import-history` idempotent. | `importer._record_import()`; also `acquire_cme()` for files it archives |
| `v2_trade_signals` | table | One engine ticket per live run, including CASH: contract, entry bid/ask/last/mid, entry IV, volume, open interest, score, bias, `starred`, `deleted_at` (hidden, not removed), `source` (`engine_run` or `email_archive`). `run_id` is unique (`email:<Message-ID>` for recovered emails). | `positions.record_signal()` and `insert_signal()` (live runs; `scripts/import_email_positions.py`); `toggle_star()` and `stop_tracking()` from the terminal |
| `v2_forecasts` | table | One row per logged forecast (`run_id`, symbol, model, horizon, `target_date`, spot, `p_up`, 68% range, direction, vol). Unique on (`run_id`, `symbol`, `model`, `horizon`). Graded by `forecast.scorecard()` once the target date passes. | `forecast.record_forecasts()` (live runs only); the table itself is created by `migrate()` |

Nothing else in the project creates a `v2_*` object. Refinery outages, EIA series, option-position marks and the
SLV trust are not separate tables; they are observations and payloads (below).

Run `status` values: `running`, `committed` (snapshot stored, export pending), `completed`,
`completed_with_warnings`, `failed` (before the snapshot was committed), and `interrupted` (a run that was still
`running` when it was killed; the next run marks it). `delivery_status` values: `smtp_accepted`, `bounced` (set by a later run that found the bounce notice), `failed`,
`outcome_unknown`, `skipped` (email not configured), `not_requested` (`--no-deliver`, offline, replay) and
`attempting`. The manual helpers `download_volume.py`
and `update_inventory.py` store payloads under the pseudo run ids `manual-download` and `manual-inventory`, which
have no `v2_runs` row.

### The snapshot

`v2_snapshots.context_json` is the complete report context for one run. `collect.build_context()` assembles it,
`main_pipeline.run()` adds an `appendix` (the AlphaFlow text), `lake.commit_snapshot()` stores it, and the run then
reloads it so that renderers read only what was stored. NaN and infinity become `null`. Committing the same
`run_id` again with identical content is a no-op; with different content it raises an error.

Top-level sections: `run`, `calendar`, `inventory`, `cme_volume`, `prices`, `shanghai`, `ratios`, `macro`,
`vmri`, `mmri`, `paper_physical`, `oi_divergence`, `es_put_call`, `options`, `flow`, `technicals`, `weather`, `breadth`,
`execution`, `ebay`, `sources`, `stage_seconds`, the model-feature sections from `extended_features()`
(`price_stats`, `vol_regime`, `cme_positioning`, `silver_options_cme`, `inventory_trend`, `silver_basis`,
`regime_context`), `position_marks`, `forecast`, `refining`, `fans`, `chaos`, `fed_ops`, `bitcoin`, `regime`, `news` and `appendix`. A section that could not be built is
`{"status": "missing", "reason": "..."}`. The daily file `report_snapshot.json` is this document, indented.
`python main_pipeline.py catalog` lists the metrics with their paths.

`flow` holds one block per symbol (`SPY`, `SLV`, model `block_flow_v3`, `core/metrics.py block_flow()`) built from SIP trades of the previous complete NYSE session. Each block has `source` (`alpaca:sip`), `trades_scanned` (trades read for the session), the block totals, `off_exchange_volume` and `off_exchange_share` (block volume printed with SIP exchange code `D`, FINRA ADF/TRF, an off-exchange print) and `recent_prints` (each with its `exchange`). SIP prints have no aggressor side, so `bias_method` is `vwap_heuristic`. `flow.SPY_5d` is the five-session view: the latest session is fetched in the run, the 4 sessions before it come from the `trade.block` observations earlier runs stored (source `alpaca:sip`). A session with no blocks (including the latest when its fetch failed) makes it `partial` and is named in `reason`; `sessions_held` says how many sessions it holds. `trades_captured` is the number of trades read (`trades_scanned`) for SPY and SLV and the number of blocks for SPY_5d; `first_trade` and `last_trade` are the first and last block.

`bitcoin` (model `bitcoin_v2`, `core/bitcoin.py`) is the BITCOIN tab's block: `status` (fresh, partial when a part is missing or stale, missing), `reason`, `as_of`, `price` (price, ATH, drawdown, 200-week MA,
Mayer multiple, halving clock; from the stored `BTC-USD` daily bars of the chart store, or Coin Metrics `PriceUSD` when the bars are missing, under 1,400 days or more than a day older than Coin Metrics; `status` `stale` with a `reason` when the newest close is more than 3 days old), `onchain`
(market cap, MVRV, realized cap and price, MVRV Z, hash ribbons; Coin Metrics community API), `onchain_delayed` (`sopr`, `sth_sopr`, `sth_cost_basis`: BGeometrics free API, no key, about 6 days late; each part carries its own `as_of`, `lag_days` and a `days` series), `leverage` (`funding`, `dvol`: Deribit public API; `liq_live`, `oi_live`, `funding_live`: Coinalyze free API, key `COINALYZE_API_KEY`, BTCUSD/BTCUSDT/BTCUSDC perpetuals summed across exchanges, the newest liquidation day marked `partial`; `bgeo`: BGeometrics liquidations, open interest and funding, delayed and dated like the others), `flows` (`ibit`, `coinbase_premium`,
`stablecoins`, `cot`), `rows` (the 11 checklist rows), `verdict`, `history` (weekly `t`, `price`, `ma_200w`, `realized_price`, `mvrv_z`) and `source_errors`. Every part is
`{"status": "missing", "reason"}` when its source did not answer; offline runs have no Bitcoin part. The IBIT shares-outstanding day is stored as the observation `bitcoin.ibit_shares`
(`observed_at` the iShares as-of date, `value_num` shares, `dims.nav`), one per day, so the flow history builds up from the first run. The Coin Metrics capture (`kind` `coinmetrics_full`,
~1.5 MB) is taken once a month and each run adds a 21-day `coinmetrics_tail` on top of it; the DefiLlama capture keeps the last 120 days. BGeometrics' free plan allows 10 requests an hour and 15 a day per IP, so the six metrics (`kind` `bgeometrics_<metric>`, one request each over the last 120 days) are fetched at most once a day: a capture under a day old is reused by later runs; a 429 shows as that part's `reason`. Exchange balances have no free source and stay missing.

`regime` (model `regime_v1`, `core/regime.py`) is the R · Market Regime / Shock Reader block, built last in the run from the other blocks: `status` (fresh or missing with `reason`; HY OAS or every volatility
reading missing makes it missing), `key` and `regime` (CALM, VOL_SHOCK, VOL_SHOCK_WATCH, CREDIT_STRESS, RECESSION_BEAR, LIQUIDITY_SQUEEZE, PANIC_UNWINDING and their labels), `why` (readings against thresholds),
`readings` (every input with value, threshold, `met`, as-of and a reason when missing), `confirmation`, `previous` (the previous committed run's regime) and `changed`, `rules`, `forced_selling` (`rows`: value,
unit, direction SELL / BUY / NEUTRAL, status ACTIVE / quiet / missing, detail, reason; plus `active_sellers`, `sold_recent_usd`, `if_spy_down_2pct_usd`), `playbook` (FIRED / waiting / missing) and `read`
(`status`, `text`, `engine` local or claude, `model`, `generated_at`, `cost_usd`; or missing with a reason). Offline runs have the block without a read.
`regime.flow_projection` (model `flowproj_v1`, `core/flowproj.py`; an ESTIMATE, sell = negative USD) has `status` (missing with `reason` without dated SPY closes, spot or flows), `as_of`, `last_close_date`, `assumptions` (sentences), `summary` (the card's one line), `scenarios` (`spot`, `rows` per move from -10 to +5% in 0.5% steps: `move_pct`, `price`, `leveraged_etf`, `cta`, `dealer_gamma`, `vol_control` (null when that source is missing), `total`, `total_low`, `total_high`, `cta_windows_flipped`; `sources_in_total`, `missing` {source: reason}, `cta_flip_levels`, `zero_gamma`, `gamma_model`), `time_path` (`dates` of the next 30 trading days, `paths.calm|recent|stressed` with `label`, `daily_move_pct`, `exposure`, `flow`, `cumulative`, `cumulative_low/high`, `releverage_date`; `cta_flat` with `exposure_now`, `exposure`, `flow`, `cumulative`, `window_flip_dates`, `sign_flip_date`) and `history` (the last 252 sessions: `dates`, `close`, `sources` per source with null where an input is missing, `total`, `complete`, `note`).

`fans` (model `fans_v2`, `core/fans.py`) holds the scenario fans: `status`, `reason`, `version`, a `kronos` block (status, reason, model, input, spread, verdict, device, seconds)
and `series`, keyed by series id (12 daily markets and fuels, `crack.diesel`, `crack.321`, 6 weekly EIA stocks and utilization, 3 `days.*`).
Each series has `asof`, `last`, `hist`, the future `dates`, and `models.kronos` / `models.baseline`, each with `status`, `reason`, 100 `paths` and the quantiles `q`
(p10, p25, p50, p75, p90). A model without inputs is `{"status": "missing", "reason": ...}`. The block is about 280 KB of JSON (about 70 KB compressed) with both models
fresh for the daily series. The full shape is in [scenario-fans-contract.md](scenario-fans-contract.md). Live runs also write `kronos_fan_v2` and `baseline_fan_v1`
rows into `v2_forecasts` for the daily series that have a Yahoo symbol (horizons `1w` and `1m`). Live runs then grade those rows against the run's own closes and store one `fans.live_score` observation per series and model (`by_horizon`, `pending`, `graded_through`). `scripts/backtest_fans.py` stores `fans.backtest_origin` (one per series, model and origin
date) and `fans.backtest` (one summary per series and model) observations, with `derivation` = the model version they scored (`kronos_fan_v2`, `baseline_fan_v1`; rows written before fans_v2 carry `fans_v1`). `fans.live_score` is tagged the same way. The Kronos weights live in `<data folder>/models/kronos/` (`model/`, `tokenizer/`), not in the database.

`shanghai.dated` (model `shanghai_dated_v1`) is the date-paired Shanghai spread: `latest`, 90-day `stats` and a `series` of up to 400
fix dates, each SGE silver benchmark against the SI=F close and the CNY=X close of the same date. The other keys of `shanghai`
keep the older reading (the newest fix against the run-time COMEX quote), which the report and the macro ledger still use.

Four more model blocks back the Macro Direction cards: `ebay.premium` (`eagle_premium_v1`: the Silver Eagle premium with its 90-day
statistics over the macro ledger; a run without a reading stores the statistics of the readings so far, with the date of the newest),
`ebay.flow` (units sold between runs, from the `ebay.listing` records of earlier runs, with the per-listing maps `sold_prev` and
`sold_7d` keyed by item id), `ebay.book` (listing count, how many are for sale, cheapest and median premium) and
`paper_physical.history` (`paper_physical_history_v1`: the ratio's recorded range, rank and 30-day change). Each is
`{"status": "missing", "reason": ...}` when its inputs are missing. The entries of `ebay.listings` stay as the source returned them.

### Observations and payloads

`v2_observations.metric_id` families:

| Family | Examples |
|---|---|
| Catalog metrics (`core/catalog.py METRICS`, one per report value) | `quote.SLV.price`, `flow.SLV.block_vwap`, `options.SPY.call_wall`, `fred.WALCL`, `sge.*`, `comex.*`, `ebay.*`, `execution.*`, `run.generated_at` |
| CME facts | `cme.<product>.volume`, `cme.<product>.open_interest`, `cme.asset_class.row`, `comex.silver.registered`, `.eligible`, `.total`, `.depository`, `.reconciliation` and the change and adjustment fields |
| Per-run records | `options.<SYM>.gex_profile`, `options.<SYM>.selection`, `flow.<SYM>.summary`, `trade.block` (one per block print, source `alpaca:sip`), `execution.engine`, `vmri.components`, `mmri.score`, `ebay.listing`, `calendar.event` |
| Stored series and events | `fedops.repo_day` (one per NY Fed operation kind and day: `entity` `rrp`, `repo`, `repo_term` or `rrp_term`, `value_json` `{submitted_bn, accepted_bn, rate, ops, counterparties}`, from 2014), `fedops.ref_rate` (one per reference rate and day: `entity` `SOFR`, `TGCR`, `BGCR` or `EFFR`, `value_json` `{rate, p1, p99, volume_bn}` plus `target_low`/`target_high` for EFFR, from 2018-04-02), `fedops.buyback` (one per Treasury buyback operation: `observed_at` the operation date, `entity` `operation type|security type maturity bucket`, `value_json` `{operation_type, security_type, maturity_bucket, max_bn, offered_bn, accepted_bn, issues_accepted, issues_eligible, settlement_date}`; amounts are null until the results are out, then a second row carries them; from 2024), `fedops.auction` (one per held Treasury auction: `entity` the CUSIP, `observed_at` the auction date, `value_json` `{term, type, reopening, issue_date, size_bn, bid_to_cover, high_yield, high_rate, investment_rate, median_yield, low_yield, dealer_pct, direct_pct, indirect_pct}`, from 2021). For all four a revised value is a second row and the newest fetch wins (`core/fedops.py` `read()`). `refinery.event` (TCEQ filings, one per event id), `slv.ounces_in_trust`, `chaos.score` (the daily Chaos / Peace score since 1930, `dims.used` = components that day; a changed day is a second row), `chaos.equity_put_call` (CBOE equity put/call ratio, one per trading day) and `chaos.short_volume_spy` (FINRA SPY short volume / total volume, one per trading day; `observed_at` is the trading date; each run stores the last 5 trading days it lacks), `position.mark` (real mid-price of an open ticket contract, from the chains the run already downloaded), `edgar.form4` (one SEC Form 4 insider filing: `entity` is the accession number, `observed_at` the FILING date, dims `{"symbol"}`, `value_json` = `{issuer_cik, company_cik, owner, is_officer, is_director, officer_title, transactions[{date, code, acquired, shares, price}]}` from the non-derivative rows; written only by `scripts/backfill_form4.py`. A company's EDGAR file also lists Form 4s the company filed as the owner of another issuer's shares; they are stored, so they are not fetched again, and the Edge Lab ignores every filing whose `issuer_cik` is not the company's) |
| Imported history | `legacy.<table>.row` (a legacy ledger row, status `historical`) |

`v2_payloads.kind` values: `ohlcv`, `option_expirations`, `option_chain`, `fred_series`, `fred_release_dates`,
`calendar_xml`, `spot_quote`, `sge_benchmark`, `trades`, `listing`, `cot`, `etf_page`, `fomc_calendar`,
`fund_info`, `eia_weekly`, `refinery_capacity`, `tceq_rss`, `tceq_event`, `cboe_daily_stats`, `finra_short_volume`, `treasury_auctions`,
`treasury_buybacks`, `rss_xml` (one raw RSS or Atom feed), `fed_speeches` (the Fed's one speech list, reused for 7 days),
`sec_company_tickers` (reused for 30 days), `sec_submissions` and `sec_form4` (raw SEC XML); CME `volume_workbook`,
`inventory_workbook`, `*_workbook_invalid` and `*_rejected`; run output `daily_market_report` and `email_mime`;
analyst note (source `narrative`) `narrative_prompt`, `narrative_json`, `narrative_text` (an analyst note is a payload and a run artifact, never part of a snapshot);
imported files `ledger_csv`, the daily file name, `spy_wicks_1m`, `deployment_simulation`. The eBay OAuth token is
never stored (kind `auth`). The FINRA daily file is 535 KB, so its capture keeps only the header line and the requested symbol's line, with coverage `{"rows_in_file": n, "kept": [symbol]}`; every other capture is the whole response. The auction calendar of card 15 is the newest `treasury_upcoming` capture in `v2_payloads` (each run and each backfill fetches it). `scripts/backfill_fed_ops.py` loads the `fedops.*` history (one request per calendar year; a finished year an earlier backfill stored is skipped, while rows from the pipeline's top-up do not count). `scripts/backfill_chaos_history.py` loads the `chaos.equity_put_call` and `chaos.short_volume_spy` history (3 years) in one go, which completes those two Chaos / Peace components. Backfill runs are `v2_runs` rows with `mode='backfill'` and never carry a snapshot. The `ohlcv` capture with `period=max` for ^GSPC and ^VIX (Chaos / Peace event study) is reused for 30 days.

## Legacy ledgers

These tables predate v2 and keep their names and column layout. Live runs append to them from
`main_pipeline.export_ledgers()`, using the rows built by `render.ledger_rows()`. New columns are added to an
existing table with `ALTER TABLE ADD COLUMN`; if a table is missing it is created from the first row
(`lake.append_legacy_row()`).

| Ledger | Former CSV (retired 2026-11, see below) | Appended | Columns |
|---|---|---|---|
| `macro_master_ledger` | `macro_master_ledger.csv` | 1 row per live run | `Datetime`, `VMRI_Score`, `Threat_Tier`, `DXY`, `DXY_Change`, `10Y_Yield`, `ZN_Futures`, `High_Yield_OAS`, `VIX`, `VIX_Change`, `WTI_Crude`, `Brent_Crude`, `Gold_Price`, `Gold_Silver_Ratio`, `SHFE_Silver_USD`, `COMEX_Silver`, `SHFE_Premium`, `GEX`, `DIX`, `Reverse_Repo_BN`, `Fed_Balance_Sheet_BN`, `Retail_Silver_Cheapest`, `Retail_Silver_Avg`, `Silver_OI`, `Paper_Physical_Ratio` (25). `GEX` is SPY's net dealer gamma from the run's snapshot (`options.SPY.gex.net_gex`: gamma x open interest x 100 x spot, in USD of delta change per $1 move, dealer-long-calls convention; the same figure as `institutional_ledger.Net_Gamma`), empty when the run could not compute it. Rows before the fix hold no `GEX`. `DIX` is always empty: no data source supplies it. |
| `equities_darkpool_gex_ledger` | `equities_darkpool_gex_ledger.csv` | 2 rows per live run (SPY, SLV) | `Date`, `Ticker`, `Spot_Price`, `DP_Sentiment`, `DP_Total_Vol`, `DP_Notional_USD`, `DP_Largest_Block`, `DP_VWAP`, `DP_Bull_Vol`, `DP_Bear_Vol`, `GEX_Call_Wall`, `GEX_Put_Wall`, `GEX_Zero_Gamma` |
| `institutional_ledger` | `institutional_ledger.csv` | 1 row (SPY) per live run | `Date`, `Ticker`, `Spot_Price`, `Net_Gamma`, `Max_Pain`, `Call_Wall`, `Put_Wall`, `DP_*` fields, `Tech_*` fields, `VIX_Spot`, `VIX_3M`, `VIX_Term_Struct`, `Breadth_Condition`, daily percent moves for SPY, RSP, NVDA, AAPL, MSFT |
| `physical_arbitrage_ledger` | `physical_arbitrage_ledger.csv` | 1 row per live run, only when eBay returned prices and a benchmark exists; also by `ebay.py` (below). The terminal does not read it; its benchmark is unreliable before 2026-09-29 (see [Known issues](known-issues.md)) | `Datetime`, `COMEX_Spot`, `Cheapest_Eagle`, `Average_Eagle`, `Cheapest_Premium_Dollars`, `Cheapest_Premium_Percent`, `Average_Premium_Dollars`, `Average_Premium_Percent`, `Dealers_Scanned` |
| `comex_inventory_history` | `comex_inventory_history.csv` | Only when a new silver workbook was downloaded and its (Registered, Eligible) pair is not already stored. `Date` is the report date. Troy ounces. | `Date`, `Registered`, `Eligible`, `Total`, `Reg_Change`, `Elig_Change`, `Total_Change` |
| `crypto_metrics_history` | **none** (SQLite only) | 1 row per live run if the date is not already present; `scripts/backfill_crypto_metals.py` adds a year of history | `Date`, `BTC_Price`, `Silver_Price`, `Gold_Price`, `Silver_BTC_Ratio`, `Gold_BTC_Ratio` |

| `daily_volume`, `silver_stocks` | none | never; read-only legacy tables | no current code creates or writes them |

The ledgers live only in these `portfolio.db` tables. Until 2026-11 every row was also appended to a CSV of the same
name in the data folder, and some terminal routes read those files. Now the pipeline (`export_ledgers()`) and `ebay.py`
write only the tables, and the terminal reads them through `history.ledger_frame()` (rows in insertion order, values
sorted by time, values parsed as `pd.read_csv` parsed the files, so the routes answer as before). `scripts/retire_ledger_csvs.py` moved the
last CSV-only rows into the tables and zipped the files into `archive/`. `import-history` still imports a ledger CSV
it finds in the data folder.

Rules that hold for all of them:

- Only **live** runs append. `--offline` runs and `replay` never do. A live run with `--no-deliver` still appends.
- Timestamps in `Datetime` and `Date` are naive America/Chicago local time (`YYYY-MM-DD HH:MM`; the institutional
  ledger adds seconds; the crypto ledger is date-only).
- There is no de-duplication across runs except for the crypto ledger (by date) and the COMEX ledger (by value
  pair). Two live runs a day add two rows to the others.
- CSV and SQLite are separate copies. The CSV append keeps the header already in the file: a column it does not
  know is dropped from the CSV (the SQLite table keeps it), and a missing value is written `NaN` in the macro CSV
  and `N/A` in the others. SQLite stores missing values as `NULL`. The pipeline's own history (charts, Forecast
  Lab) reads the SQLite tables through `core/history.py`; the terminal's ledger routes and `deployment_engine.py`
  read the CSVs.
- `lake.PROTECTED_TABLES` lists the eight legacy tables. `sqlite_layer.replace_df()` refuses to replace any
  existing table.
- `import-history` copies every row of every existing legacy table into `v2_observations` as
  `legacy.<table>.row`, and imports the ledger CSVs as payloads. It leaves the tables unchanged.

The terminal's `POST /api/silver_eagle_prices` route (POST only, because it writes) runs `ebay.py` as a subprocess,
and `ebay.py` appends a row to `physical_arbitrage_ledger` (CSV and SQLite) on every scan. This happens outside the
pipeline, so a scan adds a row even when no run did.

## Data folder layout

```
CME_Data/
├── portfolio.db                      SQLite: legacy ledgers + v2 lake
├── .v2_run.lock                      lock file; locked while a run is active
├── .v2_run_status.json               current stage of the running or last run
├── state.json                        CME session cookies (portable backup)
├── .cme_browser_profile/             persistent Chromium profile for CME logins
├── daily_volume_YYYYMMDD.xlsx        archived CME volume workbooks
├── silver_stocks_YYYY-MM-DD.xls      archived COMEX inventory workbooks
├── _rejected_downloads/              downloads that failed validation
├── analyst_notes/                    <date>_<HHMM>_<engine>_<run id>.md: the Briefing of each run, one file per note (never in git)
├── analyst_sandbox/                  empty working folder of the Claude Code analyst (`narrative --engine claude`)
├── backups/                          portfolio-<UTC time>.db copies made before import-history
├── backup_lake.log                   output of the Hugging Face lake backup after each live run
├── trackers.json                     T · Trackers (+ trackers_state.json, trackers_fires.jsonl); here unless TRACKERS_FILE points elsewhere
├── people_portfolios.json            INPUT for the PEOPLE tab, written by an external job (see below); the terminal only reads it
├── .lake_backup.lock                 lock file: one lake backup at a time
├── archive/ledger_csvs_<date>.zip    the retired ledger CSVs (the tables in portfolio.db hold the rows)
└── Sep-29-26/                        one folder per Chicago day (see Daily folder)
```

| Item | What it is | Written by |
|---|---|---|
| `.v2_run.lock` | `fcntl` lock file. The file stays on disk and keeps the last process id; what matters is whether the lock is held. A second run finds it held and exits with code 75. | `RunLock` in `core/runlock.py` |
| `.v2_run_status.json` | Run id, stage, state, start and finish time; read by `main_pipeline.py status` and by a second run that finds the lock busy. Written atomically (temp file `..v2_run_status.json.tmp`). | `set_status()` |
| `state.json` | Cookies from the CME session. **Sensitive.** Refreshed at the end of every CME listing fetch and after a login. Never imported into the database and never uploaded. | `cme.save_session()` |
| `.cme_browser_profile/` | Chromium profile (cookies, local storage, the Duo "remember me" data). **Sensitive.** Ignored by the importer because the name starts with a dot. | `cme.open_persistent_context()` |
| `daily_volume_YYYYMMDD.xlsx` | CME volume workbook, named by the **trade date inside the file** (CME's own file name uses the next business day). If an older file already has that name with different content, the new one is saved as `daily_volume_YYYYMMDD_r<8 hex>.xlsx`. Never overwritten. | `acquire_cme()` in `core/collect.py` |
| `silver_stocks_YYYY-MM-DD.xls` (or `.xlsx`) | COMEX silver inventory workbook, named by its report date | `acquire_cme()` |
| `.v2_manual_run.log` | stdout and stderr of runs started by the terminal's Run button, appended | `POST /run` in `options_whale/api_router.py` |
| `backups/portfolio-<UTC time>.db` | Consistent copy of `portfolio.db` (SQLite backup API plus an integrity check) taken before `import-history`, unless `--no-backup` | `main_pipeline.backup_database_file()` |
| `_rejected_downloads/<kind>_<UTC time>.bin` | A download that was not a valid workbook (for example a login page), kept as evidence | `acquire_cme()` |
| `archive/ledger_csvs_<date>.zip` | The retired ledger CSVs (the five above and the manual copy), zipped by `scripts/retire_ledger_csvs.py` after their rows were checked into the tables. Kept, never read. | `scripts/retire_ledger_csvs.py` |
| `<Mon-DD-YY>/` | Output of the runs of one day | `main_pipeline.render_outputs()` |

Daily-folder files, the status file and archived workbooks are written to a temp file and moved into place with
`os.replace`, so a reader never sees a half-written file. Temp names begin with `.` or end in `.tmp`. The ledger
CSVs and `portfolio.db` are appended in place.

`import-history` (`core/importer.py`) reads the root workbooks, the ledger CSVs, the legacy tables and each daily
folder's `.txt` and `.xml` files and `master_market_data.csv`. It skips `state.json`, `.env`, hidden items,
`*.db`, PNGs, the rendered HTML, JSON and `email.eml` files, the rendered `daily_market_report.txt` (checked
before the generic `.txt` rule) and the `offline_<run_id>/` and `replay_<run_id>/` folders inside a daily folder.
It also reads `spy_wicks_1m.json`, `deployment_payload.json` and `deployment_state.json` from the repository root.

The terminal's `/api/dump` route (`dump_data()` in `options_whale/api_router.py`) picks the newest daily folder by
the date in its name; only folders named like `Sep-29-26` count, so `.cme_browser_profile`, `_rejected_downloads`
and `backups` are never chosen.

## Daily folder

`CME_Data/<Mon-DD-YY>/` is named for the America/Chicago date of the run (`config.run_folder_name()`), for example
`Sep-29-26`. The morning and afternoon runs of one day **share one folder**. Each file is replaced when a later run
writes it, so after the second run the folder holds that run's files only. Older versions of a report are not lost:
the report text, `email.eml` and the whole snapshot of every run are stored in the database
(`v2_payloads`, `v2_snapshots`).

`main_pipeline.render_outputs()` writes the folder. It is the same function for runs and replays.

| File | What it is | Written by |
|---|---|---|
| `tactical_ruling.txt` | Tactical ruling XML (legacy nodes plus an appended `<model_features>` block) | `render.tactical_xml()` |
| `volume_dashboard.txt` | Dashboard XML wrapping the tactical ruling. The upload sends it as `volume_dashboard.xml`. | `render.dashboard_xml()` |
| `volume_dashboard.html` | The HTML dashboard, filled from the `volume_dashboard.html` template in the repository; contains the copyable report box | `render.dashboard_html()` |
| `master_market_data.csv` | CME volume and open interest per product and date: `Product`, `Type`, `Volume`, `Open_Interest`, `Date`, `OI_Change` | `render.master_market_csv()` |
| `daily_market_report.txt` | The exact email body | `render.full_report()` |
| `email.eml` | The complete MIME message, saved before any SMTP attempt | `send_email.save_eml()` |
| `report_snapshot.json` | The run's snapshot, indented | `lake.dumps()` |
| `run_manifest.json` | Run id, output folder, SHA-256 of each file, outcome of each chart | `render_outputs()` |
| `chart*.png` (up to 18) | `chart1_es_conviction_{7d,30d}`, `chart2_si_conviction_{7d,30d}`, `chart3_silver_divergence_{7d,30d}`, `chart4_spy_options_flow_{7d,30d}`, `chart5_macro_10y_yields_{7d,30d}`, `chart6_comex_inventory_30d`, `chart7_crypto_ratios_{30d,1y}`, `chart8_metals_price_{30d,1y}`, `chart9_es_divergence_30d`, `chart10_yield_contagion_30d`, `chart11_physical_squeeze_30d` | `visualize_volume.render_charts()` |
| `replay_<run_id>/` | A full set of the files above from `main_pipeline.py replay` (no `--out`). It keeps replays out of the shared day files. | `replay()` |
| `offline_<run_id>/` | The full set of files from an `--offline` run. An offline run never writes the shared day files. | `run()` |

- A chart is written only when its inputs exist. Charts are never deleted: if a chart fails in a later run, the PNG
  from the earlier run stays in the folder. `run_manifest.json` records what the latest run produced, and the
  email and dashboard use only charts the manifest marks `generated` or `stale_input`.
- Offline runs (`--offline`) write to `offline_<run_id>/` inside the day folder, so they never replace the day's
  files. Their snapshot is committed like any other, but `v2_latest_snapshot` prefers the newest live run, so the
  terminal keeps showing the last live run and an offline run is shown only while no live snapshot exists.
- `dump_data.py` (a legacy wrapper) rewrites only `volume_dashboard.txt`, in the folder named by the latest
  snapshot.
- During a write you may see `.<name>.tmp`, `email.eml.tmp` or `<chart>.png.tmp.png`.

## people_portfolios.json (input, not written by the terminal)

The PEOPLE tab's data. **It is written once a day, atomically, by `people_track.py` in the operator's separate `~/dev/library` project** (not by the pipeline or the terminal) and synced to the web server with the rest of the data folder. The terminal only reads it (`GET /api/people`); a missing file is `{"status": "missing", "reason": ...}` with HTTP 404 and the tab shows the reason. Nothing here is computed or estimated by this repository.

Shape (`version` 1): `as_of` (ISO time), optional `congress_summary` (`members_trading_30d`, `most_bought_30d` and `most_sold_30d`, each a list of `{ticker, n_members, n_buys}`; the strip is hidden when absent) and `people`, one entry per tracked person: `slug`, `name`, `role`, `kind` (`sec` for exact shares from 13F / Form 4, `congress` for disclosure ranges), `completeness` (what the data does not cover), `totals` (`value_est`, `value_low`, `value_high`, `n_positions`, `change_1d_pct`, `change_1m_pct`, `change_ytd_pct`, `vs_spy_since_start_pct`; any may be null), `value_history` (`[["YYYY-MM-DD", value], ...]`), `holdings` (ticker, name, shares or null, value estimate and range, `weight_pct`, price and its date, `change_1d_pct`, `owner`, `first_seen`, `last_tx_date`), `transactions` (date, filed date, ticker, name, `type` buy or sell, shares or null, `amount_low` / `amount_high`, owner, `form`, `source_url`) and `sources` (`label`, `url`). A null is shown as a dash with a tooltip, never as 0. A test fixture with fixed dates is `tests/fixtures/people/people_portfolios.json`.

## trackers.json, trackers_state.json, trackers_fires.jsonl (T · Trackers)

The operator's alert conditions. `trackers.json` is `{"version": 1, "trackers": [...]}` (a tracker: `id`, `name`, `conditions` (each `expr`, `op`, `value`), `priority`, `cooldown_min`, `hours`, `note`, `enabled`); it is written only by the
terminal's TRACKERS card (`POST /api/trackers`). Until the first save the seven seed trackers are shown from code. `trackers_state.json` (per tracker: last values, armed or not, `last`, `last_fired`, `checked`, `error`) is written only
by `main_pipeline.py tracker-alerts`, so an edit in the terminal cannot overwrite it; `trackers_fires.jsonl` gets one line per fire or test (`t`, `id`, `name`, `priority`, `text`, `test`). All three sit in
the folder of `TRACKERS_FILE` (default: this data folder; on the Mac `/Volumes/1tb SSD/market-terminal/`, falling back to the data folder with a logged warning if the disk is not mounted). Not part of any snapshot or upload.

## What gets uploaded

Uploads run only for delivered runs (not `--no-deliver`, `--no-upload` or `--offline`), through `upload_data.py`,
to the receiver described in [server/README.md](../server/README.md). Three things can be sent:

| Item | Sent as | When |
|---|---|---|
| A **slim copy** of `portfolio.db` | form field `portfolio`, file name `portfolio.db` | every upload |
| `volume_dashboard.txt` | form field `dashboard`, file name `volume_dashboard.xml` (the file is the XML; the name is what the receiver accepts) | every upload, if the file exists |
| The daily report text | form field `report`, file name `market-report-YYYY-MM-DD-HHMMZ.txt` | only with `REPORT_UPLOAD=1`; the returned permanent link goes into the phone push |

`slim_db_copy()` makes the copy with SQLite's online `backup()` API into a temp file, then drops every `v2_*`
view, trigger and table (their indexes go with the tables) and runs `VACUUM`. The result holds the legacy tables
only, so the server never receives the raw-payload archive, the snapshots or the engine tickets. The running
database is opened read-only and is not changed. Because `backup()` produces a consistent copy, the file is
complete whatever the journal mode is. The temp file is deleted afterwards.

`upload_files()` checks the URL and token first and builds no copy when they are missing: neither set reports
`skipped`, only one set reports `failed`. It reports `uploaded` only when the receiver's JSON reply says `ok` for
every file sent (`check_reply()`); an HTTP 200 alone is not enough.

## Chart store

The CHART tab keeps its prices apart from `portfolio.db`, in `CHART_STORE` (default `<data folder>/chart`; see [configuration](configuration.md)), written by `main_pipeline.py bars` ([operations](operations.md#chart-bars)).

| Path | What |
|---|---|
| `chart.db` | Its own lake (`lake.migrate()`: `v2_payloads`, `v2_fetch_log`, ... for every chart fetch) plus `v2_bars`, `v2_chart_symbols`, `v2_chart_fans`, `v2_chart_shares`, `v2_chart_splits`, `v2_chart_formulas` and `v2_news_items` (the lake's table, here holding day-view headlines). Additive only: `CREATE ... IF NOT EXISTS` and `INSERT OR IGNORE`, never an update or a delete. |
| `v2_bars` | Daily and weekly bars: `symbol, tf` (`1d` or `1wk`), `ts` (the exchange-local date, `YYYY-MM-DD`), `open, high, low, close, volume` (`NULL` when the source had none), `source` (`yahoo`, `alpaca`, `lake`), `payload_id` (in `chart.db`; for `lake` rows the id in `portfolio.db`), `fetched_at`. Primary key `(symbol, tf, ts)`: the first copy of a bar stays. An unfinished day or week is never stored. A symbol with rows here is **tracked**. |
| `v2_chart_symbols` | One row per symbol, written when it is first added: `symbol, name, kind, exchange, description, source, added_at`. The description is the first sentences of Yahoo's business summary, else a built-in line, else `<name> · <kind>`. |
| `v2_chart_shares` | Shares outstanding of stocks (`v2_chart_symbols.kind` EQUITY only), for the CHART tab's market cap: `symbol, d (date), shares, source, payload_id`, one row per date (the last value of that date in Yahoo's `get_shares_full`), primary key `(symbol, d)`, `INSERT OR IGNORE`. Fetched by `bars` when a symbol is backfilled or added and refreshed in the top-up at most once a week per symbol; the capture is in `v2_payloads` kind `shares`. Stored as reported; reads put them on today's split basis (see `v2_chart_splits`). |
| `v2_chart_splits` | Stock splits of those stocks: `symbol, d (date), ratio, source`, primary key `(symbol, d)`, `INSERT OR IGNORE`, fetched with the shares (capture kind `splits`). Prices are split-adjusted and reported share counts are not, so a share count dated before a split is multiplied by that split's ratio when market cap is computed. |
| `v2_chart_formulas` | Saved CHART formulas: `id` (`f.` plus 8 hex digits of the normalised expression), `name`, `expr`, `added_at`. `INSERT OR IGNORE`; there is no update or delete, so the first name stays. The values are computed on read; only their fans are stored (`v2_chart_fans`, item = the id). |
| `v2_chart_fans` | Fans built by `bars --fans`: `item` (symbol or series id), `tf` (`1d`, `1h`, `5m`), `asof` (the last bar: a date, or a UTC timestamp for intraday), `model` (`kronos` or `baseline`), `version` (`kronos_fan_v2`, `baseline_fan_v1`, `kronos_fan_intraday_v1`, `baseline_fan_intraday_v1`), `built_at`, `json` (`{last, dates, model: {status, reason, paths, q}}`; a missing model has no paths). Primary key `(item, tf, asof, model)`, `INSERT OR IGNORE`. Symbols and series the latest snapshot forecasts are not stored here. |
| `v2_news_items` | Day-view headlines, same columns as in `portfolio.db`: `url_hash` (sha256 of the url), `title`, `url`, `source` (`wikipedia`, `gdelt`), `category` (Wikipedia heading or GDELT domain), `published_at` (the date it is about), `first_seen_run` (`chart:<date>`). At most 25 per source per day. A date is done when both providers have an `ok` row in `v2_fetch_log` for it, empty answers included. |
| `bars/<SYMBOL>/<tf>/<YYYY-MM-DD>.parquet` | Intraday bars (`tf` = `1m`, `5m`, `1h`), one file per finished New York session, extended hours included, columns `ts` (bar open, UTC), `open, high, low, close` (float32), `volume` (int64); zstd. Written once, never rewritten. `^` in a symbol becomes `_` in the folder name. |

15m, 30m, 4h and 1mo are not stored: the routes resample them on read from the finest stored timeframe, per New York session. The `/api/chart/series` lines are read from `portfolio.db` (EIA payloads, `chaos.score`, `fedops.*`, `macro.vmri.score`) and stored nowhere else.

## Outside CME_Data

| Path | What | Notes |
|---|---|---|
| `alphaflow/alphaflow.db` | Table `swing_plays` for AlphaFlow | Gitignored. `alphaflow/engine.py` creates the table only if it is missing (`CREATE TABLE IF NOT EXISTS`), so importing it keeps earlier results; a scan replaces the rows only after its query succeeds. `send_email.alphaflow_appendix()` reads it read-only for the email appendix. |
| `deployment_state.json`, `deployment_payload.json`, `deployment_payload.js` | Input and output of `deployment_engine.py` | Repository root, gitignored. A value the script cannot read or compute is `null` in the payload, with the reason under a `missing` object; there are no placeholder numbers. |
| `spy_wicks_1m.json` | Five days of SPY one-minute candles written by `scripts/dump_spy_wicks.py` into the project root | Gitignored. `import-history` captures it if it is in the repository root. |
| `.env`, `.venv/`, `index.keys.js` | Settings, virtual environment, browser keys | Gitignored. |
| `~/Library/Logs/optionswhale.log`, `~/Library/Logs/marketdashboard.log` | Terminal and schedule logs | See [Operations](operations.md). |
| `portfolio_upload_*.db` in the system temp folder | The slim upload copy while an upload runs | Removed afterwards. |

## Backups

The pipeline makes **no scheduled local backup**. `main_pipeline.py import-history` copies `portfolio.db` to
`backups/portfolio-<UTC time>.db` first (`lake.backup_database()`: a consistent copy with an integrity check)
unless you pass `--no-backup`; if that copy fails, the import does not start. Nothing else calls it. The receiver on your web host keeps timestamped copies of each uploaded
`portfolio.db` (legacy tables only), which cannot restore the `v2_*` tables; see [server/README.md](../server/README.md).

Before an import, a risky change or a move to another Mac, copy the whole `CME_Data` folder by hand while no run is
active (`python main_pipeline.py status` shows the current run). For a
consistent copy of the database alone, use SQLite's own tool:

```bash
sqlite3 CME_Data/portfolio.db ".backup 'portfolio-copy.db'"
```

`state.json` and `.cme_browser_profile/` hold a live CME login. Copy them only to machines you trust.

## News

- Snapshot key **`news`**: `{status, reason, as_of, window, feeds, coverage, items, clusters}`. `feeds` maps each enabled feed to
  `{status, count, payload_id, reason, category}`; `coverage` is `{enabled, answered, priority_answered}`. `status` is `fresh` when
  an official feed answered and at least half of the enabled feeds did, `partial` when any feed answered, else `missing` (an offline
  run is `missing` with the offline reason). `clusters` are near-identical headlines merged (newest first, ids `S1`...): `title`,
  `published_at`, `category`, `official`, `sentiment` (VADER), `new` (first seen in this run), `sources` (`name`, `url` of every
  copy) and `cluster_key`. `items` counts fetched, in-window (36 hours; 7 days for the official category), undated (excluded,
  never treated as fresh), new this run, clusters formed, and clusters dropped by the caps (60 keyword-relevant and 20 other
  non-official clusters, then 120 in total; official clusters are never dropped). Only titles, links, source names and
  timestamps are stored, never article text. The feed list is `core/news_feeds.json` (or `NEWS_FEEDS_FILE`).
- **`v2_news_items`** (lake table, additive): one row per distinct URL ever fetched: `url_hash` (SHA-256 of the URL, primary key),
  `title`, `url`, `source`, `category`, `published_at` (NULL when the feed gave no date), `first_seen_run`, `first_seen_at`,
  `cluster_key`, `sentiment`. `INSERT OR IGNORE`, so a rerun adds nothing. RSS has no archive: **history starts the day this
  shipped** and cannot be back-filled.
- `calendar.upcoming_releases` and `calendar.releases`: release dates after the Forex Factory coverage and within 45 days
  (FRED release calendars for CPI, payrolls, PPI, GDP, PCE and retail sales, `source: "fred"`; FOMC minutes as decision + 21 days,
  `source: "fed_rule"`, a rule and not a confirmed date). Dates only. `releases` says how many of the 7 parts answered. The
  existing `calendar.upcoming` (7 days, Forex Factory) is unchanged.

## Rule cards: tables and files

- **`v2_watch_positions`** (lake table, additive): one row per paper position the dip rule opened: `opened_on`,
  `opened_at`, `rule`, `underlying`, `underlying_price`, `expiration`, `long_strike`, `short_strike`, the two
  contract symbols, `entry_debit`, `exit_due`, and `closed_at` / `exit_value` / `exit_underlying` once the sell alert
  has gone out. Unique per rule per day.
- **`cache/bars_<TICKER>_<date>.csv`** (data folder): the day's download of a ticker's daily bars for the rule cards;
  replaced each session day, safe to delete.
- **Files in the data folder** (not in the lake): `scanner_watchlist.json` (Day Scanner tickers added from the
  card), `edges_tracked.json` (Edge Lab tracked tickers), `signal_alert_state.json` (what `signal-alerts` last saw,
  so a row alerts once), `mcp_calls.jsonl` (one line per MCP server request; see [Operations](operations.md#mcp-server-claude-chat-chatgpt-gemini-cli)).
