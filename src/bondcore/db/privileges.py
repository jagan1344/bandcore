"""Table privileges for the PostgreSQL runtime role.

The schema owner (migration role) runs Alembic; the API, CLI ingestion and seeding connect as a
separate runtime role that owns nothing. After every migration this module resets the runtime
role's privileges on every table and sequence in ``public`` to the minimum the application uses:

- ordinary tables: SELECT, INSERT, UPDATE (the application never deletes rows);
- ``audit_events``: SELECT, INSERT only, so the API cannot rewrite or erase its own audit trail;
- ``alembic_version``: SELECT only (readiness check reads the revision);
- ``user_sessions``: also DELETE, to purge expired sessions;
- sequences: USAGE, SELECT.

No TRUNCATE, REFERENCES, TRIGGER or DDL anywhere. A table added by a later migration is granted
the default above when that migration runs; one that needs something else is listed here.
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.engine import Connection, make_url

READ_ONLY = frozenset({"alembic_version"})
APPEND_ONLY = frozenset({"audit_events"})
DELETABLE = frozenset({"user_sessions"})


def table_privileges(table: str) -> str:
    if table in READ_ONLY:
        return "SELECT"
    if table in APPEND_ONLY:
        return "SELECT, INSERT"
    if table in DELETABLE:
        return "SELECT, INSERT, UPDATE, DELETE"
    return "SELECT, INSERT, UPDATE"


def runtime_role_for(runtime_url: str, migration_url: str | None) -> str | None:
    """Role to grant to, or None when runtime and migrations use the same login (nothing to separate)."""
    if not migration_url:
        return None
    rt, mg = make_url(runtime_url), make_url(migration_url)
    if not rt.get_backend_name().startswith("postgresql") or not rt.username or rt.username == mg.username:
        return None
    return rt.username


def apply_runtime_grants(conn: Connection, role: str) -> dict[str, str]:
    """Reset ``role``'s privileges on every table and sequence in ``public``. Returns table -> privileges."""
    if not conn.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": role}).scalar():
        raise RuntimeError(f"runtime database role {role!r} does not exist; run docker/postgres/roles.sql first")
    quote = conn.dialect.identifier_preparer.quote
    grantee = quote(role)
    conn.execute(text(f"GRANT USAGE ON SCHEMA public TO {grantee}"))
    granted: dict[str, str] = {}
    for table in conn.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1")).scalars():
        name = f"public.{quote(table)}"
        privs = table_privileges(table)
        conn.execute(text(f"REVOKE ALL ON TABLE {name} FROM {grantee}"))
        conn.execute(text(f"GRANT {privs} ON TABLE {name} TO {grantee}"))
        granted[table] = privs
    for seq in conn.execute(text("SELECT sequencename FROM pg_sequences WHERE schemaname = 'public' ORDER BY 1")).scalars():
        name = f"public.{quote(seq)}"
        conn.execute(text(f"REVOKE ALL ON SEQUENCE {name} FROM {grantee}"))
        conn.execute(text(f"GRANT USAGE, SELECT ON SEQUENCE {name} TO {grantee}"))
    return granted


def describe_current_role(conn: Connection) -> dict:
    """Privilege facts about the connected role, for the readiness check and status page."""
    if not conn.dialect.name.startswith("postgresql"):
        return {"dialect": conn.dialect.name}
    row = conn.execute(text(
        "SELECT current_user, r.rolsuper, r.rolcreaterole, r.rolcreatedb, r.rolbypassrls, "
        "has_schema_privilege('public', 'CREATE'), "
        "(SELECT d.datdba = r.oid FROM pg_database d WHERE d.datname = current_database()) "
        "FROM pg_roles r WHERE r.rolname = current_user")).one()
    return {"role": row[0], "superuser": row[1], "createrole": row[2], "createdb": row[3], "bypassrls": row[4],
            "can_create_in_schema": row[5], "owns_database": row[6],
            "least_privilege": not any(row[1:7])}
