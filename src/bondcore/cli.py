"""BondCore command-line interface.

    bondcore migrate               apply database migrations
    bondcore seed                  load reference data + ingest archived RBI data + fit curves
    bondcore fetch-rbi --months N  retrieve RBI auction releases into data/raw/rbi (network)
    bondcore poll-rbi              daily update: RSS -> fetch new releases -> ingest
    bondcore create-user NAME ROLE create an API user and print its key once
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
    elif args.cmd == "serve":
        import uvicorn

        uvicorn.run("bondcore.api.app:app", host=args.host, port=args.port, workers=1)
    elif args.cmd == "report":
        _report()
    return 0


if __name__ == "__main__":
    sys.exit(main())
