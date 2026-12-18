# Known issues

Bugs and gaps confirmed against the code, with where they live, plus the behaviours that look like bugs but are
deliberate. When you fix an issue, delete its entry in the same change. When you find one, add it here. The other
pages describe what the code does today; this page collects the exceptions in one place.

Last checked against the code: October 2026.

## Open issues

| Issue | Where | Effect |
|---|---|---|
| Phones held sideways get the desktop layout | `options_whale/static/app.js` (`MOBILE_QUERY`), `options_whale/static/styles.css` | The phone layout (docked console bar, bottom Panels/Console bar) applies below 768 px wide. A phone in landscape is usually wider, so it shows the desktop layout, where the panels get about 200 px of height above the console. Use the phone upright, or press the console's [Minimize] (more room for panels) or [Maximize] (console only). |
| Old macro ledger rows hold 0 where silver open interest and the paper:physical ratio were not recorded | `macro_master_ledger` (`Silver_OI`, `Paper_Physical_Ratio`), served by `/api/macro_ledger_full` | Rows written before the pipeline recorded a missing value as empty carry `0` in these two columns. The rows are history and are not rewritten. Panel 4 treats a ratio or an open interest that is not above 0 as not recorded; any other reader of these columns must do the same. |
| Old `physical_arbitrage_ledger` rows carry an unreliable benchmark | `physical_arbitrage_ledger` (`COMEX_Spot` and the four premium columns) | Before the v2 pipeline (rows up to 2026-09-24) the benchmark was a fixed $67.80 in 69 of 325 rows and a price from an earlier moment in many others, so the stored premiums run from -2.1% to +39.0% where the real range was 8.2% to 20.7%. The rows are history and are not rewritten. The terminal no longer reads this file: `/api/arbitrage_history` pairs the retail prices with the silver price of the same run from the macro ledger. Any other reader of the CSV must not trust its premium columns before 2026-09-29. |
| Snapshots from 2026-11-16 to 2026-12-17 hold a month-old Bitcoin price | `bitcoin.price` in those snapshots (`core/bitcoin.py`, fixed in `bitcoin_v2`) | The Mac's chart store stopped on 2026-11-16 when the CHART tab moved to Oracle (`CHART_REMOTE`), and the block kept reading its 2026-11-15 close ($65,305) as fresh: price, drawdown, 200-week MA comparison, Mayer multiple, 30-day return and checklist row b1 come from it. Snapshots are not rewritten; read `bitcoin.price.as_of` before using one. |
| A Silver Eagle scan started by hand can use an old benchmark | `ebay.py` `get_live_spot_price()` | The scan takes the silver price from the latest committed snapshot whatever its age, so a scan hours after the last run divides a fresh retail price by an old futures price and appends that row to `physical_arbitrage_ledger`. The console XML of the scan shows the same premium. The terminal's premium history ignores these rows. |
| The Shanghai premium in the report and the macro ledger compares different days | `core/collect.py` `collect_shanghai()` (`premium_tax_adj`, `raw_spread`; ledger columns `SHFE_Silver_USD`, `SHFE_Premium`) | The source returns a newest fix that is 2 to 8 days old (longer over Chinese holidays), and it is set against the COMEX quote of the run. The report text, the email and the macro ledger still carry that number. Terminal panel 14 uses the date-paired model `shanghai.dated` instead. The column names say SHFE but the source is the SGE benchmark. |
| The Shanghai spread assumes 13% VAT in the benchmark | `core/metrics.py` `shanghai_dated_spread()`, `core/collect.py` `collect_shanghai()` | The VAT-adjusted spread divides the Shanghai price by 1.13. The raw spread averaged +0.7% in 2021-2022 and +12% in 2026, so the sign of the adjusted figure depends on the assumption. Both are shown on the card; the z-score and rank are the same for either. The Shanghai fix and the COMEX close of a date are also set hours apart, so the one-day change of the spread is noisy on days when silver moves fast. |
| The block-flow feed has no trade side | `core/metrics.py` `block_flow()` (SIP trades from Alpaca, `block_flow_v3`) | The consolidated tape does not say which side was the aggressor, so every block print has side `N`, buy and sell aggressor volume are 0 and the bias always comes from the price-against-VWAP heuristic (with Databento this was already so for SLV from 2026-09-29). The ledger stores the zeros (they are true: no volume with a known side). Panel 9 marks the heuristic split as a guess. |
| Texas refinery outages (TCEQ) are missing | `core/sources.py` (`www2.tceq.texas.gov/oce/eer/`), the refining card | From 2026-12-02 `www2.tceq.texas.gov` refuses every TLS handshake (alert 40 to Python, curl and OpenSSL alike, TLS 1.2 and 1.3), while `www.tceq.texas.gov` answers. The fault is on their side; the outage list reports `missing` until the host answers again. |
| The cheapest Silver Eagle price can come from an incomplete scan | `core/collect.py` `collect_ebay()`, read by `/api/arbitrage_history` | When some of the tracked listings do not answer, the run still records the cheapest of those that did, and the macro ledger row does not say the scan was incomplete. If the usual cheapest dealer is among the missing ones the premium jumps for that reading and stays in the 90-day statistics. The dealer book turns its title amber when the newest run has fewer listings than the run before. |
| Two card tracks repeat the model's thresholds | `/vmri_chart` (`TIERS` in the page), `options_whale/templates/terminal.html` (panel 4 zone widths and tick labels) | The zone bounds are copies of the cut-offs in `metrics.vmri()` (150 / 250 / 350) and `metrics.paper_physical()` (15 / 30 / 40). If a model's cut-offs change, the marker would sit in a zone whose colour contradicts the tier label until the copies are changed too. |
| Treasury auction tails are not shown | `core/fedops.py` (`TAIL_REASON`), card 15 | A tail is the high yield minus the when-issued yield at the bid deadline. TreasuryDirect, Fiscal Data and the NY Fed do not publish the when-issued yield, so `auctions.tail` is always `missing` with that reason. Bid-to-cover and the dealer share are shown instead. |
| The console's check for invented numbers is coarse | `options_whale/assistant.py` `unsourced_numbers()` | A number counts as sourced when the same digits appear anywhere in what the model was shown, so a wrong figure that happens to match another number passes (the VMRI "12" of 2026-10-26 matched "2 of 12 fired"). Since then the brief carries the VMRI line, and an answer with no lookup that names a source other than the brief is sent back; a figure that only collides with another number can still pass. |
| AlphaFlow stores fixed placeholder columns | `alphaflow/engine.py` `run_historical_scan()` | Every sweep row gets `term` "Mid Term", `entry` "NEXT OPEN", `max_risk` 500 and an `expiration` of scan date + 44 days. They are not computed from the trade. The AlphaFlow docs page says so; the email appendix prints them. |
| Dealer gamma uses the 3 nearest expirations only | `core/metrics.py` `GEX_PARAMS["expirations"]`, `gex_profile()` | For SPY these are 0 to 2 DTE daily expiries, so the walls, the zero-gamma level, the engine's gamma vote and the Signal Watch gamma row ignore monthly open interest, where much dealer gamma sits. A DTE-window selection would change `gex_v2` and needs a version bump. |
| The engine reads price below the put wall as bullish | `core/metrics.py` `execution_engine()` ("Bounce Zone/MM Buying") | Under the module's own sign convention (dealers short puts), dealers below the put wall are short gamma and sell into declines. The vote contradicts the dealer-gamma row. |
| The engine weighs an inferred flow side like a reported one | `core/metrics.py` `execution_engine()` | A VWAP-heuristic block imbalance gets the full flow weight (2 in high volatility). On 2026-10-30 it was one of the two positive votes behind BULLISH +3. Max pain uses a fixed ±$2 band for every ticker. |
| Card 5's backtest is in-sample | `core/forecast.py` `silver_fair_value()` | The hit rate tests residuals of one OLS fit on the full 156-week window, which mean-revert by construction. The fair-value Signal Watch row is graded on that hit rate through `_edge()` (no t-test, no halves test). |
| Signal Watch has a second, weaker gate | `core/forecast.py` `_edge()` | The fair-value, momentum and positioning rows are `tested` with a 5-point win-rate gap and 30 cases, with no t-test and no halves test. They can say "Buy". |
| `regime_changed` compares with a recomputed yesterday | `core/chaos.py` `build()` (`prev`) | Yesterday's score is recomputed in today's run (FINRA and CBOE files arrive overnight), so a change can repeat, or be hidden, against what yesterday's run showed. |
| The Chaos long history mixes index eras | `core/collect.py` `_chaos_long_inputs()` | The 1992–2026 study is mostly a 5- to 9-component index (HY, put/call and short volume join in 2026), with a different score dispersion per era, against one fixed 30 line. |
| Fixed model rates | `core/forecast.py` `R = 0.05`, `core/metrics.py` `GEX_PARAMS["risk_free_rate"]` | Breeden-Litzenberger and GEX use a fixed 5% rate and no dividend yield, while the same run stores SOFR and EFFR. The SPY forward, and so `p_up` at long horizons, is biased up. |
| SKEW's sign is assumed | `core/chaos.py` `SPECS` | SKEW counts as higher = more stress. CBOE SKEW is often weakly negatively related to VIX, so the orientation is untested. |

## Deliberate design decisions

These are known and accepted. Change them only on purpose, and update this page and the page that owns the topic.

| Decision | Where | Why, and what it means |
|---|---|---|
| The terminal has no login | `options_whale/api_router.py` | It listens on `127.0.0.1` (`OPTIONS_WHALE_HOST`; it was `0.0.0.0`, every interface, until 2026-10-28) and the operator reaches it through Caddy. Anyone who can reach the proxy can read the data, including `/api/brokerage`, and start a pipeline run (POST/DELETE refuse only cross-site browser requests). On the operator's Mac, Caddy listens on every interface but answers the terminal's sites only for loopback and tailnet addresses (a `remote_ip` allowlist since 2026-10-28; others get 404). That config lives outside this repository. |
| The cross-site write guard stops browsers, not network clients | `api_router.py` `reject_cross_site_writes()` | Every route that writes or starts a process is POST or DELETE, and a browser on another site gets 403. A request with no `Origin` or `Referer` (curl, scripts) is accepted, there is no `Host` allowlist (DNS rebinding), and GET routes can still spend provider requests (Yahoo, Databento, eBay). Without a login this is the intended limit. |
| Some terminal routes compute at request time from live data | `/api/gex`, `/api/darkpool`, `/api/time_arbitrage`, `/api/option_chain`, `/api/option_calc`, the scans, the positions' live prices and the scorecard grading | The Time Arbitrage tab, the Option Explorer and the scanners are intraday tools, so they cannot wait for the next pipeline run. They follow the other rules (no invented numbers, `null` with a reason). New routes should still read stored data ([Architecture: design rules](architecture.md#design-rules)). |
| `comex_spot` holds the COMEX silver futures price (`SI=F`) | `ebay.py` (XML attribute and the `COMEX_Spot` ledger column) | The name is kept so old ledger rows and readers keep working. The XML also carries `benchmark_symbol="SI=F"`. |
| Time Arbitrage has a stored zero-gamma level only for SPY and SLV | `api_router.py` `get_time_arbitrage()` | The pipeline records zero gamma for those two tickers only, so for any other ticker `gamma_state` is `null` with a reason instead of a guess. |
| AlphaFlow has no protection of its own | `alphaflow/server.py` | It is a standalone tool started by hand on port 5001, with no login and no cross-site guard. Run it only on a private network and stop it when done. |
| Two daily runs share one day folder | `main_pipeline.render_outputs()` | The 15:45 run replaces the 09:31 run's files in `CME_Data/<Mon-DD-YY>/`; every run's report, email and snapshot stay in the database. Offline runs and replays write to their own subfolders. |

## Rule cards compute live

`/api/scanner` and `/api/edges` (cards 12 and 13) and the `signal-alerts` command fetch Yahoo price history, quotes,
earnings dates and option chains at request time through `yfinance`, not through `SourceSession.fetch()`, and their
results are not in the snapshot. That is by design for an intraday scan, but it breaks the "models run in the
pipeline" and "pipeline network calls go through `SourceSession.fetch()`" rules: the calls are not captured,
deduplicated or switched off offline. Their unit tests are offline (synthetic series, patched fetchers).

### Scenario fans (fans_v1): weekly seasonal baselines for SPR and refinery utilization

Found 2026-10-31 on real data. The seasonal baseline resamples week-over-week changes from the same calendar weeks of
the past 10 years. For SPR stocks (`eia.WCSSTUS1`) those weeks include the 2022 emergency releases, which are policy
moves, not seasonality, so the 8-week band sat entirely below the latest level. For refinery utilization
(`eia.WPULEUS3`) independent weekly changes ignore mean reversion and the 90th percentile passed 100%. Both fans are
shown with their scores and should be read with this in mind until the baseline is fixed.

### Scenario fans: Kronos loses to the baseline (drift fixed in fans_v2)

Found 2026-10-31: fans_v1 fed Kronos raw prices, which it z-scores over a 400-bar window, so on trending series the
fans drifted hard (on the Oct 30 inputs the HO=F 20-day 80% band was 2.63–3.77 against a last price of 4.67). Fixed
2026-11-03 in `fans_v2`: Kronos is fed returns, at T 1.3, with a spread widening fitted on 2015–19. Out of sample
(2020–26, 12 daily series, 516 origins) the drift is gone (1-month band hit 26% → 74%), but Kronos still loses to the
bootstrap baseline: 1-month CRPS 8.4% vs 6.3% of price, band hit 74% vs 83%, no direction edge (47%). The cards say so
(`kronos.verdict`). Re-run `scripts/backtest_fans.py` to store Kronos v2 backtest scores; the scorecard shows only
current model versions.
