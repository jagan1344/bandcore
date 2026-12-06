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
    bondcore raw-files check       list stale upload staging files, stored uploads no row references and
                                   raw_documents rows whose file is missing; read-only unless
                                   --remove-unreferenced (never deletes a referenced file)
    bondcore identifiers check     read-only report on identifier mapping: bonds.isin without a verified
                                   claim, one ISIN claimed for several bonds, T-Bill rows holding several
                                   tenors that are not marked COMPOSITE, ... (exit 1 on any problem)
    bondcore identifiers refresh-status
                                   mark T-Bill rows that hold several tenors COMPOSITE and record the
                                   tenor of single-tenor rows; never writes an ISIN
    bondcore identifiers build-history
                                   record each security's auctions (new issue / re-issue as RBI worded it,
                                   notified amount, GoI notification) and every name RBI printed for it,
                                   from stored RBI data; never writes an ISIN or changes a bond
    bondcore identifiers import-rbi-outstanding FILE [--dry-run]
                                   store a saved copy of RBI's "List of Government of India Securities
                                   outstanding" page and write ISIN claims (CANDIDATE / CONFLICT / REJECTED)
                                   for dated bonds matched on coupon, maturity and type; never writes
                                   bonds.isin. --dry-run prints the decisions and stores nothing
    bondcore identifiers claims [--status S]
                                   list ISIN claims with the source-versus-bond comparison (read-only)
    bondcore identifiers verify --reviewer USER --note TEXT (--claim ID ... | --all-high-candidates)
                                   verify claims and copy each ISIN to its bond (all-or-nothing, audited);
                                   USER must be an active admin account. --no-issue-date keeps bonds'
                                   issue dates as they are
    bondcore identifiers reject --reviewer USER --note TEXT --claim ID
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


def _raw_files(remove: bool) -> int:
    from bondcore.config import get_settings
    from bondcore.db.session import session_scope
    from bondcore.services.manual_import import check_raw_files

    with session_scope() as db:
        res = check_raw_files(db, get_settings().data_dir, remove=remove)
    print(json.dumps(res, indent=2))
    problems = res["stale_staging"] or res["unreferenced"] or res["missing_files"]
    return 1 if problems and not remove else 0


def _review_cmd(args) -> int:
    from sqlalchemy import func, select

    from bondcore.db import models as m
    from bondcore.db.session import session_scope
    from bondcore.services import identifier_review as ir

    with session_scope() as db:
        if args.action == "claims":
            q = select(m.SecurityIdentifier).where(m.SecurityIdentifier.scheme == "ISIN")
            if args.status:
                q = q.where(m.SecurityIdentifier.status == args.status)
            items = [ir.claim_view(db, c) for c in db.scalars(q.order_by(m.SecurityIdentifier.id)).all()]
            print(json.dumps({"total": len(items), "items": items}, indent=2, ensure_ascii=False))
            return 0
        user = db.scalar(select(m.User).where(func.lower(m.User.username) == (args.reviewer or "").lower()))
        if user is None or not user.active or user.role != m.Role.ADMIN:
            print(f"--reviewer must name an active admin account (got {args.reviewer!r})", file=sys.stderr)
            return 2
        try:
            if args.action == "verify":
                ids = list(args.claim or [])
                if args.all_high_candidates:
                    # one claim per (bond, ISIN): when several documents carry the same pair, the newest is verified
                    newest: dict = {}
                    for c in db.scalars(select(m.SecurityIdentifier).where(
                            m.SecurityIdentifier.scheme == "ISIN", m.SecurityIdentifier.status == "CANDIDATE",
                            m.SecurityIdentifier.confidence == "HIGH").order_by(m.SecurityIdentifier.source_as_of,
                                                                                 m.SecurityIdentifier.id)):
                        newest[(c.bond_id, c.normalized_value)] = c.id
                    ids += [i for i in newest.values() if i not in ids]
                res = ir.verify_claims(db, ids, user.username, args.note, fill_issue_date=not args.no_issue_date,
                                       client_ip="cli")
            else:
                if not args.claim or len(args.claim) != 1:
                    print("reject needs exactly one --claim", file=sys.stderr)
                    return 2
                res = ir.reject_claim(db, args.claim[0], user.username, args.note, client_ip="cli")
        except ir.ReviewError as exc:
            db.rollback()
            print(json.dumps({"error": exc.code, "message": str(exc), "problems": exc.problems}, indent=2))
            return 1
    print(json.dumps(res, indent=2))
    return 0


def _identifiers(action: str, file: str | None = None, dry_run: bool = False) -> int:
    from bondcore.db.session import session_scope
    from bondcore.config import get_settings
    from bondcore.services.identifiers import build_issuance_history, check_identifiers, refresh_identity_status

    if action == "import-rbi-outstanding":
        from pathlib import Path

        from bondcore.db.session import get_sessionmaker
        from bondcore.services.identifier_import import SourceFormatError, import_outstanding_list

        if not file:
            print("import-rbi-outstanding needs FILE (a saved copy of the RBI page)", file=sys.stderr)
            return 2
        content = Path(file).read_bytes()
        db = get_sessionmaker()()
        try:
            res = import_outstanding_list(db, get_settings().data_dir, content, actor="cli", dry_run=dry_run)
            if dry_run:
                db.rollback()
            else:
                db.commit()
        except SourceFormatError as exc:
            db.rollback()
            print(json.dumps({"error": "source_format", "detail": str(exc)}))
            return 1
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()
        print(json.dumps(res, indent=2, default=str, ensure_ascii=False))
        return 0 if res["outcomes"].get("EXACT", 0) == res["bonds_considered"] else 1
    with session_scope() as db:
        if action == "build-history":
            res = build_issuance_history(db, get_settings().data_dir, actor="cli")
            print(json.dumps(res, indent=2, default=str))
            return 1 if res["conflicts"] or res["notices_missing"] else 0
        if action == "refresh-status":
            res = refresh_identity_status(db, actor="cli")
            print(json.dumps(res, indent=2))
            return 1 if res["blocked"] else 0
        res = check_identifiers(db)
    print(json.dumps(res, indent=2))
    return 0 if res["ok"] else 1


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
    rf = sub.add_parser("raw-files")
    rf.add_argument("action", choices=["check"])
    rf.add_argument("--remove-unreferenced", action="store_true",
                    help="delete stale staging files and stored uploads that no raw_documents row references")
    idf = sub.add_parser("identifiers")
    idf.add_argument("action", choices=["check", "refresh-status", "build-history", "import-rbi-outstanding",
                                              "claims", "verify", "reject"])
    idf.add_argument("file", nargs="?", help="import-rbi-outstanding: saved copy of the RBI page")
    idf.add_argument("--dry-run", action="store_true", help="import-rbi-outstanding: show decisions, store nothing")
    idf.add_argument("--status", choices=["CANDIDATE", "VERIFIED", "REJECTED", "SUPERSEDED", "CONFLICT"])
    idf.add_argument("--reviewer", help="verify/reject: an active admin username, recorded as the reviewer")
    idf.add_argument("--note", help="verify/reject: why (required, at least 5 characters)")
    idf.add_argument("--claim", type=int, action="append", help="verify/reject: claim id (repeatable)")
    idf.add_argument("--all-high-candidates", action="store_true", help="verify: every CANDIDATE ISIN claim with HIGH confidence")
    idf.add_argument("--no-issue-date", action="store_true", help="verify: do not fill missing issue dates from the source")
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
    elif args.cmd == "raw-files":
        return _raw_files(args.remove_unreferenced)
    elif args.cmd == "identifiers":
        if args.action in ("claims", "verify", "reject"):
            return _review_cmd(args)
        return _identifiers(args.action, args.file, args.dry_run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
