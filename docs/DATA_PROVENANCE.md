# Data provenance

Every number BondCore stores can be traced to the document it came from, or is labelled as model output or synthetic input.

## Raw archive

`data/raw/rbi/` holds 200 RBI press releases as gzipped HTML plus `manifest.jsonl`. Each manifest line records:

| Field | Meaning |
|---|---|
| `prid` | RBI press-release id |
| `url` | the page it was retrieved from |
| `source_identifier` | RBI release number, e.g. `2026-2027/1625` |
| `category` | `GSEC_NOTICE`, `GSEC_RESULT`, `TBILL_NOTICE`, `TBILL_RESULT` |
| `published_date` | publication date shown by RBI |
| `retrieved_at` | UTC time BondCore fetched it |
| `sha256` | hash of the uncompressed HTML |

Ingestion recomputes the SHA-256 of every file before parsing and rejects a mismatch.

## Ingestion steps

From `src/bondcore/marketdata/pipeline.py`:

1. Read the manifest and verify each file's SHA-256.
2. Register the raw document in `raw_documents` (compressed content, hash, URL, retrieval time).
3. Parse notices (settlement dates, maturities) and full results.
4. Validate presence and ranges.
5. Normalise identifiers (security code, maturity) and upsert the bond master.
6. Normalise timestamps (publication date, settlement date).
7. Cross-check the published yield against the yield the engine computes from the published price (tolerance 0.5 bp).
8. Check the jump against the previous observation of the same security (60 bp, scaled by the square root of elapsed months).
9. Detect duplicates with a deterministic key.
10. Persist observations with provenance.
11. Write an audit event.

Every check result is stored in `data_quality_results`, pass or fail, so the market-data page can show what was checked and why a value was rejected or flagged.

## Range rules

| Observation | Allowed range |
|---|---|
| cut-off price, weighted average price | 40 to 250 per 100 |
| cut-off yield, weighted average yield | −5% to 30% |
| notified amount | 0 to 200,000 crore |
| competitive bids received | 0 to 2,000,000 crore |
| curve zero rate | −5% to 30% |

## Observation provenance

Each row in `market_observations` carries `provider_id`, `raw_document_id`, `ingestion_job_id`, `source_url`, `source_identifier`, `observation_date`, `retrieved_at`, `settlement_date`, `original_value` and `normalized_value` with unit and currency, `data_category`, `validation_status` with messages, a `provenance` JSON object and a `dedupe_key`. Re-ingesting the same archive inserts nothing: the measured re-run found 2250 duplicates and added 0 rows.

## Labels

Data category (what the value is):

| Category | Meaning |
|---|---|
| HISTORICAL_OBSERVED | published by the source for a past date (all RBI data) |
| BENCHMARK | official benchmark imported from a file (CCIL, FBIL) |
| DAILY_CURVE | official daily curve imported from a file |
| INTRADAY | from an authorised real-time provider (none configured) |
| MODEL_DERIVED | computed by BondCore (fitted curves, curve prices) |
| SYNTHETIC | hypothetical, scenario or user-declared test input |

Freshness (how current it is), from `freshness.py`:

| Label | Rule |
|---|---|
| LIVE | intraday, real-time provider, age ≤ 15 s |
| DELAYED | intraday, age ≤ 20 min |
| CURRENT | newest scheduled publication still inside the provider's cadence (8 days for RBI) |
| HISTORICAL | an older observation kept for history |
| STALE | newest value older than the cadence, or intraday older than 20 min |
| SIMULATED | SYNTHETIC category |
| UNAVAILABLE | no observation |

A valuation whose market input is more than 10 days older than the settlement date returns status `OK_STALE_INPUT` and the dashboard shows a warning.

Imported synthetic curves are never chosen as the default curve; a caller has to request them by id or category.

## Current dataset

Measured after `bondcore seed` on the bundled archive: 200 documents, 119 securities, 2250 observations, 18 rejected rows (no cut-off published), 6 observations without a known settlement date, observation dates 2025-12-03 to 2026-12-02.
