# Testing

```bash
python -m pytest -q                 # everything (602 tests)
python -m pytest -q -m "not db"     # no database needed
python -m pytest -q tests/engine    # engine only
```

Last full run on the development machine (2026-12-06, after the identifier review work): 602 passed in 243 s.

| Suite | File | Tests |
|---|---|---|
| Pricing invariants | `tests/engine/test_pricing_invariants.py` | 117 |
| QuantLib reference | `tests/engine/test_quantlib_reference.py` | 81 |
| Day count and schedule | `tests/engine/test_daycount_schedule.py` | 21 |
| Independent audit (hand examples, from-scratch reference, QuantLib edge cases) | `tests/engine/test_independent_audit.py` | 32 |
| Curves, scenarios, batch, elasticity | `tests/engine/test_curves_scenarios.py` | 15 |
| Market-data units | `tests/marketdata/test_ingestion_units.py` | 21 |
| Identifier rules (ISIN checks, normalisation, guards) | `tests/marketdata/test_identifiers_units.py` | 16 |
| RBI outstanding-list parser and matcher | `tests/marketdata/test_identifier_import_units.py` | 9 |
| File-import rules and parser | `tests/marketdata/test_import_rules.py` | 93 |
| API and database integration | `tests/integration/test_api.py` | 45 |
| File-import route: accounting, conflicts, stages | `tests/integration/test_import_route.py` | 45 |
| RBI data unaffected by manual imports | `tests/integration/test_rbi_isolation.py` | 3 |
| Sign-in, sessions, throttling | `tests/integration/test_auth.py` | 28 |
| PostgreSQL role privileges | `tests/integration/test_db_privileges.py` | 31 |
| Identifier schema, claims and status | `tests/integration/test_identifiers.py` | 17 |
| Issuance history | `tests/integration/test_issuance_history.py` | 6 |
| RBI outstanding-list import | `tests/integration/test_identifier_import.py` | 3 |
| Identifier review: verify, reject, supersede, defer, permissions | `tests/integration/test_identifier_review.py` | 17 |
| End-to-end demo, including redirected output on Windows | `tests/demo/test_demo.py` | 2 |

Counts include parametrised cases. Markers: `db` (needs PostgreSQL), `slow`, `network` (none of the default tests touch the network).

## Engine invariants

These hold for every bond in a seeded random set (fixed seeds, so failures reproduce):

- identical inputs give bit-identical outputs;
- dirty = clean + accrued exactly, and yield → price → yield round-trips to 1e-9 in both yield and price;
- price is strictly decreasing in yield;
- a bond whose yield equals its coupon prices at 100 on a coupon date;
- coupon amounts and accrued interest match hand calculations under 30E/360;
- the float kernel matches the 28-digit `Decimal` reference to 1e-10;
- Macaulay, modified duration, convexity and DV01 match central finite differences;
- 8 threads pricing 200 valuations concurrently get the same answers as a serial run;
- key-rate DV01s sum to the curve DV01 (1e-8);
- the batch kernel matches the scalar path;
- on a flat curve, curve pricing equals yield pricing.

Edge cases: settlement on or after maturity, near-maturity bonds, negative yields, yields near the ±bounds, prices with no yield in range (a clear error, not a guess), short and long front stubs, back stubs, end-of-month and leap-year maturities, an off-cycle first coupon (rejected), business-day adjustment that moves only the payment date, T-Bills that must use the money-market convention.

## QuantLib reference

80 random G-Sec-style bonds (seed 2024) priced by BondCore and by QuantLib 1.44 with the matching conventions. Tolerances: accrued 1e-9, clean price 1e-8, yield 1e-8, Macaulay and modified duration 1e-7, convexity 1e-5. QuantLib is a test dependency only. A larger run of 2,000 random bonds (seed 7) agrees everywhere except 12 bonds on 30/360 US settled on the 31st; the extra test pins that difference (see `docs/KNOWN_LIMITATIONS.md`).

## Market data

- Parsers on archived RBI pages (`tests/fixtures/rbi/`), including the page that exposed the "Non-Competitive" regex bug and a results page with a "–" cut-off.
- HTTP client: 503 is retried, 404 is not, connection errors mark the provider DOWN, 429 honours `Retry-After`.
- Freshness labels at the boundaries.
- Intraday adapter: per-quote outcomes in one batch are exactly ACCEPTED, ACCEPTED, DUPLICATE, INVALID, ACCEPTED, INVALID; a batch is processed in timestamp order; a quote older than one already accepted in an earlier batch is OUT_OF_ORDER; the supervisor backs off and recovers.
- File import (`test_import_rules.py`, no database): exact decimals, exponent notation, grouping, NaN and Infinity, column capacity and scale, original text kept; strict dates with and without a declared format, the India-time "today" and the date floors; ISIN check digits; observation types and reserved `AUCTION_*` types; units; every file-level refusal (missing, duplicate and blank columns, empty file, wrong file type) with hints; settings validation at start-up. The cases follow `investigations/fbil-2026-12-05/TEST_MATRIX.md`, sections A, C, D, F and G.

## Integration

Runs against a separate database (`BONDCORE_TEST_DATABASE_URL` and `BONDCORE_TEST_MIGRATION_DATABASE_URL`, or the configured URLs with the database name changed to `bondcore_test`). The fixture downgrades to base and upgrades to head as the migration role, then ingests the archive, fits curves and serves requests as the runtime role, once per session, with random keys and passwords generated for the run. Anonymous access is off, as in production; the default test client is a viewer API user. Skipped if the database is unreachable.

What it covers:

- health, readiness and security headers;
- 401 without credentials and for unknown keys, 403 for missing permissions, analyst cannot ingest, audit log needs `read_audit`, 429 with `Retry-After`;
- sign-in: identical failures for wrong password, unknown, disabled and password-less users; token and password stored only as hashes; absolute and idle expiry; sign-out revocation; role boundaries through sessions; per-username and per-address throttling;
- database roles: runtime role attributes and grants, 17 privileged statements and 6 Alembic operations refused for the runtime role, DDL allowed for the migration role;
- the API reproduces RBI cut-off yields within 0.005 bp and matches the engine exactly;
- market valuations carry HISTORICAL_OBSERVED source and an old input returns `OK_STALE_INPUT`;
- batch results equal single results;
- the latest curve is MODEL_DERIVED, interpolation flags extrapolation at 50 years but not at 10;
- no provider ever reports LIVE;
- re-ingestion is idempotent;
- a CCIL-format NSS file imported as SYNTHETIC is never the default curve, and a bad file returns `invalid_file`;
- file import (`test_import_route.py`, matrix sections B to J): price rules per instrument class, implied yields from the engine, currency resolution, ISIN and name matching, a 20-row file in which every disposition appears and the counts add up, conflicts that keep both values and never update a stored row (checked with a statement listener), and a fault injected at every storage stage (including a real commit failure from a deferred trigger in the test database, a crash between file promotion and commit, and concurrent uploads);
- RBI isolation (`test_rbi_isolation.py`, matrix section K): the RBI observations hash, model-curve zero rates (within 0.1 bp) and market valuations equal the values recorded with the b2e271e code; manual imports leave them, the provider rows and the curve-fitting window unchanged, and the RBI modules are unchanged since that commit;
- identifier mapping, phase 1 (`test_identifiers.py`): after `refresh-status` 35 of the 99 T-Bill rows are COMPOSITE and 64 have a single tenor, with RBI observations and market valuations unchanged; one verified ISIN cannot reach two bonds, including two concurrent verifications; one verified ISIN per bond; a composite bill cannot take an ISIN and a bond with a verified ISIN cannot become composite; moving an ISIN needs the old claim superseded with a link; claim and review shape rules; the runtime role cannot delete claims; `identifiers check` reports ISINs written around the claims. All ISINs in these tests are synthetic (`IN999...`);
- identifier mapping, phase 2 (`test_issuance_history.py`): 244 auction events (12 NEW, 91 REISSUE, 141 T-Bill), the first event of each of the 12 new securities is its NEW one and the 8 older securities have only REISSUE events, every dated-security event has its GoI notification, the composite bill's two tenors stay separate, 33 RBI spellings kept (including "New GS 2029" printed for two different securities), bonds and RBI observations unchanged, a re-run creates nothing, and a tampered event is reported and left as it is;
- identifier mapping, phase 4 (`test_identifier_import.py`, `tests/marketdata/test_identifier_import_units.py`, synthetic pages built by `tests/fixtures/rbi_outstanding.py` with IN999 ISINs): the parser refuses a changed heading, header, date format, duplicate ISIN or unknown security type; all 20 dated bonds become HIGH candidates while a second "6.57% GS 2033" with another maturity and a green bond sharing a maturity date stay near misses; a dry run stores nothing; re-importing writes nothing; a maturity one day off, a wrong check digit (kept as printed, never corrected), a different issue date, an issue date after archived auctions and two ISINs for one key all go to review instead of becoming candidates; an ISIN verified on another bond, a bond with another verified ISIN, and two pages disagreeing are flagged; `bonds.isin` is never written;
- identifier mapping, phase 5 (`test_identifier_review.py`): every role can read claims and the comparison, only admins can verify, reject or supersede (viewer and analyst get 403), a note and at least one claim are required; verifying the 20 synthetic candidates sets `bonds.isin` and VERIFIED, fills the 8 missing issue dates from the source and leaves existing ones, writes one audit event per claim with before and after, leaves T-Bills and the composite record alone, and leaves market valuations and RBI observations unchanged; the bond routes return the ISIN's source; a batch with one bad claim changes nothing and names the bad claim; two claims for one bond or one ISIN in a request, an ISIN verified for another bond, a wrong check digit and a composite bill are refused; two reviewers verifying the same claim at once give one verification (the second waits for the lock, then is refused); rejecting closes the claim's review and a rejected claim cannot be verified; a verified claim must be superseded rather than rejected, which moves the bond to the new ISIN with a link; reviews can be deferred once; the CLI reviewer must be an active admin, and `--all-high-candidates` takes the newest claim per bond and ISIN. `test_j1_no_attribute_assignment_of_isin` allows `.isin =` only in the review service;
- every GET endpoint the dashboard uses returns 200.

## Browser check of the review page

`audit/e2e_identifier_review.py` drives the Identifier Review page in headless Edge or Chrome through the DevTools protocol, signed in through the dashboard's own login with passwords read from files (never printed). Run it only against a dashboard whose API uses the test database seeded with synthetic IN999 claims, because it verifies, rejects and defers claims. It checks that an analyst sees the claims with no controls and that a forged verify request from the analyst session gets 403; that an admin's select-all takes one claim per bond (20 of 38 rows when two documents carry the same pairs), the review button waits for a note, the confirmation lists every bond and ISIN, and verification fills the 8 missing issue dates; that a conflicting claim can be rejected with a reason and a review deferred; that the bond page shows the ISIN, VERIFIED, the source date and the reviewer; and that neither page logs console errors. Last run: 22 of 22 checks passed (`audit/out/e2e_identifier_review.json`).

## Demo

`tests/demo/test_demo.py` runs `python -m bondcore.demo` in a subprocess and checks the report contents and that it finishes in under 180 s.

## Static checks

- `npx tsc --noEmit` and `next build` pass for the dashboard.
- `alembic check` reports no drift between the models and the migration.
- `pip-audit` reports no known vulnerabilities in the pinned Python dependencies; `npm audit --omit=dev` reports none for the dashboard.

## End-to-end checks against a running stack

Not part of pytest, because they need the API on port 8000 and the built dashboard on port 3000, with local users `admin`, `analyst` and `viewer` whose passwords are in `.secrets/dashboard-NAME.txt`:

```bash
python audit/e2e_auth_check.py               # 43 checks: redirects, cookies, CSRF, roles, sign-out, throttling
python audit/capture_screenshots.py          # desktop screenshots + overflow and console-error check
python audit/capture_screenshots.py --mobile # 390 x 844
```

Last run 2026-12-05: 43 of 43 checks passed three times in a row; 10 screens at each size with no horizontal overflow and no console errors.
