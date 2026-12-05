"""PostgreSQL least-privilege checks: the API's runtime role can read and write rows and nothing more.

The session fixture migrates the test database as the schema owner (BONDCORE_MIGRATION_DATABASE_URL)
and everything else in the integration suite runs as the runtime role (BONDCORE_DATABASE_URL), so a
missing grant would already fail the API tests. These tests check the other direction: privileged
operations are refused.
"""

from __future__ import annotations

import os

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import DBAPIError

from bondcore.db.privileges import table_privileges

INSUFFICIENT_PRIVILEGE = {"42501"}  # also the code for "must be owner" and "permission denied to create role"


@pytest.fixture(scope="module")
def roles(seeded_db):
    runtime = os.environ["BONDCORE_DATABASE_URL"]
    migration = os.environ.get("BONDCORE_MIGRATION_DATABASE_URL") or runtime
    if sa.make_url(runtime).username == sa.make_url(migration).username:
        pytest.skip("runtime and migration roles are the same login; set BONDCORE_MIGRATION_DATABASE_URL")
    rt, mg = sa.create_engine(runtime), sa.create_engine(migration)
    yield rt, mg
    rt.dispose()
    mg.dispose()


def _sqlstate(exc: DBAPIError) -> str | None:
    return getattr(exc.orig, "sqlstate", None)


def test_runtime_role_attributes(roles):
    rt, _ = roles
    with rt.connect() as c:
        row = c.execute(sa.text(
            "SELECT r.rolsuper, r.rolcreaterole, r.rolcreatedb, r.rolreplication, r.rolbypassrls, r.rolinherit, "
            "has_schema_privilege('public', 'CREATE'), has_database_privilege(current_database(), 'CREATE'), "
            "has_database_privilege(current_database(), 'TEMP'), "
            "(SELECT count(*) FROM pg_auth_members am WHERE am.member = r.oid) "
            "FROM pg_roles r WHERE r.rolname = current_user")).one()
    assert tuple(row) == (False, False, False, False, False, False, False, False, False, 0)


def test_runtime_role_owns_nothing(roles):
    rt, _ = roles
    with rt.connect() as c:
        owned = c.execute(sa.text(
            "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'public' AND pg_get_userbyid(c.relowner) = current_user")).scalar()
        db_owner = c.execute(sa.text("SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname = current_database()")).scalar()
        me = c.execute(sa.text("SELECT current_user")).scalar()
    assert owned == 0
    assert db_owner != me


def test_migration_role_is_not_superuser_and_owns_schema(roles):
    _, mg = roles
    with mg.connect() as c:
        sup, crole, cdb = c.execute(sa.text(
            "SELECT rolsuper, rolcreaterole, rolcreatedb FROM pg_roles WHERE rolname = current_user")).one()
        foreign = c.execute(sa.text(
            "SELECT count(*) FROM pg_tables WHERE schemaname = 'public' AND tableowner <> current_user")).scalar()
    assert (sup, crole, cdb) == (False, False, False)
    assert foreign == 0


def test_grants_match_policy(roles):
    rt, _ = roles
    with rt.connect() as c:
        tables = c.execute(sa.text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")).scalars().all()
        grants = dict(c.execute(sa.text(
            "SELECT table_name, string_agg(privilege_type, ', ' ORDER BY privilege_type) "
            "FROM information_schema.role_table_grants WHERE grantee = current_user AND table_schema = 'public' "
            "GROUP BY table_name")).all())
    assert tables, "no tables in the test database"
    for t in tables:
        expected = ", ".join(sorted(p.strip() for p in table_privileges(t).split(",")))
        assert grants.get(t) == expected, t


def test_runtime_role_row_access(roles):
    rt, _ = roles
    with rt.connect() as c:
        tx = c.begin()
        try:
            assert c.execute(sa.text("SELECT count(*) FROM market_observations")).scalar() > 0
            c.execute(sa.text("UPDATE bonds SET name = name WHERE id = (SELECT min(id) FROM bonds)"))
            c.execute(sa.text("INSERT INTO audit_events (ts, actor, action, outcome, details) "
                              "VALUES (now(), 'privilege-test', 'test.insert', 'SUCCESS', '{}')"))
            assert c.execute(sa.text("SELECT version_num FROM alembic_version")).scalar()
        finally:
            tx.rollback()


DENIED = [
    ("create table", "CREATE TABLE public.priv_probe (id int)"),
    ("create schema", "CREATE SCHEMA priv_probe"),
    ("create temp table", "CREATE TEMP TABLE priv_probe (id int)"),
    ("drop table", "DROP TABLE bonds"),
    ("alter table", "ALTER TABLE bonds ADD COLUMN priv_probe int"),
    ("create index", "CREATE INDEX priv_probe ON bonds (name)"),
    ("truncate", "TRUNCATE market_observations"),
    ("delete rows", "DELETE FROM market_observations WHERE id < 0"),
    ("update audit log", "UPDATE audit_events SET actor = 'x' WHERE id < 0"),
    ("delete audit log", "DELETE FROM audit_events WHERE id < 0"),
    ("change migration state", "UPDATE alembic_version SET version_num = version_num"),
    ("create role", "CREATE ROLE priv_probe"),
    ("become migrator", "SET ROLE bondcore_migrator"),
    ("read server files", "SELECT pg_read_file('postgresql.conf')"),
    ("run programs", "COPY (SELECT 1) TO PROGRAM 'echo x'"),
]


@pytest.mark.parametrize("label,sql", DENIED, ids=[d[0] for d in DENIED])
def test_runtime_role_denied(roles, label, sql):
    rt, _ = roles
    with rt.connect() as c:
        tx = c.begin()
        try:
            with pytest.raises(DBAPIError) as ei:
                c.execute(sa.text(sql))
        finally:
            tx.rollback()
    assert _sqlstate(ei.value) in INSUFFICIENT_PRIVILEGE, f"{label}: {_sqlstate(ei.value)} {type(ei.value.orig).__name__}"


NON_TRANSACTIONAL = [
    ("create database", "CREATE DATABASE priv_probe"),
    ("change server config", "ALTER SYSTEM SET work_mem = '64MB'"),
]


@pytest.mark.parametrize("label,sql", NON_TRANSACTIONAL, ids=[d[0] for d in NON_TRANSACTIONAL])
def test_runtime_role_denied_outside_transaction(roles, label, sql):
    rt, _ = roles
    with rt.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
        with pytest.raises(DBAPIError) as ei:
            c.execute(sa.text(sql))
    assert _sqlstate(ei.value) in INSUFFICIENT_PRIVILEGE, f"{label}: {_sqlstate(ei.value)}"


def test_runtime_role_cannot_grant(roles):
    """Without grant options PostgreSQL only warns, so check that nothing was granted."""
    rt, _ = roles
    with rt.connect() as c:
        tx = c.begin()
        try:
            c.execute(sa.text("GRANT DELETE ON bonds TO PUBLIC"))
            granted = c.execute(sa.text("SELECT has_table_privilege('public', 'bonds', 'DELETE')")).scalar()
            mine = c.execute(sa.text("SELECT has_table_privilege(current_user, 'bonds', 'DELETE')")).scalar()
        finally:
            tx.rollback()
    assert (granted, mine) == (False, False)


MIGRATION_OPS = [
    ("add column", lambda op: op.add_column("bonds", sa.Column("priv_probe", sa.Integer()))),
    ("alter column", lambda op: op.alter_column("users", "password_hash", nullable=False)),
    ("create table", lambda op: op.create_table("priv_probe", sa.Column("id", sa.Integer(), primary_key=True))),
    ("create index", lambda op: op.create_index("ix_priv_probe", "bonds", ["name"])),
    ("drop index", lambda op: op.drop_index("ix_user_sessions_user_id", table_name="user_sessions")),
    ("drop table", lambda op: op.drop_table("user_sessions")),
]


@pytest.mark.parametrize("label,run", MIGRATION_OPS, ids=[o[0] for o in MIGRATION_OPS])
def test_runtime_role_cannot_run_migration_operations(roles, label, run):
    """Alembic operations on a runtime-role connection are refused by PostgreSQL."""
    from alembic.operations import Operations
    from alembic.runtime.migration import MigrationContext

    rt, _ = roles
    with rt.connect() as c:
        tx = c.begin()
        try:
            with pytest.raises(DBAPIError) as ei:
                run(Operations(MigrationContext.configure(c)))
        finally:
            tx.rollback()
    assert _sqlstate(ei.value) in INSUFFICIENT_PRIVILEGE, f"{label}: {_sqlstate(ei.value)}"


def test_migration_role_can_migrate(roles):
    """The schema owner can run DDL (checked inside a rolled-back transaction)."""
    from alembic.operations import Operations
    from alembic.runtime.migration import MigrationContext

    _, mg = roles
    with mg.connect() as c:
        tx = c.begin()
        try:
            op = Operations(MigrationContext.configure(c))
            op.add_column("bonds", sa.Column("priv_probe", sa.Integer()))
            op.create_table("priv_probe", sa.Column("id", sa.Integer(), primary_key=True))
            assert c.execute(sa.text("SELECT count(*) FROM priv_probe")).scalar() == 0
        finally:
            tx.rollback()
    with mg.connect() as c:
        assert c.execute(sa.text("SELECT to_regclass('public.priv_probe')")).scalar() is None


def test_readiness_reports_least_privilege(client, roles):
    r = client.get("/api/health/ready")
    assert r.status_code == 200
    assert r.json()["least_privilege_role"] is True
