from __future__ import annotations

import sqlite3

import pytest

from steelhead.db import SCHEMA_VERSION, applied_versions, connect, migrate
from steelhead.store import Store


def test_fresh_database_migrates_to_latest(tmp_path):
    db_path = tmp_path / "fresh.sqlite"
    conn = connect(db_path)
    try:
        applied = migrate(conn)
        assert applied == list(range(1, SCHEMA_VERSION + 1))
        assert applied_versions(conn) == applied
        assert conn.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION
        assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
        tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        }
        for name in (
            "memory_events",
            "memory_items",
            "memory_fts",
            "memory_derivations",
            "sessions",
            "maintenance_tasks",
        ):
            assert name in tables
    finally:
        conn.close()


def test_migrate_is_idempotent(tmp_path):
    db_path = tmp_path / "idempotent.sqlite"
    conn = connect(db_path)
    try:
        expected = list(range(1, SCHEMA_VERSION + 1))
        assert migrate(conn) == expected
        assert migrate(conn) == []
        assert applied_versions(conn) == expected
    finally:
        conn.close()


def test_healthcheck_reports_healthy_database(store):
    report = store.health()
    assert report["ok"] is True
    assert report["schema_version"] == SCHEMA_VERSION
    assert report["journal_mode"] == "wal"
    assert report["fts5"] is True
    assert report["errors"] == []


def test_status_constraint_rejects_unknown_status(store):
    with pytest.raises(sqlite3.IntegrityError):
        store.conn.execute(
            """
            INSERT INTO memory_items(
              item_id, version_root_id, created_event_seq, updated_event_seq,
              scope, category, kind, recorded_at, recorded_ms, sort_ms, status
            ) VALUES('i1','i1',1,1,'chat','episodic','event','2026-12-08T00:00:00Z',1,1,'unknown')
            """
        )


def test_fts5_table_is_usable(store):
    store.conn.execute(
        "INSERT INTO memory_fts(item_id, category, terms, tag_terms) VALUES(?,?,?,?)",
        ("i1", "episodic", "用户 喜欢 简洁 回答", "偏好"),
    )
    row = store.conn.execute(
        "SELECT item_id FROM memory_fts WHERE memory_fts MATCH ?",
        ('"简洁"',),
    ).fetchone()
    assert row["item_id"] == "i1"


def test_events_require_payload_or_purge_audit(store):
    with pytest.raises(sqlite3.IntegrityError):
        store.conn.execute(
            """
            INSERT INTO memory_events(event_id, recorded_at, event_type, applied_at)
            VALUES('e1','2026-12-08T00:00:00Z','memory.create','2026-12-08T00:00:00Z')
            """
        )
