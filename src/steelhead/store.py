"""Storage kernel facade.

Milestone 0 starts with opening, migrating and auditing the database. Event
append and materialization will be added in the next implementation step, behind
this same facade.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from .db import connect, healthcheck, migrate
from .errors import SteelheadError


class Store:
    def __init__(self, db_path: str | Path, *, busy_timeout_ms: int = 5000, auto_migrate: bool = True):
        self.db_path = Path(db_path)
        self.conn = connect(self.db_path, busy_timeout_ms=busy_timeout_ms)
        if auto_migrate:
            migrate(self.conn)

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def close(self) -> None:
        if self.conn is not None:
            self.conn.close()
            self.conn = None  # type: ignore[assignment]

    def health(self) -> dict:
        return healthcheck(self.conn)

    def stats(self) -> dict[str, int]:
        result: dict[str, int] = {}
        for table in ("memory_events", "memory_items", "memory_derivations", "memory_fts", "maintenance_tasks"):
            try:
                result[table] = int(self.conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0])
            except sqlite3.Error as exc:
                raise SteelheadError(f"cannot read table {table}: {exc}") from exc
        return result
