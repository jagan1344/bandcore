# Known limitations

## Data

- No live or intraday data. The intraday connector is a tested framework that nothing in the running API starts, and it has no path that stores quotes in the database. No licensed provider or credentials are configured, so every price in the system is historical (RBI auction results) or model-derived. Connecting a feed needs a provider contract, which is the operator's decision.
- CCIL and FBIL data can only be imported manually from files the user downloaded, because their terms prohibit automated collection or were not confirmed. No CCIL or FBIL data is bundled.
- The file importer has no dedicated FBIL or CCIL layout mapping. FBIL's published file format and price basis have not been seen, so an FBIL file has to be rearranged into the generic `observations` layout first.
- T-Bills are keyed by maturity date only, so 35 of the 99 T-Bill rows hold auctions of two or three tenors that are separate securities with separate ISINs. `bondcore identifiers refresh-status` marks them `COMPOSITE`, and the database refuses an ISIN on them. Pricing is unaffected (same maturity, same cash flow). Splitting them by tenor is phase 3 of the identifier plan.
- Instrument matching in the importer is exact (case and spacing aside). "06.45 GS 2029" does not match "6.45% GS 2029", and no bond in the master has an ISIN until a person verifies one (the 20 dated securities have RBI-sourced ISIN claims waiting on the Identifier Review page; the importer uses only verified ISINs), so most external files will store unmatched rows until an identifier mapping exists.
- A wrong stored observation can't be corrected through an import: conflicting uploads are refused and reported. A correction needs an explicit, audited supersede action, which does not exist yet.
- Reserving `AUCTION_*` types is a guard in the importer only. Curve fitting and market valuation select auction observations by type without filtering by provider, so any future write path for those types would need the same guard or a provider filter in those queries.
- The importer's warning bands (yields 2% to 15%, price bands) come from one year of RBI auction data. They only mark rows WARNING and are configurable.
- Primary-auction cut-offs are the only observed prices. They cover the securities auctioned in the last year (119 securities), not the full outstanding G-Sec universe, and there are no secondary-market trades between auctions. A bond that was not auctioned recently has no observed price and can only be priced on the model curve.
- 18 auction rows have no published cut-off ("–" in RBI's release) and are rejected. 6 observations have no known settlement date because the matching notice is not in the archive window; they are kept but left out of curve fitting and the validation analytics.
- Issue dates and first-coupon dates are often absent from auction releases. For re-issued securities the schedule is generated backward from maturity, which is correct for regular G-Secs but would miss an irregular first coupon on an unseen original issue.
- The archive covers 2025-12-03 to 2026-12-02. Older history needs `bondcore fetch-rbi --months N`, which is rate-limited to one request per 2 s.

## Model

- The NSS curve is fitted to auction cut-offs only. Each curve reflects which securities happened to be auctioned in its 28-day window, so day-to-day curve changes partly reflect the auction mix rather than market moves.
- Out-of-sample error is 18.1 bp RMSE (G-Sec 22.1, T-Bill 14.3) with a worst case of 114 bp. That is fine for analytics but not for trading-grade fair values.
- The short end has a real hump in this period (91-day bills near 5.88%, 182-day near 6.52%). NSS with τ1 ≥ 0.25 y follows it only approximately.
- Two fits of the same data do not always give bit-identical NSS parameters: between two fresh seeds of the test database, 3 of 47 curves had parameters differing by up to 0.001, while their zero rates differed by under 0.01 bp. The tests compare curves by zero rate with a 0.1 bp tolerance.
- The elasticity estimate is weak: G-Sec E = 2.17 with a 95% interval of −0.32 to 4.66 and R² 0.03. Cut-off prices are set by demand (simultaneity bias), bid schedules are not public, and there is no instrument. The T-Bill estimate (about 152) is not meaningful.

## Engine

- The calendar knows only weekends. Without an official holiday list loaded, a payment date on a public holiday is not moved. Accrual uses unadjusted dates, so prices and accrued interest are unaffected; only reported payment dates can be off by a day.
- Floating-rate bonds, inflation-indexed bonds, callable bonds, STRIPS and state development loans with special features are not modelled.
- No ex-coupon (shut period) handling.
- Scalar pricing takes 0.2 to 1.3 ms per bond because contractual amounts use exact rational arithmetic. Large books should use the batch path.

## Platform

- The Docker images were not built on the development machine because its Docker engine was unavailable (checked again on 2026-12-05). The compose file validates and every step in the Dockerfiles was run directly on the host, but a container build has not been observed end to end. That includes the database init script that creates the two PostgreSQL roles and sign-in through the web container.
- Uploaded files are renamed into place with `os.replace`. On Windows the directory can't be fsynced, so the rename's durability after a power cut relies on the NTFS journal. `bondcore raw-files check` finds any resulting inconsistency.
- The rate limiter is per process. With several workers or instances the effective limit multiplies.
- The API saturates near 60 to 70 req/s per worker on the test machine because each valuation writes about 20 rows through the ORM.
- The walk-forward backtest takes about 20 s and is recomputed when data changes (in a background thread at start-up).
- Tests and benchmarks were run on Windows 11 only. The Linux code paths in the containers are standard, but untested here.
- Dashboard accounts are managed only from the CLI (`bondcore set-password`, `bondcore revoke-sessions`). There is no password change or reset in the dashboard, and no multi-factor authentication.
- Five failed sign-ins lock a username for up to 15 minutes, which a third party can trigger. The per-address sign-in limit relies on `X-Forwarded-For`, which a client can set unless a reverse proxy overwrites it.
- Session cookies are Secure. Browsers accept them on http://localhost; any other host name needs HTTPS.
- On 30E/360 bonds whose coupon periods are not 180 days (e.g. a 29 February maturity), BondCore pays the fixed half-coupon as in G-Sec practice; QuantLib pays coupon x day-count fraction, so the two differ by about 2e-5 in price on such bonds.
- On 30/360 US bonds settled on the 31st of a month, BondCore discounts the first cash flow over the direct 30/360 US day count from settlement to the next coupon. QuantLib uses the period length minus the accrued days, as the SIFMA formula does (DSC = E - A). Under 30/360 US those two can differ by one day, so prices differ by one day of discounting: up to 0.032 per 100 in a run of 2,000 random bonds (12 cases, all settled on the 31st). Accrued interest agrees. Indian G-Secs use 30E/360 and are not affected. `test_known_gap_30_360_us_settlement_on_the_31st` pins the difference.
