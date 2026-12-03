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

CCIL's Terms of Use (clause 4.8) prohibit systematic or automated collection, clause 4.1 restricts commercial use without written consent, and clause 5.2 forbids copying content that is not offered for download. BondCore therefore has no CCIL scraper. A user who has downloaded the ZCYC parameter file themselves can upload it to `POST /api/v1/market-data/import` with layout `nss_params` (or send the parameters as JSON to `POST /api/v1/curves/import`), or use the import tab on the dashboard's market-data page. The importer validates the columns, ranges and dates and stores the curve with the category the user declares.

## FBIL

No documented public API was found. The website is a single-page application backed by undocumented endpoints, which BondCore does not call. Some valuation outputs appear to be subscription products and redistribution terms were not confirmed. Supported path: manual import of a user-downloaded file with the source declared.

## Intraday (Mode B)

`src/bondcore/marketdata/intraday.py` implements the provider side without any provider attached:

- a `QuoteProvider` interface and a polling REST adapter configured by `BONDCORE_INTRADAY_PROVIDER`, `BONDCORE_INTRADAY_ENDPOINT` and `BONDCORE_INTRADAY_API_KEY`;
- per-quote outcomes `ACCEPTED`, `DUPLICATE`, `OUT_OF_ORDER`, `INVALID`;
- a supervisor with exponential backoff and health states;
- freshness classification (LIVE within 15 s, DELAYED within 20 min, then STALE).

Connecting a real feed needs a licensed provider and credentials. That is a cost and contract decision for the operator, so nothing here pretends to have one. The unit tests drive the adapter with an in-memory HTTP transport and label that data as test data.

## Mode A (historical) vs Mode B (intraday)

Mode A is everything currently in the database: archived, dated, source-linked RBI results plus model curves derived from them. Mode B is the connector path above. The dashboard header shows the newest observation date and states that prices are historical or model-derived, not live quotes.
