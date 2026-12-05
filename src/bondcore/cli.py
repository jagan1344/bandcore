"""BondCore command-line interface.

    bondcore migrate               apply database migrations
    bondcore seed                  load reference data + ingest archived RBI data + fit curves
    bondcore fetch-rbi --months N  retrieve RBI auction releases into data/raw/rbi (network)
    bondcore poll-rbi              daily update: RSS -> fetch new releases -> ingest
    bondcore create-user NAME ROLE create an API user and print its key once
    bondcore set-password NAME     set (or with --role, create) a dashboard sign-in; password from a
                                   prompt, --password-stdin, or --generate-to FILE (written, not printed)
    bondcore revoke-sessions NAME  sign a user out everywhere
    bondcore serve                 run the API (uvicorn)
    bondcore report                print validation / accuracy summary
    bondcore demo                  one-command run on the bundled sample data (no database server needed)
"""

from __future__ import annotations

import argparse
import json
import secrets
import sys


def _migrate():
    from alembic import command
    from alembic.config import Config

    from bondcore.config import PROJECT_ROOT

    cfg = Config(str(PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
    command.upgrade(cfg, "head")


def _seed():
    from bondcore.config import get_settings
    from bondcore.db.session import session_scope
    from bondcore.marketdata.pipeline import ensure_reference_data, ingest_rbi_archive
    from bondcore.services.curves import rebuild_model_curves

    s = get_settings()
    with session_scope() as db:
        ensure_reference_data(db)
        job = ingest_rbi_archive(db, s.data_dir, "seed")
        print(json.dumps({"job": job.id, "documents": job.documents_fetched, "parsed": job.records_parsed,
                          "inserted": job.records_inserted, "duplicates": job.duplicates, "rejected": job.rejected,
                          **job.parameters}, default=str))
    with session_scope() as db:
        curves = rebuild_model_curves(db)
        print(json.dumps({"curves_fitted": len(curves)}))


def _poll():
    from bondcore.config import get_settings
    from bondcore.db.session import session_scope
    from bondcore.marketdata import rbi_fetch
    from bondcore.marketdata.http import ProviderUnavailable
    from bondcore.marketdata.pipeline import ingest_rbi_archive, record_provider_health
    from bondcore.services.curves import rebuild_model_curves

    try:
        stats = rbi_fetch.poll_rss()
    except ProviderUnavailable as exc:
        with session_scope() as db:
            record_provider_health(db, "RBI", "DOWN", None, str(exc))
        print(json.dumps({"status": "provider_unavailable", "error": str(exc)}))
        return 2
    with session_scope() as db:
        record_provider_health(db, "RBI", "UP" if not stats["errors"] else "DEGRADED", None, f"rss poll: {stats['fetched']} new")
        job = ingest_rbi_archive(db, get_settings().data_dir, "poll")
        if job.records_inserted:
            rebuild_model_curves(db)
        print(json.dumps({"fetched": stats["fetched"], "inserted": job.records_inserted, "duplicates": job.duplicates}))
    return 0


def _create_user(name: str, role: str):
    from bondcore.api.security import hash_key
    from bondcore.db import models as m
    from bondcore.db.session import session_scope

    key = f"bc_{role}_" + secrets.token_urlsafe(32)
    with session_scope() as db:
        db.add(m.User(username=name, role=m.Role(role), api_key_hash=hash_key(key)))
        db.add(m.AuditEvent(actor="cli", action="user.create", entity_type="user", entity_id=name, details={"role": role}))
    print(key)


def _read_new_password(args) -> str:
    if args.generate_to:
        import os

        pw = secrets.token_urlsafe(18)
        path = os.path.abspath(args.generate_to)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(pw + "\n")
        print(f"password written to {path} (not printed)", file=sys.stderr)
        return pw
    if args.password_stdin:
        return sys.stdin.readline().rstrip("\r\n")
    import getpass

    pw = getpass.getpass("New password: ")
    if pw != getpass.getpass("Repeat: "):
        raise SystemExit("passwords do not match")
    return pw


def _set_password(args) -> int:
    from bondcore.db import models as m
    from bondcore.db.session import session_scope
    from bondcore.services import auth as svc

    with session_scope() as db:
        user = svc.find_login_user(db, args.name)
        if user is None and not args.role:
            raise SystemExit(f"no user {args.name!r}; pass --role to create one")
        try:
            pw_hash = svc.hash_password(_read_new_password(args))
        except ValueError as exc:
            raise SystemExit(str(exc)) from None
        created = user is None
        if created:
            user = m.User(username=args.name, role=m.Role(args.role), password_hash=pw_hash, active=True)
            db.add(user)
        else:
            user.password_hash = pw_hash
            if args.role:
                user.role = m.Role(args.role)
            db.flush()
            svc.revoke_user_sessions(db, user)
        db.add(m.AuditEvent(actor="cli", action="user.create" if created else "user.set_password", entity_type="user",
                            entity_id=args.name[:60], details={"role": user.role.value}))
    print(json.dumps({"user": args.name, "created": created}))
    return 0


def _revoke_sessions(name: str) -> int:
    from bondcore.db import models as m
    from bondcore.db.session import session_scope
    from bondcore.services import auth as svc

    with session_scope() as db:
        user = svc.find_login_user(db, name)
        if user is None:
            raise SystemExit(f"no user {name!r}")
        n = svc.revoke_user_sessions(db, user)
        db.add(m.AuditEvent(actor="cli", action="auth.revoke_sessions", entity_type="user", entity_id=name[:60],
                            details={"revoked": n}))
    print(json.dumps({"user": name, "sessions_revoked": n}))
    return 0


def _report():
    from bondcore.db.session import session_scope
    from bondcore.services import analytics as an

    with session_scope() as db:
        conv = an.convention_reproduction(db)
        oos = an.out_of_sample_backtest(db)
        el = an.elasticity_from_backtest(oos)
    print(json.dumps({"convention": {"overall": conv["overall"], "by_type": conv["by_type"], "failures": conv["failures"]},
                      "out_of_sample": {"overall": oos["overall"], "by_type": oos["by_type"], "by_bucket": oos["by_bucket"],
                                        "histogram_bp": oos["histogram_bp"], "skipped": len(oos["skipped"])},
                      "elasticity": {k: {kk: vv for kk, vv in v.items() if kk != "points"} for k, v in el["estimates"].items()}},
                     indent=2, default=str))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="bondcore", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate")
    sub.add_parser("seed")
    f = sub.add_parser("fetch-rbi")
    f.add_argument("--months", type=int, default=1)
    sub.add_parser("poll-rbi")
    u = sub.add_parser("create-user")
    u.add_argument("name")
    u.add_argument("role", choices=["viewer", "analyst", "admin"])
    sp = sub.add_parser("set-password")
    sp.add_argument("name")
    sp.add_argument("--role", choices=["viewer", "analyst", "admin"], help="create the user with this role, or change it")
    src = sp.add_mutually_exclusive_group()
    src.add_argument("--password-stdin", action="store_true", help="read the password from the first line of stdin")
    src.add_argument("--generate-to", metavar="FILE", help="generate a random password and write it to FILE")
    rv = sub.add_parser("revoke-sessions")
    rv.add_argument("name")
    sv = sub.add_parser("serve")
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--port", type=int, default=8000)
    sub.add_parser("report")
    dm = sub.add_parser("demo")
    dm.add_argument("--out", default=None, help="output directory for demo_report.json (default: out/)")
    args = ap.parse_args(argv)
    if args.cmd == "demo":
        from bondcore.demo import main as demo_main

        return demo_main(args.out)

    from bondcore.logging_setup import configure_logging

    configure_logging(json=False)
    if args.cmd == "migrate":
        _migrate()
    elif args.cmd == "seed":
        _seed()
    elif args.cmd == "fetch-rbi":
        from bondcore.marketdata.rbi_fetch import backfill

        print(json.dumps(backfill(args.months), indent=2))
    elif args.cmd == "poll-rbi":
        return _poll()
    elif args.cmd == "create-user":
        _create_user(args.name, args.role)
    elif args.cmd == "set-password":
        return _set_password(args)
    elif args.cmd == "revoke-sessions":
        return _revoke_sessions(args.name)
    elif args.cmd == "serve":
        import uvicorn

        uvicorn.run("bondcore.api.app:app", host=args.host, port=args.port, workers=1)
    elif args.cmd == "report":
        _report()
    return 0


if __name__ == "__main__":
    sys.exit(main())
