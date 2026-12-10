"""Local maintenance and inspection CLI.

Global options must come before the subcommand:
    steelhead --home /path/to/home init
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from . import __version__
from .backup import create_backup, generate_key, prune_backups, restore_backup
from .config import load_settings
from .db import connect, healthcheck, migrate
from .diary import parse_diary_file
from .errors import RemoteBackupFailed, SteelheadError
from .models import EventType
from .oss_backup import check_remote, prune_remote, upload_backup
from .service import MemoryService
from .snapshot import build_profile_snapshot
from .vector import VectorIndex
from .store import Store
from .timeutil import UTC, format_rfc3339, resolve_time_expression


def _json(data: object) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2, default=str)


def _print_json(data: object) -> None:
    print(_json(data))


def _open_store(args: argparse.Namespace) -> Store:
    settings = load_settings(args.home, db_override=args.db)
    return Store(
        settings.paths.database,
        busy_timeout_ms=settings.busy_timeout_ms,
        timezone=settings.timezone,
        fts_enabled=settings.fts_enabled,
        review_delay_hours=settings.core_review_delay_hours,
        fts_dict_path=settings.fts_dict_path,
    )


def _print_item(item: dict, *, full: bool = False) -> None:
    print(f"{item['item_id']}  [{item['status']}]  {item['category']}/{item['kind']}")
    if full:
        print(f"  scope: {item['scope']}")
        print(f"  version_root: {item['version_root_id']}")
        print(f"  supersedes: {item.get('supersedes_id')}")
        print(f"  fidelity: {item['fidelity']}")
        print(f"  recorded: {item['recorded_at']}")
        if item.get("occurred_at"):
            print(f"  occurred: {item['occurred_at']}")
        if item.get("canonical_key"):
            print(f"  key: {item['canonical_key']}")
    print(f"  {item.get('content') or ''}")


def _parse_tags(value: str | None) -> list[str]:
    if not value:
        return []
    return [part.strip() for part in value.split(",") if part.strip()]


def _scope_list(args: argparse.Namespace) -> list[str]:
    return list(dict.fromkeys(getattr(args, "scope", None) or ["core", "chat", "work", "diary"]))


def _parse_time_ms(value: str | None, settings) -> int | None:
    if not value:
        return None
    tz = ZoneInfo(settings.timezone)
    resolved = resolve_time_expression(value, now=datetime.now(tz=UTC), tz=tz)
    if resolved is None or resolved.occurred_ms is None:
        raise SteelheadError(f"cannot parse time expression: {value!r}", code="VALIDATION_ERROR")
    return resolved.occurred_ms


def _parse_end_time_ms(value: str | None, settings) -> int | None:
    if not value:
        return None
    tz = ZoneInfo(settings.timezone)
    resolved = resolve_time_expression(value, now=datetime.now(tz=UTC), tz=tz)
    if resolved is None or resolved.occurred_ms is None:
        raise SteelheadError(f"cannot parse time expression: {value!r}", code="VALIDATION_ERROR")
    return resolved.occurred_end_ms or resolved.occurred_ms


def cmd_init(args: argparse.Namespace) -> int:
    settings = load_settings(args.home, db_override=args.db)
    store = _open_store(args)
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
        report = store.doctor()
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
        for issue in report.get("issues", []):
            print(f"issue:       [{issue['code']}] {issue['detail']}")
        for error in report.get("errors", []):
            print(f"error:       {error}")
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


def cmd_remember(args: argparse.Namespace) -> int:
    store = _open_store(args)
    try:
        result = store.create(
            scope=args.scope,
            category=args.category,
            kind=args.kind,
            text=args.text,
            source={"client": "cli", "conversation_id": None},
            tags=_parse_tags(args.tags),
            project=args.project,
            occurred_at=args.occurred_at,
            time_precision=args.time_precision,
            importance=args.importance,
            pinned=args.pinned,
            canonical_key=args.key,
            user_confirmed=args.confirmed,
            confirmation_message_id=args.confirmation_message_id,
        )
    finally:
        store.close()
    payload = {"ok": True, "event_seq": result.seq, "event_id": result.event_id, "item_id": result.item_id}
    _print_json(payload) if args.json else print(f"created {result.item_id}")
    return 0


def cmd_update(args: argparse.Namespace) -> int:
    patch: dict = {}
    if args.patch_json:
        try:
            patch.update(json.loads(args.patch_json))
        except json.JSONDecodeError as exc:
            raise SteelheadError(f"invalid patch JSON: {exc}", code="VALIDATION_ERROR") from exc
    if args.text is not None:
        patch["text"] = args.text
    if args.key is not None:
        patch["canonical_key"] = args.key
    if args.tags is not None:
        patch["tags"] = _parse_tags(args.tags)
    if args.importance is not None:
        patch["importance"] = args.importance
    if args.project is not None:
        patch["project"] = args.project
    if not patch:
        raise SteelheadError("update requires --text, --key, --tags, --importance or --patch-json", code="VALIDATION_ERROR")
    store = _open_store(args)
    try:
        result = store.update(
            args.id,
            patch,
            expected_version=args.expected_version,
            source={"client": "cli"},
            user_confirmed=args.confirmed,
            confirmation_message_id=args.confirmation_message_id,
        )
    finally:
        store.close()
    payload = {"ok": True, "event_seq": result.seq, "event_id": result.event_id, "item_id": result.item_id}
    _print_json(payload) if args.json else print(f"updated {result.item_id}")
    return 0


def cmd_search(args: argparse.Namespace) -> int:
    store = _open_store(args)
    try:
        items = store.search(
            args.query,
            scopes=_scope_list(args),
            category=args.category,
            project=args.project,
            include_archived=args.include_archived,
            limit=args.limit,
        )
    finally:
        store.close()
    if args.json:
        _print_json({"items": items})
    else:
        if not items:
            print("no matches")
        for item in items:
            _print_item(item)
    return 0


def cmd_timeline(args: argparse.Namespace) -> int:
    settings = load_settings(args.home, db_override=args.db)
    store = _open_store(args)
    try:
        items = store.timeline(
            scopes=_scope_list(args),
            start_ms=_parse_time_ms(args.start, settings),
            end_ms=_parse_end_time_ms(args.end, settings),
            category=args.category,
            project=args.project,
            include_archived=args.include_archived,
            limit=args.limit,
        )
    finally:
        store.close()
    if args.json:
        _print_json({"items": items})
    else:
        if not items:
            print("timeline is empty")
        for item in items:
            _print_item(item)
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    store = _open_store(args)
    try:
        if args.history:
            data = {"items": store.history(args.id, raw=args.raw)}
        else:
            data = {"item": store.get_item(args.id, raw=args.raw)}
    finally:
        store.close()
    if args.json:
        _print_json(data)
    elif args.history:
        for item in data["items"]:
            _print_item(item, full=True)
    else:
        _print_item(data["item"], full=True)
    return 0


def cmd_review(args: argparse.Namespace) -> int:
    settings = load_settings(args.home, db_override=args.db)
    store = _open_store(args)
    try:
        result = store.review(args.id, approve=args.approve, reviewer=args.reviewer, reason=args.reason)
        build_profile_snapshot(store, settings)
    finally:
        store.close()
    payload = {"ok": True, "event_seq": result.seq, "event_id": result.event_id, "item_id": result.item_id}
    _print_json(payload) if args.json else print(f"reviewed {args.id}: {'approved' if args.approve else 'rejected'}")
    return 0


def cmd_restore(args: argparse.Namespace) -> int:
    store = _open_store(args)
    try:
        result = store.restore(args.id, reason=args.reason)
    finally:
        store.close()
    payload = {"ok": True, "event_seq": result.seq, "event_id": result.event_id, "item_id": result.item_id}
    _print_json(payload) if args.json else print(f"restored {args.id}")
    return 0


def cmd_forget(args: argparse.Namespace) -> int:
    settings = load_settings(args.home, db_override=args.db)
    store = _open_store(args)
    try:
        result = store.forget(args.id, granularity=args.granularity, reason=args.reason)
        build_profile_snapshot(store, settings)
    finally:
        store.close()
    payload = {"ok": True, "event_seq": result.seq, "event_id": result.event_id, "item_id": result.item_id}
    _print_json(payload) if args.json else print(f"forgot {args.id} ({args.granularity})")
    return 0


def cmd_purge(args: argparse.Namespace) -> int:
    if not args.yes:
        raise SteelheadError("purge is destructive; pass --yes after running forget", code="VALIDATION_ERROR")
    store = _open_store(args)
    try:
        result = store.purge(args.id, reason=args.reason)
    finally:
        store.close()
    warning = (
        "purge only cleaned Steelhead-managed copies. Delete Git, cloud-drive, "
        "offline and external backups that may still contain the original text."
    )
    payload = {
        "ok": True,
        "event_seq": result.seq,
        "event_id": result.event_id,
        "item_id": result.item_id,
        "backup_warning": warning,
    }
    if args.json:
        _print_json(payload)
    else:
        print(f"purged {args.id}")
        print(f"warning: {warning}")
    return 0


def cmd_pending(args: argparse.Namespace) -> int:
    store = _open_store(args)
    try:
        items = store.pending_reviews()
    finally:
        store.close()
    if args.json:
        _print_json({"items": items})
    else:
        if not items:
            print("no pending reviews")
        for item in items:
            _print_item(item, full=True)
    return 0


def cmd_rebuild(args: argparse.Namespace) -> int:
    store = _open_store(args)
    try:
        stats = store.rebuild()
    finally:
        store.close()
    _print_json({"ok": True, **stats}) if args.json else print("rebuilt: " + ", ".join(f"{k}={v}" for k, v in stats.items()))
    return 0


def cmd_index_rebuild(args: argparse.Namespace) -> int:
    settings = load_settings(args.home, db_override=args.db)
    store = _open_store(args)
    try:
        if args.vector:
            index = VectorIndex(store, settings)
            payload = {"ok": True, "vectors": index.rebuild()}
        elif args.fts_only:
            count = store.rebuild_fts()
            payload = {"ok": True, "fts": count}
        else:
            payload = {"ok": True, **store.rebuild()}
    finally:
        store.close()
    _print_json(payload) if args.json else print(_json(payload))
    return 0


def cmd_backup(args: argparse.Namespace) -> int:
    settings = load_settings(args.home, db_override=args.db)

    if args.check_remote:
        remote = check_remote(settings)
        payload = {"ok": True, "remote": remote}
        if args.json:
            _print_json(payload)
        else:
            print(
                "remote backup: "
                f"{remote['bucket']}/{remote['prefix']} "
                f"region={remote['region']} objects={remote['objects']}"
            )
        return 0

    encrypt = settings.backup_encrypt and not args.no_encrypt
    if settings.backup_remote_enabled and not args.no_upload and not encrypt:
        raise RemoteBackupFailed(
            "remote backup requires encryption; use --no-upload or enable backup encryption"
        )

    suffix = ".sqlite.enc" if encrypt else ".sqlite"
    destination = Path(args.to) if args.to else settings.paths.backups / f"steelhead-{datetime.now().strftime('%Y-%m-%d-%H%M%S')}{suffix}"
    if encrypt and not destination.name.endswith(".enc"):
        destination = destination.with_name(destination.name + ".enc")
    store = _open_store(args)
    try:
        path = create_backup(store, destination, key_path=settings.backup_key_path if encrypt else None)
    finally:
        store.close()
    removed = []
    if destination.parent.resolve() == settings.paths.backups.resolve():
        removed = [str(path) for path in prune_backups(settings.paths.backups, settings.backup_retain)]

    remote = None
    if settings.backup_remote_enabled and not args.no_upload:
        try:
            remote = upload_backup(settings, path)
            remote_pruned = prune_remote(settings)
            remote["pruned"] = remote_pruned["deleted"]
            if remote_pruned["errors"]:
                remote["prune_errors"] = remote_pruned["errors"]
        except SteelheadError as exc:
            raise SteelheadError(
                f"{exc}; local backup kept at {path}",
                code=exc.code,
                details={**exc.details, "local_backup": str(path)},
            ) from exc

    payload = {"ok": True, "backup": str(path), "encrypted": encrypt, "pruned": removed, "remote": remote}
    if args.json:
        _print_json(payload)
    else:
        print(f"backup written: {path}")
        if remote:
            print(f"remote backup: {remote['bucket']}/{remote['key']}")
            if remote.get("pruned"):
                print("remote pruned: " + ", ".join(remote["pruned"]))
            if remote.get("prune_errors"):
                print("remote prune warnings: " + str(len(remote["prune_errors"])))
    return 0


def cmd_backup_keygen(args: argparse.Namespace) -> int:
    settings = load_settings(args.home, db_override=args.db)
    path = generate_key(settings.backup_key_path, force=args.force)
    _print_json({"ok": True, "key": str(path)}) if args.json else print(f"backup key written: {path}")
    return 0


def cmd_backup_restore(args: argparse.Namespace) -> int:
    settings = load_settings(args.home, db_override=args.db)
    destination = Path(args.to) if args.to else settings.paths.database
    key_path = Path(args.key) if args.key else (settings.backup_key_path if args.from_file.endswith(".enc") else None)
    path = restore_backup(args.from_file, destination, key_path=key_path, yes=args.yes)
    _print_json({"ok": True, "restored": str(path)}) if args.json else print(f"restored: {path}")
    return 0


def cmd_export(args: argparse.Namespace) -> int:
    settings = load_settings(args.home, db_override=args.db)
    destination = Path(args.out) if args.out else settings.paths.exports / "events.jsonl"
    store = _open_store(args)
    try:
        path = store.export_events(destination)
    finally:
        store.close()
    _print_json({"ok": True, "export": str(path)}) if args.json else print(f"events exported: {path}")
    return 0


def cmd_diary_publish(args: argparse.Namespace) -> int:
    settings = load_settings(args.home, db_override=args.db)
    entry = parse_diary_file(args.file)
    store = Store(
        settings.paths.database,
        busy_timeout_ms=settings.busy_timeout_ms,
        timezone=settings.timezone,
        fts_enabled=settings.fts_enabled,
        review_delay_hours=settings.core_review_delay_hours,
        fts_dict_path=settings.fts_dict_path,
    )
    service = MemoryService(store, settings, "work")
    try:
        result = service.diary_publish(
            project=entry.project,
            date=entry.date,
            title=entry.title,
            summary=entry.summary,
            decisions=entry.decisions,
            blockers=entry.blockers,
            next_steps=entry.next_steps,
            tags=entry.tags,
            visibility=entry.visibility,
        )
    finally:
        store.close()
    _print_json({"ok": True, **result}) if args.json else print(f"published diary {result['item_id']}")
    return 0


def _maintenance_service(args: argparse.Namespace) -> MemoryService:
    settings = load_settings(args.home, db_override=args.db)
    store = Store(
        settings.paths.database,
        busy_timeout_ms=settings.busy_timeout_ms,
        timezone=settings.timezone,
        fts_enabled=settings.fts_enabled,
        review_delay_hours=settings.core_review_delay_hours,
        fts_dict_path=settings.fts_dict_path,
    )
    profile = getattr(args, "profile", "chat") or "chat"
    return MemoryService(store, settings, profile, maintenance=True)


def cmd_maintenance_enqueue(args: argparse.Namespace) -> int:
    service = _maintenance_service(args)
    try:
        payload = json.loads(args.payload_json) if args.payload_json else {}
        result = service.maintenance_enqueue(args.task_type, payload, target_id=args.target)
    finally:
        service.store.close()
    _print_json({"ok": True, **result}) if args.json else print(_json(result))
    return 0


def cmd_maintenance_scan(args: argparse.Namespace) -> int:
    service = _maintenance_service(args)
    try:
        result = service.maintenance_scan()
    finally:
        service.store.close()
    _print_json({"ok": True, **result}) if args.json else print(_json(result))
    return 0


def cmd_maintenance_next(args: argparse.Namespace) -> int:
    service = _maintenance_service(args)
    try:
        result = service.maintenance_next_task()
    finally:
        service.store.close()
    _print_json(result) if args.json else print(_json(result))
    return 0


def cmd_maintenance_submit(args: argparse.Namespace) -> int:
    service = _maintenance_service(args)
    try:
        result = json.loads(args.result_json)
        result = service.maintenance_submit(task_id=args.task_id, result=result)
    finally:
        service.store.close()
    _print_json({"ok": True, **result}) if args.json else print(_json(result))
    return 0


def cmd_profile(args: argparse.Namespace) -> int:
    store = _open_store(args)
    try:
        items = store.search("", scopes=["core"], category="personality", limit=20)
    finally:
        store.close()
    if args.json:
        _print_json({"items": items})
    else:
        if not items:
            print("no personality memories")
        for item in items:
            _print_item(item, full=True)
    return 0


def cmd_profile_build(args: argparse.Namespace) -> int:
    settings = load_settings(args.home, db_override=args.db)
    store = _open_store(args)
    try:
        path = build_profile_snapshot(store, settings)
    finally:
        store.close()
    _print_json({"ok": True, "profile": str(path)}) if args.json else print(f"profile snapshot written: {path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="steelhead", description="Steelhead local memory kernel")
    parser.add_argument("--home", help="Steelhead home directory (default: $STEELHEAD_HOME or ~/Steelhead)")
    parser.add_argument("--db", help="Override database path")
    parser.add_argument("--version", action="version", version=f"steelhead {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="create directories, config and database")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("migrate", help="apply pending SQLite migrations")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_migrate)

    p = sub.add_parser("doctor", help="check schema, WAL, FTS5, integrity and memory invariants")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("info", help="show resolved paths and settings")
    p.set_defaults(func=cmd_info)

    p = sub.add_parser("remember", help="create a memory")
    p.add_argument("--scope", required=True)
    p.add_argument("--category", required=True)
    p.add_argument("--kind", required=True)
    p.add_argument("--text", required=True)
    p.add_argument("--tags")
    p.add_argument("--project")
    p.add_argument("--key")
    p.add_argument("--occurred-at")
    p.add_argument("--time-precision", default="unknown")
    p.add_argument("--importance", type=float, default=0.5)
    p.add_argument("--pinned", action="store_true")
    p.add_argument("--confirmed", action="store_true")
    p.add_argument("--confirmation-message-id")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_remember)

    p = sub.add_parser("update", help="create a new memory version")
    p.add_argument("id")
    p.add_argument("--text")
    p.add_argument("--project")
    p.add_argument("--key")
    p.add_argument("--tags")
    p.add_argument("--importance", type=float)
    p.add_argument("--expected-version", type=int)
    p.add_argument("--patch-json")
    p.add_argument("--confirmed", action="store_true")
    p.add_argument("--confirmation-message-id")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_update)

    p = sub.add_parser("search", help="search memories")
    p.add_argument("query")
    p.add_argument("--scope", action="append")
    p.add_argument("--category")
    p.add_argument("--project")
    p.add_argument("--include-archived", action="store_true")
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_search)

    p = sub.add_parser("timeline", help="show a memory timeline")
    p.add_argument("--scope", action="append")
    p.add_argument("--category")
    p.add_argument("--project")
    p.add_argument("--from", dest="start")
    p.add_argument("--to", dest="end")
    p.add_argument("--include-archived", action="store_true")
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_timeline)

    p = sub.add_parser("show", help="show a memory or its version history")
    p.add_argument("id")
    p.add_argument("--raw", action="store_true", help="show original text even when gistified")
    p.add_argument("--history", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("review", help="approve or reject a pending core memory")
    p.add_argument("id")
    group = p.add_mutually_exclusive_group(required=True)
    group.add_argument("--approve", action="store_true")
    group.add_argument("--reject", action="store_true")
    p.add_argument("--reviewer", default="local-user")
    p.add_argument("--reason")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_review)

    p = sub.add_parser("restore", help="restore the whole version chain to full fidelity")
    p.add_argument("id")
    p.add_argument("--reason")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_restore)

    p = sub.add_parser("forget", help="mark a memory chain or version as forgotten")
    p.add_argument("id")
    p.add_argument("--granularity", choices=["chain", "version"], default="chain")
    p.add_argument("--reason")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_forget)

    p = sub.add_parser("purge", help="physically purge a deleted chain")
    p.add_argument("id")
    p.add_argument("--reason")
    p.add_argument("--yes", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_purge)

    p = sub.add_parser("pending", help="list pending core reviews")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_pending)

    p = sub.add_parser("profile", help="show personality memories or build profile.md")
    p.add_argument("--json", action="store_true")
    profile_sub = p.add_subparsers(dest="profile_command")
    pp = profile_sub.add_parser("build")
    pp.add_argument("--json", action="store_true")
    pp.set_defaults(func=cmd_profile_build)
    p.set_defaults(func=cmd_profile)

    p = sub.add_parser("diary", help="work diary bridge")
    diary_sub = p.add_subparsers(dest="diary_command", required=True)
    dp = diary_sub.add_parser("publish")
    dp.add_argument("file")
    dp.add_argument("--json", action="store_true")
    dp.set_defaults(func=cmd_diary_publish)

    p = sub.add_parser("maintenance", help="maintenance task queue")
    p.add_argument("--profile", choices=["chat", "work"], default="chat")
    maint_sub = p.add_subparsers(dest="maintenance_command", required=True)
    mp = maint_sub.add_parser("enqueue")
    mp.add_argument("--profile", choices=["chat", "work"], default=argparse.SUPPRESS)
    mp.add_argument("task_type", choices=["gistify", "reflect", "personality_card", "session_summary"])
    mp.add_argument("--target")
    mp.add_argument("--payload-json")
    mp.add_argument("--json", action="store_true")
    mp.set_defaults(func=cmd_maintenance_enqueue)
    mp = maint_sub.add_parser("scan")
    mp.add_argument("--profile", choices=["chat", "work"], default=argparse.SUPPRESS)
    mp.add_argument("--json", action="store_true")
    mp.set_defaults(func=cmd_maintenance_scan)
    mp = maint_sub.add_parser("next")
    mp.add_argument("--profile", choices=["chat", "work"], default=argparse.SUPPRESS)
    mp.add_argument("--json", action="store_true")
    mp.set_defaults(func=cmd_maintenance_next)
    mp = maint_sub.add_parser("submit")
    mp.add_argument("--profile", choices=["chat", "work"], default=argparse.SUPPRESS)
    mp.add_argument("task_id")
    mp.add_argument("--result-json", required=True)
    mp.add_argument("--json", action="store_true")
    mp.set_defaults(func=cmd_maintenance_submit)

    p = sub.add_parser("rebuild", help="rebuild all materialized views in place")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_rebuild)

    p = sub.add_parser("index", help="index maintenance")
    index_sub = p.add_subparsers(dest="index_command", required=True)
    ip = index_sub.add_parser("rebuild", help="rebuild derived indexes")
    ip.add_argument("--fts-only", action="store_true")
    ip.add_argument("--vector", action="store_true")
    ip.add_argument("--json", action="store_true")
    ip.set_defaults(func=cmd_index_rebuild)

    p = sub.add_parser("backup", help="create an online SQLite backup")
    p.add_argument("--to")
    p.add_argument("--no-encrypt", action="store_true")
    p.add_argument("--no-upload", action="store_true", help="skip the configured remote backup target")
    p.add_argument("--check-remote", action="store_true", help="check the configured remote backup target")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_backup)

    p = sub.add_parser("backup-keygen", help="create a Fernet backup key")
    p.add_argument("--force", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_backup_keygen)

    p = sub.add_parser("backup-restore", help="restore a validated backup (stop the server first)")
    p.add_argument("from_file")
    p.add_argument("--to")
    p.add_argument("--key")
    p.add_argument("--yes", action="store_true")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_backup_restore)

    p = sub.add_parser("export", help="export events")
    export_sub = p.add_subparsers(dest="export_command", required=True)
    ep = export_sub.add_parser("events", help="export memory_events as JSONL")
    ep.add_argument("--out")
    ep.add_argument("--json", action="store_true")
    ep.set_defaults(func=cmd_export)

    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8")
            except Exception:
                pass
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
