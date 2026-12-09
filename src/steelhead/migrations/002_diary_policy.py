"""Migration 002: diary policy fields and maintenance result storage."""

from __future__ import annotations

import sqlite3


def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
    return {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def apply(conn: sqlite3.Connection) -> None:
    item_columns = _columns(conn, "memory_items")
    if "visibility" not in item_columns:
        conn.execute("ALTER TABLE memory_items ADD COLUMN visibility TEXT NOT NULL DEFAULT 'private'")
    if "project" not in item_columns:
        conn.execute("ALTER TABLE memory_items ADD COLUMN project TEXT")

    task_columns = _columns(conn, "maintenance_tasks")
    if "result_json" not in task_columns:
        conn.execute("ALTER TABLE maintenance_tasks ADD COLUMN result_json TEXT")
    if "error_json" not in task_columns:
        conn.execute("ALTER TABLE maintenance_tasks ADD COLUMN error_json TEXT")

    conn.execute(
        "CREATE INDEX IF NOT EXISTS ix_items_project ON memory_items(scope, project, sort_ms DESC)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS ix_items_visibility ON memory_items(scope, visibility, sort_ms DESC)"
    )
    conn.execute("INSERT OR IGNORE INTO meta(key, value) VALUES('last_rebuild_at', '')")
