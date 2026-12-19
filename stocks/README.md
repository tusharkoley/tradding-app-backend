# Technical indicators

Run `python manage.py compute_technicals --days 60` to recompute recent indicators from stored prices. Use `--days 0` only when a full historical recompute is needed. The command does not download missing prices.

RS Industry is the percentile rank of each stock's 63-observation price return among its industry peers with valid returns on the same date. Each ticker uses its own trading observations, so holidays on other exchanges do not shorten its lookback. `--tickers` limits writes, while ranking still includes all peers. A filtered run therefore loads the full price universe.

RS stays null for the first 63 observations and when either endpoint price is missing, non-finite, or non-positive. Do not replace these values with zero or stale scores. The command reports latest output coverage and sample tickers without RS. Missing price history must be backfilled before recomputing.

The latest APIs select the newest dated row per ticker; the RS threshold is applied after that selection. Deploy the API fix to stop historical warm-up rows appearing as the latest RS. Recompute recent indicators to apply the corrected trading-calendar calculation. API caches expire within five minutes; `run_daily_market_refresh` clears the cache after a successful refresh. Failed indicator writes now cause the command to fail instead of reporting success.

# Fill missing company profiles from Yahoo Finance

From the repository root, preview a small sample:

```sh
.venv/bin/python backend/manage.py enrich_companies_yahoo --dry-run --limit 3
```

Run once for all incomplete companies:

```sh
.venv/bin/python -u backend/manage.py enrich_companies_yahoo
```

The command preserves populated fields and stored tickers, converts `.US`, `.NSE`, and `.LSE` tickers for Yahoo, and fills descriptions, websites, addresses, names, countries, sectors, and industry subgroups where available. It preserves the app's convention of storing broad sector groups in `industry`. Text is limited to existing database field lengths (descriptions: 2,000 characters). It does not create companies or change prices or technical indicators.

Use `--tickers AAPL.US RELIANCE.NSE`, `--limit`, `--sleep 2`, or `--retries 2` to control a run. Each run prints the path to an exclusive JSONL audit file under `/tmp`, recording original and proposed values before writes and errors per company. Save that file elsewhere if you need a permanent audit. `--audit-file PATH` chooses another location; it must not already exist. Updates commit per company, so completed companies remain updated if interrupted. Re-running fills remaining gaps. Five consecutive failures stop the run. Yahoo may not provide every field for every company. Cached browser data can remain visible until its 12-hour freshness period expires.

# Stock API access restrictions

All `/stocks/` endpoints (including company lists/details, historical/latest prices, technicals and industry rankings) require the exact `Origin: https://tradezens.com` header. Missing origins, `null`, HTTP origins, other domains and `www` are rejected with 403. This also applies to authenticated/staff requests. CORS and CSRF trusted origins now use this same allowlist; the old `FRONTEND_ORIGINS` setting no longer controls it. Direct browser navigation, Swagger tools and scripts must supply the allowed origin. This header is a browser-origin restriction, not authentication: a non-browser client can forge it. Existing write permissions still apply.

Each IP shares 20 stock requests in any rolling 60 seconds, across all endpoints, users, workers and replicas. Request 21 receives 429 with `Retry-After`. Cached responses also consume the budget; allowed OPTIONS preflights do not. Users behind the same public IP share a budget. Rotating tokens cannot reset it. Rate-limit storage errors fail closed with 503.

**Before deploying the updated backend**, apply its migration to the configured PostgreSQL database:

```sh
.venv/bin/python backend/manage.py migrate stocks
```

The strict limiter uses a shared database row lock and requires PostgreSQL (or another database with real `SELECT FOR UPDATE` support). SQLite deliberately returns 503 for stock requests. No Redis service is needed. Run this cleanup periodically, for example daily:

```sh
.venv/bin/python backend/manage.py cleanup_stock_rate_windows
```

Production defaults accept only `https://tradezens.com`. For local frontend development only, explicitly set `STOCK_API_ALLOWED_ORIGIN=http://localhost:5173` in the local backend environment; do not apply that override in production. The value is a single origin, never a comma-separated list or wildcard.

On Railway, `RAILWAY_ENVIRONMENT_ID` automatically enables `STOCK_API_TRUST_RAILWAY_PROXY=true`: the limiter uses the edge's `X-Real-IP` header. Enable this only when the service is reachable exclusively through an edge that overwrites this header. Outside Railway it defaults to false and uses the socket's remote address, ignoring caller-supplied forwarding headers. Keep this trust setting false for direct connections; otherwise forged headers could reset the budget.

Validate the restrictions without network/database access:

```sh
.venv/bin/python backend/manage.py test stocks.test_api_security --noinput
```

# Home and industry ranking snapshots

From the backend directory, apply the migration before starting the updated API
and daily refresh worker. Seed snapshots once from a known good market dataset
while the daily import is idle.

```sh
python manage.py migrate stocks
python manage.py publish_market_snapshots
```

The second command uses existing prices and indicators and makes no vendor calls.
If the import is incomplete, wait for a successful `run_daily_market_refresh`
instead. Deploy the updated command to the scheduled worker as well as the API.
Run the standalone publisher again to include company edits before the next refresh.

The API serves `/stocks/snapshots/home/` and
`/stocks/snapshots/industry-ranking/?months=3&country=India` under the usual
stock origin and rate limits. Omit country for all markets. A missing snapshot
returns 404 so the frontend can use the original endpoints during rollout.
The browser revalidates each response with its content ETag. The market date is
in `as_of_date` and publication time is in the `X-Market-Published-At` header.

A failed import or publication leaves the previous snapshots intact. Check
the worker logs, correct the failure and rerun the daily job. Publication
requires current company prices, at least one RS score and a nonempty
three-month global ranking. A narrower filter can legitimately have no rows.

# Split-adjusted price backfill

`run_daily_market_refresh` now runs raw-price loading, split-history refresh and
split-adjusted price rebuilding, technical indicators, snapshot publication and cache clearing.
Deploy this change to your daily refresh service; running `update_prices_eodhd`
alone still updates only raw prices. Configure `EODHD_API_KEY` (or `--api-token`).
The split step fetches history once per stored ticker and rebuilds its adjusted
history, so allow additional API quota and runtime. A split-step failure stops
the remaining pipeline; completed ticker updates remain committed for retry.
`--dry-run` previews both price steps and skips indicator, snapshot and cache writes.

Stored tickers ending in `.FOREX` (including spot-metal pairs such as
`XAGUSD.FOREX`) bypass the corporate split API and receive factor-1 adjusted
OHLC rows. This keeps their charts populated without a failing split request.
Equity HTTP errors still stop the pipeline; a 404 is not treated as empty split
history for a stock. Completed ticker transactions remain saved after a failure.

`StockSplit` stores complete effective-date split history; `SplitAdjustedPrice` stores split-only OHLC linked to each raw `Price`. Raw OHLC must be unadjusted EODHD prices. Verify older Yahoo imports before processing them: already-adjusted rows would be adjusted twice. This command does not replace raw data, update indicators, or switch chart/API consumers.

Set `EODHD_API_KEY` in the existing backend environment. First preview one stored ticker (use its exact database spelling):

```sh
.venv/bin/python backend/manage.py backfill_split_adjusted_prices --tickers AAPL --dry-run
.venv/bin/python backend/manage.py backfill_split_adjusted_prices --tickers AAPL
```

Use `AAPL.US` instead if that is how it is stored. To process all tickers with prices:

```sh
.venv/bin/python backend/manage.py backfill_split_adjusted_prices --sleep 0.5
```

Each ticker fetches its full history from `GET /api/splits/{symbol}?fmt=json` (no date window). A successful response replaces that ticker's split records, including corrections/removals, and upserts its adjusted OHLC in the same transaction. An empty array means no splits. Invalid responses stop the command without changing that ticker; earlier completed tickers remain committed. Re-running is safe. Requests consume the provider's API quota; there is no automatic retry on errors.

Only splits effective by today apply, and a split changes strictly earlier candles. Multiple ratios compound. EODHD volume is already split adjusted and is left on the raw row. Split parsing follows https://eodhd.com/financial-apis/api-splits-dividends (new shares / old shares).

Run after the daily raw-price loader to fetch new splits and rebuild adjusted prices. To rebuild offline using already verified, complete `StockSplit` history:

```sh
.venv/bin/python backend/manage.py backfill_split_adjusted_prices --local-splits
```

Offline mode treats missing split records as no splits; use it only after establishing complete history. Do not run overlapping loaders/backfills for the same ticker. Technical calculations still read raw prices.

# Chart historical price contract

`GET /stocks/company/<ticker>/prices/` now reads persisted split-adjusted OHLC.
The frontend chart already uses this route, so no frontend URL change is needed.
The JSON array retains all existing Price fields: id, ticker, date, open, high,
low, close, volume, dividends, stock_splits and company. Only OHLC changes basis;
rows are ordered by date ascending. Metadata and volume retain their stored
values. Successful responses include `X-Price-Basis: split-adjusted`.

If any raw row lacks its adjusted counterpart, the route returns 503 with a
detail message and `Cache-Control: no-store`, rather than silently omitting dates
or mixing adjusted and raw candles. A ticker with no raw history still returns
200 with an empty array. The daily refresh/backfill must complete for the ticker
before its chart can load. No new migration is needed for this endpoint change.
Raw-price write/detail endpoints, latest-price lists and technical indicators
retain their existing behavior. Moving averages have not been recalculated on
the adjusted basis in this change. Reload an open chart after deployment to
discard the frontend's previously cached raw history.

Regression tests: `python manage.py test stocks.test_chart_prices stocks.test_api_security`.

The local HTTP fixture is based on EODHD's documented split response; a published owner mock was not used because Postman CLI is signed out. Orbit discovery did not find a matching historical endpoint; the provider documentation supplied the contract. For HTTP integration verification, run `postman simulation run postman/simulations/eodhd-splits.sim.yaml --port 4900 --output ndjson` and run `stocks.test_split_adjustment` with `SPLIT_SIMULATION_TEST=1`, `EODHD_API_KEY=fixture`, and `EODHD_BASE_URL=http://127.0.0.1:4900/eodhd/api` against a test database. Never point production jobs at the fixture.
