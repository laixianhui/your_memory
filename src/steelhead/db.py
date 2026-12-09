"""SQLite connection, versioned migrations, integrity checks and backup."""

from __future__ import annotations

import importlib.util
import os
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .errors import DatabaseIntegrity
from .timeutil import UTC, format_rfc3339

MIGRATIONS_DIR = Path(__file__).with_name("migrations")
MIGRATION_RE = re.compile(r"^(\d{3})_([a-z0-9_]+)\.(sql|py)$")

REQUIRED_TABLES = (
    "meta",
    "memory_events",
    "memory_items",
    "memory_fts",
    "memory_derivations",
    "memory_vectors",
    "sessions",
    "maintenance_tasks",
    "schema_migrations",
)

REQUIRED_COLUMNS = {
    "memory_items": {"visibility", "project"},
    "maintenance_tasks": {"result_json", "error_json"},
}


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    path: Path
    kind: str


def discover_migrations(directory: Path = MIGRATIONS_DIR) -> list[Migration]:
    migrations: list[Migration] = []
    seen: set[int] = set()
    for path in sorted(directory.iterdir()):
        if path.suffix not in {".sql", ".py"}:
            continue
        match = MIGRATION_RE.match(path.name)
        if not match:
            raise DatabaseIntegrity(f"invalid migration filename: {path.name}")
        version = int(match.group(1))
        if version in seen:
            raise DatabaseIntegrity(f"duplicate migration version: {version}")
        seen.add(version)
        migrations.append(Migration(version=version, name=match.group(2), path=path, kind=match.group(3)))
    if not migrations:
        raise DatabaseIntegrity(f"no migrations found in {directory}")
    expected = list(range(1, migrations[-1].version + 1))
    actual = [migration.version for migration in migrations]
    if actual != expected:
        raise DatabaseIntegrity(f"migration versions must be contiguous, got {actual}")
    return migrations


SCHEMA_VERSION = discover_migrations()[-1].version


def connect(path: str | Path, *, busy_timeout_ms: int = 5000) -> sqlite3.Connection:
    db_path = Path(path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(
        db_path,
        timeout=busy_timeout_ms / 1000,
        isolation_level=None,
        check_same_thread=False,
    )
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute(f"PRAGMA busy_timeout={int(busy_timeout_ms)}")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def _ensure_migration_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_migrations (
          version INTEGER PRIMARY KEY,
          name TEXT NOT NULL UNIQUE,
          applied_at TEXT NOT NULL
        )
        """
    )


def applied_versions(conn: sqlite3.Connection) -> list[int]:
    _ensure_migration_table(conn)
    rows = conn.execute("SELECT version FROM schema_migrations ORDER BY version").fetchall()
    return [int(row[0]) for row in rows]


def current_version(conn: sqlite3.Connection) -> int:
    versions = applied_versions(conn)
    return versions[-1] if versions else 0


def _sql_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _load_python_migration(path: Path):
    module_name = f"steelhead_migration_{path.stem}"
    spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise DatabaseIntegrity(f"cannot load migration {path.name}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if not hasattr(module, "apply"):
        raise DatabaseIntegrity(f"Python migration {path.name} has no apply(conn)")
    return module


def _apply_migration(conn: sqlite3.Connection, migration: Migration) -> None:
    applied_at = format_rfc3339(datetime.now(tz=UTC))
    try:
        if migration.kind == "sql":
            sql = migration.path.read_text(encoding="utf-8").strip()
            script = (
                "BEGIN IMMEDIATE;\n"
                + sql
                + "\nINSERT INTO schema_migrations(version, name, applied_at) VALUES ("
                + str(migration.version)
                + ", "
                + _sql_literal(migration.name)
                + ", "
                + _sql_literal(applied_at)
                + ");\nCOMMIT;"
            )
            conn.executescript(script)
        else:
            module = _load_python_migration(migration.path)
            conn.execute("BEGIN IMMEDIATE")
            module.apply(conn)
            conn.execute(
                "INSERT INTO schema_migrations(version, name, applied_at) VALUES (?, ?, ?)",
                (migration.version, migration.name, applied_at),
            )
            conn.execute("COMMIT")
    except Exception as exc:
        if conn.in_transaction:
            conn.rollback()
        if isinstance(exc, DatabaseIntegrity):
            raise
        raise DatabaseIntegrity(f"migration {migration.version:03d}_{migration.name} failed: {exc}") from exc


def migrate(conn: sqlite3.Connection) -> list[int]:
    """Apply pending migrations in order and return newly applied versions."""

    migrations = discover_migrations()
    _ensure_migration_table(conn)
    applied = set(applied_versions(conn))
    newly_applied: list[int] = []
    for migration in migrations:
        if migration.version in applied:
            continue
        _apply_migration(conn, migration)
        newly_applied.append(migration.version)

    version = current_version(conn)
    tables = {
        str(row[0])
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    }
    if "meta" in tables:
        conn.execute(
            "INSERT INTO meta(key, value) VALUES('schema_version', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(version),),
        )
    conn.execute(f"PRAGMA user_version={int(version)}")
    return newly_applied


def check_integrity(conn: sqlite3.Connection) -> str:
    rows = conn.execute("PRAGMA integrity_check").fetchall()
    result = "; ".join(str(row[0]) for row in rows)
    if result.lower() != "ok":
        raise DatabaseIntegrity(f"SQLite integrity_check failed: {result}")
    return result


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    except sqlite3.Error:
        return set()


def healthcheck(conn: sqlite3.Connection, *, expected_migrations: list[Migration] | None = None) -> dict:
    migrations = expected_migrations or discover_migrations()
    errors: list[str] = []
    integrity = "unknown"
    try:
        integrity = check_integrity(conn)
    except DatabaseIntegrity as exc:
        errors.append(str(exc))

    tables = {
        str(row[0])
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    }
    missing_tables = [name for name in REQUIRED_TABLES if name not in tables]

    missing_columns: dict[str, list[str]] = {}
    for table, expected_columns in REQUIRED_COLUMNS.items():
        if table not in tables:
            continue
        actual_columns = _table_columns(conn, table)
        missing = sorted(expected_columns - actual_columns)
        if missing:
            missing_columns[table] = missing
            errors.append(f"missing columns in {table}: {missing}")

    journal_mode = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
    if journal_mode != "wal":
        errors.append(f"journal_mode is {journal_mode!r}, expected 'wal'")

    applied = applied_versions(conn)
    expected = [migration.version for migration in migrations]
    missing_migrations = [version for version in expected if version not in applied]
    unexpected_migrations = [version for version in applied if version not in expected]
    if missing_migrations:
        errors.append(f"missing migrations: {missing_migrations}")
    if unexpected_migrations:
        errors.append(f"unknown applied migrations: {unexpected_migrations}")

    fts_ok = "memory_fts" in tables
    if fts_ok:
        try:
            conn.execute("SELECT count(*) FROM memory_fts").fetchone()
        except sqlite3.Error as exc:
            fts_ok = False
            errors.append(f"FTS5 check failed: {exc}")

    counts: dict[str, int] = {}
    for table in ("memory_events", "memory_items", "memory_derivations", "memory_fts", "maintenance_tasks"):
        if table in tables:
            counts[table] = int(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0])

    if missing_tables:
        errors.append(f"missing tables: {missing_tables}")

    return {
        "ok": not errors and not missing_tables and not missing_columns,
        "sqlite_version": sqlite3.sqlite_version,
        "schema_version": applied[-1] if applied else 0,
        "expected_schema_version": SCHEMA_VERSION,
        "journal_mode": journal_mode,
        "integrity": integrity,
        "fts5": fts_ok,
        "migrations": {
            "applied": applied,
            "expected": expected,
            "missing": missing_migrations,
            "unknown": unexpected_migrations,
        },
        "missing_tables": missing_tables,
        "missing_columns": missing_columns,
        "counts": counts,
        "errors": errors,
    }


def backup(conn: sqlite3.Connection, destination: str | Path) -> Path:
    dest = Path(destination)
    dest.parent.mkdir(parents=True, exist_ok=True)
    temporary = dest.with_name(f"{dest.name}.tmp")
    temporary.unlink(missing_ok=True)
    target = sqlite3.connect(temporary)
    try:
        conn.backup(target)
        target.close()
        os.replace(temporary, dest)
    except Exception:
        target.close()
        temporary.unlink(missing_ok=True)
        raise
    return dest
