# Market data sources

The rule throughout: a value is shown with the category it really has, and nothing is called live unless it came from an authorised real-time feed within the last 15 seconds. No such feed is configured in this installation.

## Summary

| Provider | What it publishes | Access in BondCore | Category | Status here |
|---|---|---|---|---|
| RBI press releases | G-Sec and T-Bill auction notices and full results (cut-off price and yield, notified amount, bids received) | Automated, throttled to one request per 2 s | HISTORICAL_OBSERVED | 200 documents archived, Dec 2025 to Dec 2026 |
| CCIL | ZCYC (NSS) parameters daily; NDS-OM market watch | Manual file import only | BENCHMARK / DAILY_CURVE | Import path tested; no CCIL data bundled |
| FBIL | G-Sec and T-Bill valuation benchmarks | Manual file import only | BENCHMARK / DAILY_CURVE | Import path tested; no FBIL data bundled |
| Intraday provider | Real-time quotes | Connector interface only | INTRADAY | Not configured (`UNCONFIGURED`) |
| BondCore model | NSS curves fitted to RBI cut-offs | Computed | MODEL_DERIVED | 47 curves |
| Manual upload | Any file with a declared source | Manual | as declared, including SYNTHETIC | Available |

The registry lives in `src/bondcore/marketdata/providers.py` and is seeded into `market_data_providers`.

## RBI

RBI publishes a press release for every primary auction: G-Secs on Fridays, T-Bills on Wednesdays. BondCore uses two kinds of release:

- Auction notices (security name, coupon, maturity, settlement date, notified amount).
- Full auction results (cut-off price and implied yield, competitive and non-competitive bids, amounts accepted).

Access terms: RBI's copyright notice allows reproduction "accurately and without modification" with acknowledgement. BondCore stores the press-release URL and release number with every observation, keeps the original HTML byte for byte (gzip), and identifies itself in the User-Agent. Retrieval is two commands:

- `bondcore fetch-rbi --months N` walks the monthly archive pages.
- `bondcore poll-rbi` reads RBI's RSS feed for new releases.

Some RBI results publish "–" instead of a cut-off when an auction was cancelled or fully devolved. Those 18 rows are rejected with a recorded reason, never filled in.

## CCIL

CCIL's Terms of Use (clause 4.8) prohibit systematic or automated collection, clause 4.1 restricts commercial use without written consent, and clause 5.2 forbids copying content that is not offered for download. BondCore therefore has no CCIL scraper. A user who has downloaded the ZCYC parameter file themselves can upload it to `POST /api/v1/market-data/import` with layout `nss_params` (or send the parameters as JSON to `POST /api/v1/curves/import`), or use the import tab on the dashboard's market-data page. The importer validates the file as described under "Manual file import" below and stores the curve with the category the user declares.

## FBIL

No documented public API was found. The website is a single-page application backed by undocumented endpoints, which BondCore does not call. Some valuation outputs appear to be subscription products and redistribution terms were not confirmed. Supported path: manual import of a user-downloaded file with the source declared.

FBIL rows dated before 2018-03-31 are refused, because FBIL's methodology (version 6, page 2) says FBIL took over G-Sec valuation from FIMMDA from that date. There is no dedicated FBIL parser: the generic `observations` layout below is safe for FBIL-labelled data, but no genuine FBIL file has been seen, so its column layout is not mapped.

## Manual file import

`POST /api/v1/market-data/import` (dashboard: market data, import tab) accepts a CSV (UTF-8) or the first sheet of an XLSX, at most 5 MB. The rules are in `src/bondcore/marketdata/import_rules.py`, the parser in `marketdata/files.py`, and the checks against the bond master, row accounting and storage in `services/manual_import.py`.

### Layouts

| Layout | Columns (case-insensitive) |
|---|---|
| `observations` | `date`, `instrument` and/or `isin`, `observation_type`, `value`, `unit`; optional `settlement_date`, `currency`, `source_reference` |
| `curve_points` | `curve_date` (or `date`), `tenor_years` (or `tenor`), `rate` (or `zero_rate`, `yield`) |
| `nss_params` | `date`, `beta0`..`beta3` (or ß0/β0/b0 ...), `tau1`, `tau2` |

A missing, duplicated or blank-but-filled column, or an empty file, refuses the whole file with a 422 before anything is written (`missing_columns` with hints for semicolon-delimited and wide files, `duplicate_columns`, `blank_header`, `empty_file`, `invalid_file`). Unknown extra columns are ignored with one warning. A row with more cells than the header is rejected.

Observation types: `CLOSE_PRICE`, `CLEAN_PRICE`, `VALUATION_CLEAN_PRICE`, `DIRTY_PRICE`, `VALUATION_DIRTY_PRICE`, `CLOSE_YIELD`, `YTM`, `VALUATION_YTM`, `PAR_YIELD`, `ZERO_RATE`, `ACCRUED_INTEREST`, `TRADED_AMOUNT`, `TRADE_COUNT`. Every `AUCTION_*` type is reserved for RBI data and refused, because curve fitting and market valuation select auction observations by type without looking at the provider.

### Rule tiers

- R (representational, hard): the value can't be stored faithfully or read without guessing. The row is rejected.
- S (structural, hard): the value contradicts the definition of the instrument or field. The row is rejected.
- W (warning, configurable): possible but unusual. The row is stored with status WARNING.

Numbers (R): optional sign, decimals and exponent notation (`9.95E1`) are accepted. Thousands (`1,234,567.5`) and Indian (`12,34,567.5`) grouping are accepted; any other comma, including a decimal comma, is `ambiguous_grouping`. NaN and Infinity are `not_finite`. Values must fit `NUMERIC(28,12)`: magnitude below 10^16, and more than 12 decimals are rounded half-even with an INFO row. The cell text is kept exactly in `original_value` (at most 120 characters; a longer cell is rejected, never cut). A `%` sign is accepted only on rates when the upload declares percent. XLSX numbers are binary floats in Excel itself; one INFO row notes it.

Prices: every price is per 100 of face value, and the unit must say so (it must contain "100", for example `INR per 100 face (clean)`); otherwise `unit_basis_missing`. Prices are never converted between clean and dirty or rescaled.

| Rule | Tier |
|---|---|
| price > 0 | S |
| clean price above the dirty price for the same instrument, date and settlement in one file | W |
| T-Bill or zero-coupon price above the redemption amount | W |
| implied yield (engine, matched FIXED / TBILL / ZERO bonds) outside the yield band; or the engine can't solve | W |
| price band per class, only when no implied yield is available (matched bond that is not priceable): FIXED 50-150, TBILL 80-100, ZERO above 100 | W |
| accrued interest below zero | W |
| amount below zero, count not a whole number ≥ 0 | S |

Yields: stored as decimals (0.0715), divided by 100 exactly when the upload declares percent. The only hard rule is y > -f, where f is the matched bond's coupon frequency, else the frequency named in the unit ("s.a." = 2), else 1. There is no upper bound. Warnings: outside 2% to 15%, a decimal-looking value with percent declared or the reverse, and a unit that names the other convention. NSS tau must be above zero (S); beta0 gets the yield band; beta1 to beta3 have none.

Dates: `date_format` is `auto` (the default), `YYYY-MM-DD`, `DD-MM-YYYY`, `DD/MM/YYYY` or `DD-Mon-YYYY`. `auto` accepts only YYYY-MM-DD, DD-Mon-YYYY / DD Mon YYYY and real XLSX date cells; every numeric day-month date (05-12-2026, even 27-11-2026) needs an explicit format. Two-digit years, impossible dates, trailing text, XLSX dates with a time and XLSX numbers not formatted as dates are rejected. Hard range rules: not after today in India (Asia/Kolkata), not before the minimum date (1992-01-01, the start of RBI's dated-securities auctions; FBIL 2018-03-31), not after the matched bond's maturity, settlement not before the observation date. Warnings: before the bond's issue date (when-issued), settlement more than 7 days after the date.

Currency (prices, accrued, amounts only; yields and rates have none): the row's `currency` column, else the form's `currency` field, else the matched bond's currency, else the provider's documented currency (FBIL and CCIL: INR), else the row is rejected as `currency_unresolved`. A row or form currency that differs from the bond's is `currency_mismatch`. Nothing is converted. The source is stored in `provenance.currency_source`.

Identity: an ISIN is checked (ISO 6166 check digit) only when one is supplied, in an `isin` column or as an instrument that has the exact ISIN shape. Matching is by ISIN, then by security code with case ignored and whitespace collapsed; there is no fuzzy matching. A supplied ISIN for a bond without one is kept in `provenance.supplied_isin` and never written to the bond master. An ISIN and a name that point to two different bonds are `identifier_conflict`. Unmatched rows are stored as WARNING (or rejected with `BONDCORE_IMPORT_UNMATCHED_POLICY=reject`).

Category per provider: FBIL and CCIL uploads may be BENCHMARK, DAILY_CURVE or SYNTHETIC; MANUAL anything the provider registry lists. FBIL valuations can't be stored as HISTORICAL_OBSERVED.

### Settings

| Variable | Default | Kind |
|---|---|---|
| `BONDCORE_IMPORT_MIN_DATE` | 1992-01-01 | hard floor |
| `BONDCORE_IMPORT_MIN_DATE_BY_PROVIDER` | `{"FBIL": "2018-03-31"}` | hard floor per provider |
| `BONDCORE_IMPORT_WARN_YIELD_MIN` / `_MAX` | 0.02 / 0.15 | warning band; origin: stored RBI cut-off yields were 5.21% to 7.93% |
| `BONDCORE_IMPORT_WARN_PRICE_BANDS` | `{"FIXED": {"min": 50, "max": 150}, "TBILL": {"min": 80, "max": 100}, "ZERO": {"min": null, "max": 100}}` | warning bands; origin: stored cut-off prices 91.44-103.23 (FIXED), 93.70-98.72 (T-Bills) |
| `BONDCORE_IMPORT_WARN_SETTLEMENT_DAYS` | 7 | warning |
| `BONDCORE_IMPORT_UNMATCHED_POLICY` | `store` | `store` or `reject` |

An invalid value stops the API at start-up. The values in force are copied into every job's `parameters.thresholds`.

### Row accounting and conflicts

Every data row (a line with at least one non-blank cell) gets exactly one disposition, decided in this order: rejected, conflict, duplicate in the file, duplicate of a stored row, inserted. Inserted rows are split into inserted without warnings and inserted with warnings. The importer checks that the six counts add up to the number of data rows before committing; if they don't, nothing is stored and the job is FAILED.

A stored observation is never updated or deleted by an import. A row whose key (provider, instrument, type, date, settlement) is already stored with a different value is not stored; nor is any row of a group that disagrees within the file. Each conflict is recorded as an ERROR data-quality row naming both values and their row numbers, and in `ingestion_jobs.parameters.conflicts` with the original cells. Equal values written differently (`99.5`, `99.50`) are duplicates, listed in one INFO row. For curve layouts, a conflicting date or tenor means no curve for that date.

The response keeps `job` (with `parsed`, `inserted`, `duplicates`, `rejected`, and `parameters.summary` holding every count), `errors` (first 200 lines) and `curves`, and adds `issues` (first 200, each with row, column, code, tier, severity and message). The data-quality table holds every issue.

### Storage and failures

The uploaded file is kept under its SHA-256: `data/raw/manual/{sha256}.csv` (or `.xlsx`). It is first written to `data/raw/manual/.staging/` and fsynced, the job runs inside a savepoint under a per-provider PostgreSQL advisory lock, the file is renamed into place, and then the transaction commits. A failure at any stage leaves no rows from that upload; a FAILED job and an audit event are written in a separate transaction where possible. A commit failure returns 503 `import_failed_retry`. A crash between the rename and the commit can leave a stored file that no row references, which is harmless; `bondcore raw-files check` lists such files, stale staging files and raw-document rows whose file is missing, and `--remove-unreferenced` deletes the first two kinds (never a referenced file).

## Intraday (Mode B)

`src/bondcore/marketdata/intraday.py` implements the provider side without any provider attached:

- a `QuoteProvider` interface and a polling REST adapter configured by `BONDCORE_INTRADAY_PROVIDER`, `BONDCORE_INTRADAY_ENDPOINT` and `BONDCORE_INTRADAY_API_KEY`;
- per-quote outcomes `ACCEPTED`, `DUPLICATE`, `OUT_OF_ORDER`, `INVALID`;
- a supervisor with exponential backoff and health states;
- freshness classification (LIVE within 15 s, DELAYED within 20 min, then STALE).

Connecting a real feed needs a licensed provider and credentials. That is a cost and contract decision for the operator, so nothing here pretends to have one. The unit tests drive the adapter with an in-memory HTTP transport and label that data as test data.

## Mode A (historical) vs Mode B (intraday)

Mode A is everything currently in the database: archived, dated, source-linked RBI results plus model curves derived from them. Mode B is the connector path above. The dashboard header shows the newest observation date and states that prices are historical or model-derived, not live quotes.
