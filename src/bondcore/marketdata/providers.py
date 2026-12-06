"""Reference definitions of market-data providers (seeded into the database).

Each entry states the access mode BondCore actually implements and a short,
factual summary of the access conditions that were reviewed. See
docs/MARKET_DATA_SOURCES.md for the full investigation notes.
"""

PROVIDERS = [
    {
        "code": "RBI",
        "name": "Reserve Bank of India - press releases (primary auction results)",
        "homepage": "https://www.rbi.org.in",
        "access_mode": "AUTOMATED",
        "publication_frequency": "Per auction: G-Sec weekly (Fri), T-Bills weekly (Wed). Not intraday.",
        "terms_url": "https://www.rbi.org.in/Scripts/Disclaimer.aspx",
        "terms_summary": (
            "RBI copyright policy: material may be reproduced accurately and without modification "
            "with appropriate acknowledgement of RBI as the source. BondCore stores the press-release "
            "URL and number with every value and throttles requests (>= 2 s apart)."
        ),
        "data_categories": ["HISTORICAL_OBSERVED"],
        "expected_max_age_hours": 8 * 24,
    },
    {
        "code": "CCIL",
        "name": "Clearing Corporation of India Ltd - ZCYC parameters / NDS-OM data",
        "homepage": "https://www.ccilindia.com",
        "access_mode": "MANUAL_IMPORT",
        "publication_frequency": "Daily (business days) for ZCYC parameters; NDS-OM market watch intraday on CCIL site",
        "terms_url": "https://www.ccilindia.com/documents/d/ccil/terms-of-use",
        "terms_summary": (
            "CCIL Terms of Use cl. 4.8 prohibit systematic or automated data collection (scraping, data "
            "mining, extraction); cl. 4.1 prohibits commercial use without written consent; cl. 5.2 forbids "
            "copying content not offered in downloadable form. BondCore therefore implements NO automated "
            "CCIL retrieval: a user may import files they downloaded themselves, for permitted use."
        ),
        "data_categories": ["BENCHMARK", "DAILY_CURVE"],
        "expected_max_age_hours": 3 * 24,
    },
    {
        "code": "FBIL",
        "name": "Financial Benchmarks India Ltd - G-Sec / T-Bill valuation benchmarks",
        "homepage": "https://www.fbil.org.in",
        "access_mode": "MANUAL_IMPORT",
        "publication_frequency": "Daily (business days)",
        "terms_url": "https://www.fbil.org.in",
        "terms_summary": (
            "No documented public API was found; the website is a single-page application backed by "
            "undocumented internal endpoints, which BondCore does not call. Some G-Sec valuation outputs "
            "appear to be subscription products. Licence terms for redistribution were not confirmed. "
            "Supported path: user-downloaded files imported manually with the source declared."
        ),
        "data_categories": ["BENCHMARK", "DAILY_CURVE"],
        "expected_max_age_hours": 3 * 24,
    },
    {
        "code": "BONDCORE_MODEL",
        "name": "BondCore model output (curves fitted to observed data)",
        "homepage": None,
        "access_mode": "AUTOMATED",
        "publication_frequency": "Recomputed after each ingestion of new observations",
        "terms_url": None,
        "terms_summary": "Model-derived values computed by BondCore. Not market data; always labelled MODEL_DERIVED.",
        "data_categories": ["MODEL_DERIVED"],
        "expected_max_age_hours": 8 * 24,
    },
    {
        "code": "INTRADAY",
        "name": "Authorised intraday provider (not configured)",
        "homepage": None,
        "access_mode": "UNCONFIGURED",
        "publication_frequency": "Depends on the licensed provider",
        "terms_url": None,
        "terms_summary": (
            "Connector interface implemented (polling REST adapter with health checks, retries, rate "
            "limiting, de-duplication and freshness monitoring). No credentials or subscription are "
            "configured, so no intraday data exists in this installation."
        ),
        "data_categories": ["INTRADAY"],
        "expected_max_age_hours": 1,
    },
    {
        "code": "MANUAL",
        "name": "Manual file import (user-declared source)",
        "homepage": None,
        "access_mode": "MANUAL_IMPORT",
        "publication_frequency": "On upload",
        "terms_url": None,
        "terms_summary": "Files uploaded by an analyst. The uploader declares the original source and data category.",
        "data_categories": ["HISTORICAL_OBSERVED", "BENCHMARK", "DAILY_CURVE", "SYNTHETIC"],
        "expected_max_age_hours": 8 * 24,
    },
]

PERMISSIONS = {
    "viewer": ["read"],
    "analyst": ["read", "price", "import", "fit_curve", "run_scenario"],
    "admin": ["read", "price", "import", "fit_curve", "run_scenario", "ingest", "manage_users", "read_audit",
              "verify_identifier"],
}
