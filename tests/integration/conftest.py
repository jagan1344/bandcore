"""Integration fixtures: a separate PostgreSQL database (bondcore_test), migrated from
scratch and seeded from the archived RBI press releases (real data, copied to a temp
data directory so tests never write into the repository's data/ folder).

The test database URLs are BONDCORE_TEST_DATABASE_URL (runtime role) and
BONDCORE_TEST_MIGRATION_DATABASE_URL (schema owner), or the configured URLs with the database
name replaced by ``bondcore_test``. Migrations run as the schema owner and everything else as
the runtime role, as in production. Tests are skipped if the database is unreachable.
"""

from __future__ import annotations

import os
import secrets
import shutil
from pathlib import Path

import pytest

from bondcore.config import PROJECT_ROOT, Settings

ADMIN_KEY = "bc_test_admin_" + secrets.token_urlsafe(24)  # generated per run; not a real credential
VIEWER_KEY = "bc_test_viewer_" + secrets.token_urlsafe(24)


def _rename_db(url: str) -> str:
    head, _, _db = url.rpartition("/")
    return f"{head}/bondcore_test"


def _test_urls() -> tuple[str, str] | None:
    """(runtime URL, migration URL) for the test database.

    BONDCORE_TEST_DATABASE_URL / BONDCORE_TEST_MIGRATION_DATABASE_URL, or the configured URLs with
    the database renamed to ``bondcore_test``. Without a migration URL both are the same login.
    """
    try:
        s = Settings()  # type: ignore[call-arg]
        base = s.database_url.get_secret_value()
        mig = s.migration_database_url.get_secret_value() if s.migration_database_url else None
    except Exception:  # noqa: BLE001
        base = mig = None
    runtime = os.environ.get("BONDCORE_TEST_DATABASE_URL") or (_rename_db(base) if base else None)
    if not runtime:
        return None
    migration = os.environ.get("BONDCORE_TEST_MIGRATION_DATABASE_URL") or (_rename_db(mig) if mig else runtime)
    return runtime, migration


def _reset_caches():
    from bondcore.config import get_settings
    from bondcore.db.session import get_engine, get_sessionmaker
    from bondcore.services import analytics

    get_settings.cache_clear()
    get_engine.cache_clear()
    get_sessionmaker.cache_clear()
    analytics.clear_cache()


def _drop_password_users(migration_url: str) -> None:
    import sqlalchemy as sa

    eng = sa.create_engine(migration_url)
    with eng.begin() as c:
        if c.execute(sa.text("SELECT to_regclass('public.users') IS NOT NULL")).scalar():
            c.execute(sa.text("DELETE FROM users WHERE api_key_hash IS NULL"))
        # the identifier-mapping downgrade refuses while claims or reviews exist (they are evidence in production)
        for table in ("identifier_reviews", "security_issuance_events", "security_identifiers"):
            if c.execute(sa.text(f"SELECT to_regclass('public.{table}') IS NOT NULL")).scalar():
                if table == "security_identifiers":  # superseded claims reference their successors
                    c.execute(sa.text("DELETE FROM security_identifiers WHERE superseded_by_id IS NOT NULL"))
                c.execute(sa.text(f"DELETE FROM {table}"))
    eng.dispose()


@pytest.fixture(scope="session")
def seeded_db(tmp_path_factory):
    urls = _test_urls()
    if not urls:
        pytest.skip("No database configured for integration tests")
    url, migration_url = urls
    import sqlalchemy as sa

    try:
        with sa.create_engine(url).connect() as c:
            c.execute(sa.text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Test database unreachable: {type(exc).__name__}")

    data_dir = tmp_path_factory.mktemp("data")
    shutil.copytree(PROJECT_ROOT / "data" / "raw" / "rbi", data_dir / "raw" / "rbi")
    saved = {k: os.environ.get(k) for k in ("BONDCORE_DATABASE_URL", "BONDCORE_MIGRATION_DATABASE_URL", "BONDCORE_ADMIN_API_KEY", "BONDCORE_DATA_DIR",
                                            "BONDCORE_RATE_LIMIT_PER_MINUTE", "BONDCORE_RATE_LIMIT_BURST",
                                            "BONDCORE_WARM_ANALYTICS_CACHE", "BONDCORE_ALLOW_ANONYMOUS_READ",
                                            "BONDCORE_LOGIN_MAX_FAILURES_PER_IP")}
    os.environ.update({"BONDCORE_DATABASE_URL": url, "BONDCORE_MIGRATION_DATABASE_URL": migration_url, "BONDCORE_ADMIN_API_KEY": ADMIN_KEY, "BONDCORE_DATA_DIR": str(data_dir),
                       "BONDCORE_RATE_LIMIT_PER_MINUTE": "100000", "BONDCORE_RATE_LIMIT_BURST": "100000",
                       "BONDCORE_WARM_ANALYTICS_CACHE": "false",
                       # production default: no anonymous access
                       "BONDCORE_ALLOW_ANONYMOUS_READ": "false",
                       # every TestClient request comes from "testclient"; per-IP throttling is tested with its own addresses
                       "BONDCORE_LOGIN_MAX_FAILURES_PER_IP": "1000"})
    _reset_caches()

    from alembic import command
    from alembic.config import Config

    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
    _drop_password_users(migration_url)  # the sign-in downgrade refuses while they exist
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")

    from bondcore.db.session import session_scope
    from bondcore.marketdata.pipeline import ensure_reference_data, ingest_rbi_archive
    from bondcore.services.curves import rebuild_model_curves

    with session_scope() as db:
        ensure_reference_data(db)
        job = ingest_rbi_archive(db, data_dir, "test")
        stats = {"inserted": job.records_inserted, "documents": job.documents_fetched, "rejected": job.rejected}
    with session_scope() as db:
        stats["curves"] = len(rebuild_model_curves(db))
    from bondcore.api.security import hash_key
    from bondcore.db import models as m

    with session_scope() as db:
        db.add(m.User(username="test-viewer", role=m.Role("viewer"), api_key_hash=hash_key(VIEWER_KEY)))
    # never return the URL: pytest prints fixture values on failure and it contains the password
    yield {"data_dir": data_dir, "seed": stats}

    from bondcore.db.session import get_engine

    get_engine().dispose()
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    _reset_caches()


@pytest.fixture(scope="session")
def app(seeded_db):
    from bondcore.api.app import create_app

    return create_app()


@pytest.fixture(scope="session")
def client(app):
    """Authenticated as a viewer API user unless a test sends its own credentials."""
    from fastapi.testclient import TestClient

    with TestClient(app, headers={"X-API-Key": VIEWER_KEY}) as c:
        yield c


@pytest.fixture(scope="session")
def anon(app):
    """No credentials at all."""
    from fastapi.testclient import TestClient

    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="session")
def admin():
    return {"X-API-Key": ADMIN_KEY}


@pytest.fixture(scope="session")
def analyst(seeded_db):
    from bondcore.api.security import hash_key
    from bondcore.db import models as m
    from bondcore.db.session import session_scope

    key = "bc_test_analyst_" + secrets.token_urlsafe(24)
    with session_scope() as db:
        db.add(m.User(username="test-analyst", role=m.Role("analyst"), api_key_hash=hash_key(key)))
    return {"X-API-Key": key}


def pytest_collection_modifyitems(items):
    here = Path(__file__).parent
    for it in items:
        if here in Path(it.fspath).parents:
            it.add_marker(pytest.mark.db)


PASSWORDS: dict[str, str] = {}


@pytest.fixture(scope="session")
def dashboard_users(seeded_db):
    """Password users for sign-in tests (random passwords, never printed)."""
    from bondcore.db import models as m
    from bondcore.db.session import session_scope
    from bondcore.services.auth import hash_password

    with session_scope() as db:
        for name, role in (("dash-admin", "admin"), ("dash-analyst", "analyst"), ("dash-viewer", "viewer"),
                           ("dash-disabled", "analyst")):
            PASSWORDS[name] = secrets.token_urlsafe(18)
            db.add(m.User(username=name, role=m.Role(role), password_hash=hash_password(PASSWORDS[name]),
                          active=name != "dash-disabled"))
    return PASSWORDS
