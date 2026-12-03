"""Integration fixtures: a separate PostgreSQL database (bondcore_test), migrated from
scratch and seeded from the archived RBI press releases (real data, copied to a temp
data directory so tests never write into the repository's data/ folder).

The test database URL is BONDCORE_TEST_DATABASE_URL, or BONDCORE_DATABASE_URL with the
database name replaced by ``bondcore_test``. Tests are skipped if it is unreachable.
"""

from __future__ import annotations

import os
import secrets
import shutil
from pathlib import Path

import pytest

from bondcore.config import PROJECT_ROOT, Settings

ADMIN_KEY = "bc_test_admin_" + secrets.token_urlsafe(24)  # generated per run; not a real credential
UI_KEY = "bc_test_ui_" + secrets.token_urlsafe(24)


def _test_url() -> str | None:
    if os.environ.get("BONDCORE_TEST_DATABASE_URL"):
        return os.environ["BONDCORE_TEST_DATABASE_URL"]
    try:
        base = Settings().database_url.get_secret_value()  # type: ignore[call-arg]
    except Exception:  # noqa: BLE001
        return None
    head, _, _db = base.rpartition("/")
    return f"{head}/bondcore_test"


def _reset_caches():
    from bondcore.config import get_settings
    from bondcore.db.session import get_engine, get_sessionmaker
    from bondcore.services import analytics

    get_settings.cache_clear()
    get_engine.cache_clear()
    get_sessionmaker.cache_clear()
    analytics.clear_cache()


@pytest.fixture(scope="session")
def seeded_db(tmp_path_factory):
    url = _test_url()
    if not url:
        pytest.skip("No database configured for integration tests")
    import sqlalchemy as sa

    try:
        with sa.create_engine(url).connect() as c:
            c.execute(sa.text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Test database unreachable: {type(exc).__name__}")

    data_dir = tmp_path_factory.mktemp("data")
    shutil.copytree(PROJECT_ROOT / "data" / "raw" / "rbi", data_dir / "raw" / "rbi")
    saved = {k: os.environ.get(k) for k in ("BONDCORE_DATABASE_URL", "BONDCORE_ADMIN_API_KEY", "BONDCORE_DATA_DIR",
                                            "BONDCORE_RATE_LIMIT_PER_MINUTE", "BONDCORE_RATE_LIMIT_BURST",
                                            "BONDCORE_WARM_ANALYTICS_CACHE", "BONDCORE_UI_API_KEY")}
    os.environ.update({"BONDCORE_DATABASE_URL": url, "BONDCORE_ADMIN_API_KEY": ADMIN_KEY, "BONDCORE_DATA_DIR": str(data_dir),
                       "BONDCORE_RATE_LIMIT_PER_MINUTE": "100000", "BONDCORE_RATE_LIMIT_BURST": "100000",
                       "BONDCORE_WARM_ANALYTICS_CACHE": "false",
                       "BONDCORE_UI_API_KEY": UI_KEY})
    _reset_caches()

    from alembic import command
    from alembic.config import Config

    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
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
def client(seeded_db):
    from fastapi.testclient import TestClient

    from bondcore.api.app import create_app

    with TestClient(create_app()) as c:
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


@pytest.fixture(scope="session")
def ui_key():
    return {"X-API-Key": UI_KEY}
