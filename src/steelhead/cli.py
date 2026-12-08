"""Local maintenance CLI.

Global options must come before the subcommand:
    steelhead --home /path/to/home init
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .config import load_settings
from .db import connect, healthcheck, migrate
from .errors import SteelheadError
from .store import Store


def _json(data: object) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2, default=str)


def _print_json(data: object) -> None:
    print(_json(data))


def _open_store(args: argparse.Namespace) -> Store:
    settings = load_settings(args.home, db_override=args.db)
    return Store(settings.paths.database, busy_timeout_ms=settings.busy_timeout_ms)


def cmd_init(args: argparse.Namespace) -> int:
    settings = load_settings(args.home, db_override=args.db)
    store = Store(settings.paths.database, busy_timeout_ms=settings.busy_timeout_ms)
    try:
        report = store.health()
    finally:
        store.close()
    payload = {
        "home": str(settings.paths.home),
        "config": str(settings.paths.config),
        "database": str(settings.paths.database),
        "schema_version": report["schema_version"],
        "journal_mode": report["journal_mode"],
        "fts5": report["fts5"],
        "ok": report["ok"],
    }
    if args.json:
        _print_json(payload)
    else:
        print(f"home:       {payload['home']}")
        print(f"config:     {payload['config']}")
        print(f"database:   {payload['database']}")
        print(f"schema:     v{payload['schema_version']}")
        print(f"journal:    {payload['journal_mode']}")
        print(f"fts5:       {payload['fts5']}")
        print(f"status:     {'ok' if payload['ok'] else 'needs attention'}")
    return 0 if payload["ok"] else 1


def cmd_migrate(args: argparse.Namespace) -> int:
    settings = load_settings(args.home, db_override=args.db)
    conn = connect(settings.paths.database, busy_timeout_ms=settings.busy_timeout_ms)
    try:
        applied = migrate(conn)
        report = healthcheck(conn)
    finally:
        conn.close()
    payload = {
        "database": str(settings.paths.database),
        "applied": applied,
        "schema_version": report["schema_version"],
        "ok": report["ok"],
    }
    if args.json:
        _print_json(payload)
    else:
        if applied:
            print("applied migrations: " + ", ".join(str(version) for version in applied))
        else:
            print("database is up to date")
        print(f"schema version: {payload['schema_version']}")
    return 0 if payload["ok"] else 1


def cmd_doctor(args: argparse.Namespace) -> int:
    store = _open_store(args)
    try:
        report = store.health()
        report["counts"] = store.stats()
    finally:
        store.close()
    if args.json:
        _print_json(report)
    else:
        print(f"schema:      v{report['schema_version']}")
        print(f"sqlite:      {report['sqlite_version']}")
        print(f"journal:     {report['journal_mode']}")
        print(f"integrity:   {report['integrity']}")
        print(f"fts5:        {report['fts5']}")
        print(f"events:      {report['counts'].get('memory_events', 0)}")
        print(f"items:       {report['counts'].get('memory_items', 0)}")
        if report["errors"]:
            print("errors:")
            for error in report["errors"]:
                print(f"  - {error}")
        print(f"status:      {'ok' if report['ok'] else 'needs attention'}")
    return 0 if report["ok"] else 1


def cmd_info(args: argparse.Namespace) -> int:
    settings = load_settings(args.home, db_override=args.db)
    payload = {
        "version": __version__,
        "home": str(settings.paths.home),
        "config": str(settings.paths.config),
        "database": str(settings.paths.database),
        "timezone": settings.timezone,
        "fts_enabled": settings.fts_enabled,
        "core_review_delay_hours": settings.core_review_delay_hours,
    }
    _print_json(payload)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="steelhead", description="Steelhead local memory kernel")
    parser.add_argument("--home", help="Steelhead home directory (default: $STEELHEAD_HOME or ~/Steelhead)")
    parser.add_argument("--db", help="Override database path")
    parser.add_argument("--version", action="version", version=f"steelhead {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    init_parser = sub.add_parser("init", help="create directories, config and database")
    init_parser.add_argument("--json", action="store_true")
    init_parser.set_defaults(func=cmd_init)

    migrate_parser = sub.add_parser("migrate", help="apply pending SQLite migrations")
    migrate_parser.add_argument("--json", action="store_true")
    migrate_parser.set_defaults(func=cmd_migrate)

    doctor_parser = sub.add_parser("doctor", help="check schema, WAL, FTS5 and integrity")
    doctor_parser.add_argument("--json", action="store_true")
    doctor_parser.set_defaults(func=cmd_doctor)

    info_parser = sub.add_parser("info", help="show resolved paths and settings")
    info_parser.set_defaults(func=cmd_info)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except SteelheadError as exc:
        if getattr(args, "json", False):
            _print_json({"ok": False, "error": exc.as_dict()})
        else:
            print(f"error [{exc.code}]: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        if getattr(args, "json", False):
            _print_json({"ok": False, "error": {"code": "INTERNAL_ERROR", "message": str(exc)}})
        else:
            print(f"error [INTERNAL_ERROR]: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
