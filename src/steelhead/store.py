"""Event-sourced storage kernel.

Events are the source of truth. memory_items, memory_fts and memory_derivations
are rebuilt from memory_events and are never edited outside a transaction.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Sequence
from zoneinfo import ZoneInfo

from .db import backup as db_backup
from .db import connect, healthcheck, migrate
from .errors import (
    DatabaseIntegrity,
    DuplicateKey,
    InvalidState,
    InvalidTarget,
    NotFound,
    StaleWrite,
    SteelheadError,
    ValidationFailure,
)
from .fts import build_match_query, configure_userdict, escape_like, is_single_character_query, tag_terms_for, terms_for
from .ids import uuid7
from .models import (
    CONTENT_EVENT_TYPES,
    PAYLOAD_MODELS,
    ArchivePayload,
    CreatePayload,
    DiaryPublishPayload,
    EventType,
    ForgetPayload,
    GistifyPayload,
    PurgePayload,
    ReflectPayload,
    ReinforcePayload,
    RestorePayload,
    ReviewPayload,
    UpdatePayload,
)
from .taxonomy import PERSONALITY_CARD_KEY, validate_classification
from .timeutil import UTC, derive_time_fields, format_rfc3339, parse_rfc3339, to_ms

ITEM_COLUMNS = (
    "item_id",
    "version_root_id",
    "supersedes_id",
    "created_event_seq",
    "updated_event_seq",
    "scope",
    "category",
    "kind",
    "text",
    "gist_text",
    "occurred_at",
    "occurred_ms",
    "occurred_end_ms",
    "recorded_at",
    "recorded_ms",
    "valid_from",
    "valid_from_ms",
    "valid_to",
    "valid_to_ms",
    "sort_ms",
    "time_precision",
    "time_phrase",
    "importance",
    "emotional_salience",
    "pinned",
    "confidence",
    "sensitivity",
    "tags_json",
    "canonical_key",
    "source_json",
    "status",
    "fidelity",
    "retention_score",
    "archived_at",
    "last_recalled_at",
    "recall_count",
    "visibility",
    "project",
)

CONTENT_TYPES = {event.value for event in CONTENT_EVENT_TYPES}


@dataclass(frozen=True)
class EventResult:
    seq: int
    event_id: str
    event_type: str
    item_id: str | None = None


class Store:
    def __init__(
        self,
        db_path: str | Path,
        *,
        busy_timeout_ms: int = 5000,
        timezone: str = "Asia/Shanghai",
        fts_enabled: bool = True,
        review_delay_hours: int = 24,
        clock=None,
        auto_migrate: bool = True,
        fts_dict_path: str | Path | None = None,
    ):
        self.db_path = Path(db_path)
        self.conn = connect(self.db_path, busy_timeout_ms=busy_timeout_ms)
        self.tz = ZoneInfo(timezone)
        self.fts_enabled = fts_enabled
        self.review_delay_hours = review_delay_hours
        self.clock = clock or (lambda: datetime.now(tz=UTC))
        if auto_migrate:
            migrate(self.conn)
            if fts_dict_path is not None:
                dict_hash = configure_userdict(fts_dict_path)
                if dict_hash != "none":
                    self.conn.execute(
                        "INSERT INTO meta(key,value) VALUES('fts_dict_hash', ?) "
                        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                        (dict_hash,),
                    )

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def close(self) -> None:
        if self.conn is not None:
            self.conn.close()
            self.conn = None  # type: ignore[assignment]

    @contextlib.contextmanager
    def _tx(self, mode: str = "IMMEDIATE"):
        if self.conn.in_transaction:
            yield
            return
        self.conn.execute(f"BEGIN {mode}")
        try:
            yield
            self.conn.execute("COMMIT")
        except Exception:
            if self.conn.in_transaction:
                self.conn.execute("ROLLBACK")
            raise

    def _now(self) -> datetime:
        value = self.clock()
        if value.tzinfo is None:
            value = value.replace(tzinfo=UTC)
        return value.astimezone(UTC)

    def _recorded_dt(self, row: sqlite3.Row) -> datetime:
        return parse_rfc3339(str(row["recorded_at"]), self.tz)

    def _event_row(self, seq: int) -> sqlite3.Row:
        row = self.conn.execute("SELECT * FROM memory_events WHERE seq=?", (seq,)).fetchone()
        if row is None:
            raise DatabaseIntegrity(f"event seq {seq} disappeared during materialization")
        return row

    def _get_item_row(self, item_id: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM memory_items WHERE item_id=?", (item_id,)).fetchone()

    def _require_item(self, item_id: str) -> sqlite3.Row:
        row = self._get_item_row(item_id)
        if row is None:
            raise InvalidTarget(f"memory item not found: {item_id}")
        return row

    def _chain_ids(self, root_id: str) -> list[str]:
        rows = self.conn.execute(
            "SELECT item_id FROM memory_items WHERE version_root_id=? ORDER BY created_event_seq",
            (root_id,),
        ).fetchall()
        return [str(row[0]) for row in rows]

    def _chain_items(self, root_id: str) -> list[sqlite3.Row]:
        return self.conn.execute(
            "SELECT * FROM memory_items WHERE version_root_id=? ORDER BY created_event_seq",
            (root_id,),
        ).fetchall()

    def _insert_item(self, values: dict[str, Any]) -> None:
        complete = {column: None for column in ITEM_COLUMNS}
        complete.update(values)
        missing = [
            column
            for column in ITEM_COLUMNS
            if complete[column] is None and column not in {"supersedes_id", "text", "gist_text", "occurred_at", "occurred_ms", "occurred_end_ms", "valid_from", "valid_from_ms", "valid_to", "valid_to_ms", "time_phrase", "canonical_key", "archived_at", "last_recalled_at", "project"}
        ]
        if missing:
            raise DatabaseIntegrity(f"missing required item fields: {missing}")
        placeholders = ",".join("?" for _ in ITEM_COLUMNS)
        self.conn.execute(
            f"INSERT INTO memory_items({','.join(ITEM_COLUMNS)}) VALUES({placeholders})",
            [complete[column] for column in ITEM_COLUMNS],
        )

    def _update_item(self, item_id: str, **fields: Any) -> None:
        unknown = set(fields) - set(ITEM_COLUMNS) - {"item_id"}
        if unknown:
            raise ValidationFailure(f"unknown item fields: {sorted(unknown)}")
        if not fields:
            return
        assignments = ", ".join(f"{name}=?" for name in fields)
        self.conn.execute(
            f"UPDATE memory_items SET {assignments} WHERE item_id=?",
            [*fields.values(), item_id],
        )

    def _delete_fts(self, item_id: str) -> None:
        self.conn.execute("DELETE FROM memory_fts WHERE item_id=?", (item_id,))

    def _index_item(self, item_id: str) -> None:
        row = self._get_item_row(item_id)
        if row is None:
            return
        self._delete_fts(item_id)
        status = str(row["status"])
        if status in {"deleted", "purged", "rejected", "stale"}:
            return
        if str(row["fidelity"]) == "full":
            source_text = row["text"]
        else:
            source_text = row["gist_text"]
        if not source_text:
            return
        tags = json.loads(row["tags_json"] or "[]")
        self.conn.execute(
            "INSERT INTO memory_fts(item_id, category, terms, tag_terms) VALUES(?,?,?,?)",
            (item_id, row["category"], terms_for(str(source_text)), tag_terms_for(tags)),
        )

    def _require_source(self, source: dict[str, Any]) -> None:
        if not source or not str(source.get("client") or "").strip():
            raise ValidationFailure("content events require source.client")

    def _require_core_confirmation(self, payload: Any) -> None:
        if not getattr(payload, "user_confirmed", False) or not getattr(payload, "confirmation_message_id", None):
            raise ValidationFailure("core writes require user_confirmed=true and confirmation_message_id")

    def _duplicate_key(self, scope: str, canonical_key: str | None, *, exclude_root: str | None = None) -> bool:
        if not canonical_key:
            return False
        sql = "SELECT 1 FROM memory_items WHERE scope=? AND canonical_key=? AND status='active'"
        params: list[Any] = [scope, canonical_key]
        if exclude_root is not None:
            sql += " AND version_root_id<>?"
            params.append(exclude_root)
        return self.conn.execute(sql + " LIMIT 1", params).fetchone() is not None

    def _reject_other_pending(self, root_id: str, keep_item_id: str, seq: int) -> list[str]:
        rows = self.conn.execute(
            "SELECT item_id FROM memory_items WHERE version_root_id=? AND status='pending' AND item_id<>?",
            (root_id, keep_item_id),
        ).fetchall()
        ids = [str(row[0]) for row in rows]
        for item_id in ids:
            self._update_item(item_id, status="rejected", updated_event_seq=seq)
            self._delete_fts(item_id)
        return ids

    def _derivations_for(self, derived_id: str) -> list[str]:
        rows = self.conn.execute(
            "SELECT source_id FROM memory_derivations WHERE derived_id=? ORDER BY source_id",
            (derived_id,),
        ).fetchall()
        return [str(row[0]) for row in rows]

    def _insert_derivations(self, derived_id: str, source_ids: Iterable[str]) -> None:
        for source_id in dict.fromkeys(source_ids):
            if source_id == derived_id:
                raise ValidationFailure("a memory cannot derive from itself")
            source = self._require_item(source_id)
            self.conn.execute(
                "INSERT OR IGNORE INTO memory_derivations(derived_id, source_id, source_fidelity) VALUES(?,?,?)",
                (derived_id, source_id, source["fidelity"]),
            )

    def _mark_derived_stale(self, source_ids: Iterable[str], seq: int) -> None:
        ids = list(dict.fromkeys(source_ids))
        if not ids:
            return
        placeholders = ",".join("?" for _ in ids)
        rows = self.conn.execute(
            f"SELECT DISTINCT derived_id FROM memory_derivations "
            f"WHERE source_id IN ({placeholders}) AND source_fidelity='full'",
            ids,
        ).fetchall()
        for row in rows:
            derived_id = str(row[0])
            if derived_id in ids:
                continue
            item = self._get_item_row(derived_id)
            if item and item["status"] == "active":
                self._update_item(derived_id, status="stale", updated_event_seq=seq)
                self._delete_fts(derived_id)

    def _cascade_forget(self, deleted_ids: set[str], seq: int) -> None:
        placeholders = ",".join("?" for _ in deleted_ids)
        rows = self.conn.execute(
            f"SELECT DISTINCT derived_id FROM memory_derivations WHERE source_id IN ({placeholders})",
            list(deleted_ids),
        ).fetchall()
        for row in rows:
            derived_id = str(row[0])
            if derived_id in deleted_ids:
                continue
            source_rows = self.conn.execute(
                "SELECT source_id FROM memory_derivations WHERE derived_id=?",
                (derived_id,),
            ).fetchall()
            sources = [str(source[0]) for source in source_rows]
            all_gone = all(
                source in deleted_ids or self._get_item_row(source) is None
                for source in sources
            )
            item = self._get_item_row(derived_id)
            if item is None:
                continue
            if all_gone:
                if item["status"] != "purged":
                    self._update_item(derived_id, status="deleted", updated_event_seq=seq)
                    self._delete_fts(derived_id)
            elif item["status"] == "active":
                self._update_item(derived_id, status="stale", updated_event_seq=seq)
                self._delete_fts(derived_id)

    def _content_fields(
        self,
        payload: Any,
        row: sqlite3.Row,
        *,
        item_id: str,
        root_id: str,
        supersedes_id: str | None,
        status: str,
        text: str | None = None,
        gist_text: str | None = None,
        fidelity: str = "full",
        scope: str | None = None,
        category: str | None = None,
        kind: str | None = None,
        tags: list[str] | None = None,
        project: str | None = None,
        visibility: str | None = None,
        canonical_key: str | None = None,
        source: dict[str, Any] | None = None,
        derived_from: list[str] | None = None,
    ) -> dict[str, Any]:
        recorded_dt = self._recorded_dt(row)
        times = derive_time_fields(
            occurred_at=payload.occurred_at,
            valid_from=payload.valid_from,
            valid_to=payload.valid_to,
            time_precision=payload.time_precision,
            time_phrase=payload.time_phrase,
            recorded_dt=recorded_dt,
            tz=self.tz,
        )
        return {
            "item_id": item_id,
            "version_root_id": root_id,
            "supersedes_id": supersedes_id,
            "created_event_seq": int(row["seq"]),
            "updated_event_seq": int(row["seq"]),
            "scope": scope or payload_scope(payload),
            "category": category or payload_category(payload),
            "kind": kind or payload_kind(payload),
            "text": payload.text if text is None else text,
            "gist_text": gist_text,
            "occurred_at": times["occurred_at"],
            "occurred_ms": times["occurred_ms"],
            "occurred_end_ms": times["occurred_end_ms"],
            "recorded_at": times["recorded_at"],
            "recorded_ms": times["recorded_ms"],
            "valid_from": times["valid_from"],
            "valid_from_ms": times["valid_from_ms"],
            "valid_to": times["valid_to"],
            "valid_to_ms": times["valid_to_ms"],
            "sort_ms": times["sort_ms"],
            "time_precision": times["time_precision"],
            "time_phrase": times["time_phrase"],
            "importance": payload.importance,
            "emotional_salience": payload.emotional_salience,
            "pinned": int(payload.pinned),
            "confidence": payload.confidence,
            "sensitivity": payload.sensitivity,
            "tags_json": json.dumps(tags if tags is not None else payload.tags, ensure_ascii=False),
            "canonical_key": canonical_key if canonical_key is not None else payload.canonical_key,
            "source_json": json.dumps(source if source is not None else payload.source, ensure_ascii=False),
            "status": status,
            "fidelity": fidelity,
            "retention_score": 1.0,
            "archived_at": None,
            "last_recalled_at": None,
            "recall_count": 0,
            "visibility": visibility if visibility is not None else getattr(payload, "visibility", "private"),
            "project": project if project is not None else getattr(payload, "project", None),
        }

    # -- event append and replay ------------------------------------------------

    def append_event(
        self,
        event_type: str | EventType,
        payload: dict[str, Any],
        *,
        scope: str | None = None,
        category: str | None = None,
        kind: str | None = None,
        session_id: str | None = None,
        target_id: str | None = None,
        event_id: str | None = None,
        recorded_at: str | datetime | None = None,
    ) -> EventResult:
        event_type = EventType(event_type)
        model_class = PAYLOAD_MODELS[event_type.value]
        payload_model = model_class.model_validate(payload)
        payload_json = json.dumps(payload_model.model_dump(mode="json"), ensure_ascii=False, separators=(",", ":"))
        if recorded_at is None:
            recorded_dt = self._now()
        else:
            recorded_dt = parse_rfc3339(recorded_at, self.tz)
        event_id = event_id or uuid7()

        with self._tx():
            cursor = self.conn.execute(
                """
                INSERT INTO memory_events(
                  event_id, recorded_at, event_type, session_id, target_id,
                  scope, category, kind, payload_json, applied_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    event_id,
                    format_rfc3339(recorded_dt),
                    event_type.value,
                    session_id,
                    target_id,
                    scope,
                    category,
                    kind,
                    payload_json,
                    format_rfc3339(self._now()),
                ),
            )
            seq = int(cursor.lastrowid)
            row = self._event_row(seq)
            item_id = self._apply_event(row)
            self.conn.execute(
                "UPDATE memory_events SET applied_at=? WHERE seq=?",
                (format_rfc3339(self._now()), seq),
            )
        return EventResult(seq=seq, event_id=event_id, event_type=event_type.value, item_id=item_id)

    def _apply_event(self, row: sqlite3.Row) -> str | None:
        if row["payload_json"] is None:
            if row["purged_json"]:
                return self._materialize_purged(row)
            raise DatabaseIntegrity(f"event {row['event_id']} has neither payload nor purge stub")
        payload = json.loads(row["payload_json"])
        event_type = str(row["event_type"])
        if event_type == EventType.CREATE.value:
            return self._apply_create(row, payload)
        if event_type == EventType.UPDATE.value:
            return self._apply_update(row, payload)
        if event_type == EventType.REVIEW.value:
            return self._apply_review(row, payload)
        if event_type == EventType.GISTIFY.value:
            return self._apply_gistify(row, payload)
        if event_type == EventType.RESTORE.value:
            return self._apply_restore(row, payload)
        if event_type == EventType.ARCHIVE.value:
            return self._apply_archive(row, payload)
        if event_type == EventType.FORGET.value:
            return self._apply_forget(row, payload)
        if event_type == EventType.PURGE.value:
            return self._apply_purge(row, payload)
        if event_type == EventType.REINFORCE.value:
            return self._apply_reinforce(row, payload)
        if event_type == EventType.REFLECT.value:
            return self._apply_reflect(row, payload)
        if event_type == EventType.DIARY_PUBLISH.value:
            return self._apply_diary_publish(row, payload)
        raise DatabaseIntegrity(f"unknown event type: {event_type}")

    def _materialize_purged(self, row: sqlite3.Row) -> str:
        data = json.loads(row["purged_json"])
        item_id = str(data.get("item_id") or row["event_id"])
        root_id = str(data.get("root_id") or item_id)
        recorded_dt = self._recorded_dt(row)
        recorded_ms = to_ms(recorded_dt)
        existing = self._get_item_row(item_id)
        values = {
            "item_id": item_id,
            "version_root_id": root_id,
            "supersedes_id": data.get("supersedes_id"),
            "created_event_seq": int(row["seq"]),
            "updated_event_seq": int(row["seq"]),
            "scope": data.get("scope") or row["scope"],
            "category": data.get("category") or row["category"],
            "kind": data.get("kind") or row["kind"],
            "text": None,
            "gist_text": None,
            "occurred_at": None,
            "occurred_ms": None,
            "occurred_end_ms": None,
            "recorded_at": format_rfc3339(recorded_dt),
            "recorded_ms": recorded_ms,
            "valid_from": None,
            "valid_from_ms": None,
            "valid_to": None,
            "valid_to_ms": None,
            "sort_ms": recorded_ms,
            "time_precision": "unknown",
            "time_phrase": None,
            "importance": 0.5,
            "emotional_salience": 0.0,
            "pinned": 0,
            "confidence": 0.0,
            "sensitivity": "private",
            "tags_json": "[]",
            "canonical_key": None,
            "source_json": json.dumps({"purged": True}, ensure_ascii=False),
            "status": "purged",
            "fidelity": "gist",
            "retention_score": 0.0,
            "archived_at": None,
            "last_recalled_at": None,
            "recall_count": 0,
            "visibility": "private",
            "project": None,
        }
        if existing is None:
            self._insert_item(values)
        else:
            self._update_item(item_id, status="purged", text=None, gist_text=None, fidelity="gist", updated_event_seq=int(row["seq"]))
        self._delete_fts(item_id)
        self.conn.execute("DELETE FROM memory_vectors WHERE item_id=?", (item_id,))
        return item_id

    # -- content events ---------------------------------------------------------

    def _apply_create(self, row: sqlite3.Row, payload_dict: dict[str, Any]) -> str:
        payload = CreatePayload.model_validate(payload_dict)
        scope, category, kind = row["scope"], row["category"], row["kind"]
        validate_classification(scope, category, kind, payload.canonical_key)
        self._require_source(payload.source)
        if scope == "core":
            self._require_core_confirmation(payload)
        if self._duplicate_key(str(scope), payload.canonical_key):
            raise DuplicateKey(f"active memory already uses key {payload.canonical_key!r} in scope {scope!r}")
        item_id = str(row["event_id"])
        fields = self._content_fields(
            payload,
            row,
            item_id=item_id,
            root_id=item_id,
            supersedes_id=None,
            status="pending" if scope == "core" else "active",
            scope=scope,
            category=category,
            kind=kind,
        )
        self._insert_item(fields)
        self._insert_derivations(item_id, payload.derived_from)
        self._index_item(item_id)
        return item_id

    def _apply_update(self, row: sqlite3.Row, payload_dict: dict[str, Any]) -> str:
        payload = UpdatePayload.model_validate(payload_dict)
        target_id = str(row["target_id"] or "")
        if not target_id:
            raise InvalidTarget("memory.update requires target_id")
        parent = self._require_item(target_id)
        if parent["status"] in {"deleted", "purged", "rejected", "superseded"}:
            raise InvalidState(f"cannot update memory in status {parent['status']}")
        if payload.expected_version is not None and int(payload.expected_version) != int(parent["updated_event_seq"]):
            raise StaleWrite(
                f"expected version {payload.expected_version}, current version {parent['updated_event_seq']}"
            )
        scope, category, kind = parent["scope"], parent["category"], parent["kind"]
        validate_classification(scope, category, kind, payload.patch.get("canonical_key", parent["canonical_key"]))
        self._require_source(payload.source)
        if scope == "core":
            self._require_core_confirmation(payload)
        merged = self._merged_patch(parent, payload.patch)
        if self._duplicate_key(str(scope), merged.get("canonical_key"), exclude_root=str(parent["version_root_id"])):
            raise DuplicateKey(f"active memory already uses key {merged.get('canonical_key')!r} in scope {scope!r}")

        content_payload = CreatePayload(
            text=merged["text"],
            occurred_at=merged.get("occurred_at"),
            valid_from=merged.get("valid_from"),
            valid_to=merged.get("valid_to"),
            time_precision=merged.get("time_precision") or "unknown",
            time_phrase=merged.get("time_phrase"),
            importance=merged.get("importance", 0.5),
            emotional_salience=merged.get("emotional_salience", 0.0),
            pinned=merged.get("pinned", False),
            confidence=merged.get("confidence", 0.8),
            sensitivity=merged.get("sensitivity", "private"),
            tags=merged.get("tags") or [],
            canonical_key=merged.get("canonical_key"),
            source=payload.source,
            derived_from=merged.get("derived_from") or [],
            visibility=merged.get("visibility") or "private",
            project=merged.get("project"),
        )
        item_id = str(row["event_id"])
        fields = self._content_fields(
            content_payload,
            row,
            item_id=item_id,
            root_id=str(parent["version_root_id"]),
            supersedes_id=target_id,
            status="pending" if scope == "core" else "active",
            text=merged["text"],
            gist_text=merged.get("gist_text"),
            fidelity=merged.get("fidelity") or parent["fidelity"],
            scope=scope,
            category=category,
            kind=kind,
            tags=merged.get("tags"),
            project=merged.get("project"),
            visibility=merged.get("visibility"),
            canonical_key=merged.get("canonical_key"),
            source=payload.source,
            derived_from=merged.get("derived_from"),
        )
        self._insert_item(fields)
        self._insert_derivations(item_id, merged.get("derived_from") or [])
        if scope == "core":
            self._reject_other_pending(str(parent["version_root_id"]), item_id, int(row["seq"]))
        else:
            self._update_item(target_id, status="superseded", updated_event_seq=int(row["seq"]))
        self._index_item(item_id)
        return item_id

    def _merged_patch(self, parent: sqlite3.Row, patch: dict[str, Any]) -> dict[str, Any]:
        derived = self._derivations_for(str(parent["item_id"]))
        return {
            "text": patch.get("text", parent["text"]),
            "occurred_at": patch.get("occurred_at", parent["occurred_at"]),
            "valid_from": patch.get("valid_from", parent["valid_from"]),
            "valid_to": patch.get("valid_to", parent["valid_to"]),
            "time_precision": patch.get("time_precision", parent["time_precision"]),
            "time_phrase": patch.get("time_phrase", parent["time_phrase"]),
            "importance": patch.get("importance", parent["importance"]),
            "emotional_salience": patch.get("emotional_salience", parent["emotional_salience"]),
            "pinned": bool(patch.get("pinned", parent["pinned"])),
            "confidence": patch.get("confidence", parent["confidence"]),
            "sensitivity": patch.get("sensitivity", parent["sensitivity"]),
            "tags": patch.get("tags", json.loads(parent["tags_json"] or "[]")),
            "canonical_key": patch.get("canonical_key", parent["canonical_key"]),
            "source": patch.get("source", json.loads(parent["source_json"] or "{}")),
            "gist_text": patch.get("gist_text", parent["gist_text"]),
            "fidelity": patch.get("fidelity", parent["fidelity"]),
            "visibility": patch.get("visibility", parent["visibility"]),
            "project": patch.get("project", parent["project"]),
            "derived_from": patch.get("derived_from", derived),
        }

    def _apply_review(self, row: sqlite3.Row, payload_dict: dict[str, Any]) -> str:
        payload = ReviewPayload.model_validate(payload_dict)
        target_id = str(row["target_id"] or "")
        target = self._require_item(target_id)
        if target["status"] == "purged":
            return target_id
        if target["status"] != "pending":
            raise InvalidState(f"only pending memories can be reviewed, got {target['status']}")
        if payload.decision == "approve":
            if self._duplicate_key(
                str(target["scope"]),
                target["canonical_key"],
                exclude_root=str(target["version_root_id"]),
            ):
                raise DuplicateKey("cannot approve: another active memory uses the same canonical_key")
            self._update_item(target_id, status="active", updated_event_seq=int(row["seq"]))
            parent_id = target["supersedes_id"]
            if parent_id:
                parent = self._get_item_row(str(parent_id))
                if parent is not None and parent["status"] in {"active", "pending"}:
                    self._update_item(str(parent_id), status="superseded", updated_event_seq=int(row["seq"]))
            self._index_item(target_id)
        else:
            self._update_item(target_id, status="rejected", updated_event_seq=int(row["seq"]))
            self._delete_fts(target_id)
        return target_id

    def _apply_gistify(self, row: sqlite3.Row, payload_dict: dict[str, Any]) -> str:
        payload = GistifyPayload.model_validate(payload_dict)
        target_id = str(row["target_id"] or "")
        target = self._require_item(target_id)
        if target["status"] == "purged":
            return target_id
        root_id = str(target["version_root_id"])
        for item in self._chain_items(root_id):
            if item["status"] == "purged":
                continue
            if item["canonical_key"] == PERSONALITY_CARD_KEY and not payload.force:
                continue
            item_id = str(item["item_id"])
            gist = payload.gist_by_item_id.get(item_id, payload.gist_text)
            self._update_item(
                item_id,
                gist_text=gist,
                fidelity=payload.fidelity,
                updated_event_seq=int(row["seq"]),
            )
            self._index_item(item_id)
        self._mark_derived_stale([item["item_id"] for item in self._chain_items(root_id)], int(row["seq"]))
        return target_id

    def _apply_restore(self, row: sqlite3.Row, payload_dict: dict[str, Any]) -> str:
        target_id = str(row["target_id"] or "")
        target = self._require_item(target_id)
        if target["status"] == "purged":
            return target_id
        root_id = str(target["version_root_id"])
        for item in self._chain_items(root_id):
            if item["status"] == "purged":
                continue
            item_id = str(item["item_id"])
            if not item["text"]:
                continue
            self._update_item(item_id, fidelity="full", updated_event_seq=int(row["seq"]))
            self._index_item(item_id)
        return target_id

    def _apply_archive(self, row: sqlite3.Row, payload_dict: dict[str, Any]) -> str:
        payload = ArchivePayload.model_validate(payload_dict)
        target_id = str(row["target_id"] or "")
        target = self._require_item(target_id)
        if target["status"] == "purged":
            return target_id
        if target["status"] == "active":
            self._update_item(
                target_id,
                status="archived",
                archived_at=payload.as_of or row["recorded_at"],
                updated_event_seq=int(row["seq"]),
            )
            self._index_item(target_id)
        return target_id

    def _apply_forget(self, row: sqlite3.Row, payload_dict: dict[str, Any]) -> str:
        payload = ForgetPayload.model_validate(payload_dict)
        target_id = str(row["target_id"] or "")
        target = self._require_item(target_id)
        if payload.granularity == "chain":
            ids = self._chain_ids(str(target["version_root_id"]))
        else:
            ids = [target_id]
        deleted: set[str] = set()
        for item_id in ids:
            item = self._get_item_row(item_id)
            if item is None or item["status"] == "purged":
                continue
            self._update_item(item_id, status="deleted", updated_event_seq=int(row["seq"]))
            self._delete_fts(item_id)
            self.conn.execute("DELETE FROM memory_vectors WHERE item_id=?", (item_id,))
            deleted.add(item_id)
        self._cascade_forget(deleted, int(row["seq"]))
        return target_id

    def _apply_purge(self, row: sqlite3.Row, payload_dict: dict[str, Any]) -> str:
        payload = PurgePayload.model_validate(payload_dict)
        target_id = str(row["target_id"] or "")
        target = self._get_item_row(target_id)
        if target is None:
            raise InvalidTarget(f"memory item not found: {target_id}")
        root_id = str(payload.root_id or target["version_root_id"])
        ids = self._chain_ids(root_id)
        if not ids:
            ids = [target_id]
        for item_id in ids:
            self._update_item(
                item_id,
                status="purged",
                text=None,
                gist_text=None,
                fidelity="gist",
                updated_event_seq=int(row["seq"]),
            )
            self._delete_fts(item_id)
        vector_placeholders = ",".join("?" for _ in ids)
        self.conn.execute(
            f"DELETE FROM memory_vectors WHERE item_id IN ({vector_placeholders})",
            ids,
        )
        placeholders = ",".join("?" for _ in ids)
        self.conn.execute(
            f"DELETE FROM memory_derivations WHERE derived_id IN ({placeholders}) OR source_id IN ({placeholders})",
            [*ids, *ids],
        )
        content_rows = self.conn.execute(
            f"SELECT * FROM memory_events WHERE event_id IN ({placeholders})",
            ids,
        ).fetchall()
        for event in content_rows:
            if event["event_type"] not in CONTENT_TYPES or event["payload_json"] is None:
                continue
            item = self._get_item_row(str(event["event_id"]))
            stub = {
                "purged": True,
                "root_id": root_id,
                "item_id": event["event_id"],
                "scope": event["scope"],
                "category": event["category"],
                "kind": event["kind"],
                "supersedes_id": item["supersedes_id"] if item is not None else None,
                "event_type": event["event_type"],
            }
            self.conn.execute(
                "UPDATE memory_events SET payload_json=NULL, purged_json=? WHERE seq=?",
                (json.dumps(stub, ensure_ascii=False), int(event["seq"])),
            )
        return target_id

    def _apply_reinforce(self, row: sqlite3.Row, payload_dict: dict[str, Any]) -> None:
        payload = ReinforcePayload.model_validate(payload_dict)
        for item_id in dict.fromkeys(payload.item_ids):
            item = self._get_item_row(item_id)
            if item is None:
                continue
            self.conn.execute(
                "UPDATE memory_items SET recall_count=recall_count+1, last_recalled_at=? WHERE item_id=?",
                (payload.as_of, item_id),
            )
        return None

    def _apply_reflect(self, row: sqlite3.Row, payload_dict: dict[str, Any]) -> str:
        payload = ReflectPayload.model_validate(payload_dict)
        scope, category, kind = row["scope"], row["category"], row["kind"]
        validate_classification(scope, category, kind, payload.canonical_key)
        self._require_source(payload.source)
        if scope == "core":
            self._require_core_confirmation(payload)
        if self._duplicate_key(str(scope), payload.canonical_key):
            raise DuplicateKey(f"active memory already uses key {payload.canonical_key!r} in scope {scope!r}")
        item_id = str(row["event_id"])
        fields = self._content_fields(
            payload,
            row,
            item_id=item_id,
            root_id=item_id,
            supersedes_id=None,
            status="pending" if scope == "core" else "active",
            scope=scope,
            category=category,
            kind=kind,
        )
        self._insert_item(fields)
        self._insert_derivations(item_id, payload.derived_from)
        self._index_item(item_id)
        return item_id

    def _apply_diary_publish(self, row: sqlite3.Row, payload_dict: dict[str, Any]) -> str:
        payload = DiaryPublishPayload.model_validate(payload_dict)
        item_id = str(row["event_id"])
        create_payload = CreatePayload(
            text=payload.render_text(),
            occurred_at=payload.date,
            time_precision="day",
            tags=payload.tags + ["diary", payload.project],
            source=payload.source,
            project=payload.project,
            visibility=payload.visibility,
        )
        fields = self._content_fields(
            create_payload,
            row,
            item_id=item_id,
            root_id=item_id,
            supersedes_id=None,
            status="active",
            scope="diary",
            category="project",
            kind="diary",
            project=payload.project,
            visibility=payload.visibility,
        )
        self._insert_item(fields)
        self._index_item(item_id)
        return item_id

    # -- public write methods ---------------------------------------------------

    def create(
        self,
        *,
        scope: str,
        category: str,
        kind: str,
        text: str,
        source: dict[str, Any] | None = None,
        session_id: str | None = None,
        **kwargs: Any,
    ) -> EventResult:
        payload = {"text": text, "source": source or {"client": "cli"}, **kwargs}
        return self.append_event(
            EventType.CREATE,
            payload,
            scope=scope,
            category=category,
            kind=kind,
            session_id=session_id,
        )

    def update(
        self,
        target_id: str,
        patch: dict[str, Any],
        *,
        expected_version: int | None = None,
        source: dict[str, Any] | None = None,
        user_confirmed: bool = False,
        confirmation_message_id: str | None = None,
        session_id: str | None = None,
    ) -> EventResult:
        target = self._require_item(target_id)
        pending = [
            str(row[0])
            for row in self.conn.execute(
                "SELECT item_id FROM memory_items WHERE version_root_id=? AND status='pending' AND item_id<>?",
                (target["version_root_id"], target_id),
            ).fetchall()
        ]
        payload = {
            "patch": patch,
            "expected_version": expected_version,
            "source": source or {"client": "cli"},
            "user_confirmed": user_confirmed,
            "confirmation_message_id": confirmation_message_id,
            "auto_rejected_pending_ids": pending,
        }
        return self.append_event(
            EventType.UPDATE,
            payload,
            scope=target["scope"],
            category=target["category"],
            kind=target["kind"],
            target_id=target_id,
            session_id=session_id,
        )

    def review(
        self,
        target_id: str,
        *,
        approve: bool,
        reviewer: str = "local-user",
        reason: str | None = None,
    ) -> EventResult:
        payload = {
            "decision": "approve" if approve else "reject",
            "reviewer": reviewer,
            "reviewed_at": format_rfc3339(self._now()),
            "reason": reason,
        }
        return self.append_event(EventType.REVIEW, payload, target_id=target_id)

    def gistify(
        self,
        target_id: str,
        gist_text: str,
        *,
        fidelity: str = "summary",
        gist_by_item_id: dict[str, str] | None = None,
        force: bool = False,
    ) -> EventResult:
        target = self._require_item(target_id)
        payload = {
            "gist_text": gist_text,
            "gist_by_item_id": gist_by_item_id or {},
            "fidelity": fidelity,
            "force": force,
        }
        return self.append_event(
            EventType.GISTIFY,
            payload,
            scope=target["scope"],
            category=target["category"],
            kind=target["kind"],
            target_id=target_id,
        )

    def restore(self, target_id: str, *, reason: str | None = None) -> EventResult:
        target = self._require_item(target_id)
        return self.append_event(
            EventType.RESTORE,
            {"reason": reason},
            scope=target["scope"],
            category=target["category"],
            kind=target["kind"],
            target_id=target_id,
        )

    def archive(self, target_id: str, *, as_of: str | None = None, idempotency_key: str | None = None) -> EventResult:
        target = self._require_item(target_id)
        return self.append_event(
            EventType.ARCHIVE,
            {"as_of": as_of, "idempotency_key": idempotency_key or uuid7()},
            scope=target["scope"],
            category=target["category"],
            kind=target["kind"],
            target_id=target_id,
        )

    def forget(
        self,
        target_id: str,
        *,
        granularity: str = "chain",
        reason: str | None = None,
    ) -> EventResult:
        target = self._require_item(target_id)
        return self.append_event(
            EventType.FORGET,
            {"granularity": granularity, "reason": reason},
            scope=target["scope"],
            category=target["category"],
            kind=target["kind"],
            target_id=target_id,
        )

    def purge(self, target_id: str, *, reason: str | None = None) -> EventResult:
        target = self._require_item(target_id)
        root = str(target["version_root_id"])
        items = self._chain_items(root)
        invalid = [item["item_id"] for item in items if item["status"] not in {"deleted", "purged"}]
        if invalid:
            raise InvalidState("purge requires the whole chain to be deleted first; run steelhead forget")
        return self.append_event(
            EventType.PURGE,
            {"root_id": root, "reason": reason, "purged_at": format_rfc3339(self._now())},
            target_id=target_id,
        )

    def reinforce(self, item_ids: Sequence[str], *, as_of: str | None = None, session_id: str | None = None) -> EventResult:
        return self.append_event(
            EventType.REINFORCE,
            {"item_ids": list(item_ids), "as_of": as_of or format_rfc3339(self._now())},
            session_id=session_id,
        )

    def reflect(
        self,
        *,
        scope: str,
        category: str,
        kind: str,
        text: str,
        source: dict[str, Any] | None = None,
        derived_from: list[str] | None = None,
        conversation_id: str | None = None,
        session_id: str | None = None,
        **kwargs: Any,
    ) -> EventResult:
        payload = {
            "text": text,
            "source": source or {"client": "cli"},
            "derived_from": derived_from or [],
            "conversation_id": conversation_id,
            **kwargs,
        }
        return self.append_event(
            EventType.REFLECT,
            payload,
            scope=scope,
            category=category,
            kind=kind,
            session_id=session_id,
        )

    def publish_diary(
        self,
        *,
        project: str,
        date: str,
        title: str,
        summary: str,
        decisions: list[str] | None = None,
        blockers: list[str] | None = None,
        next_steps: list[str] | None = None,
        tags: list[str] | None = None,
        visibility: str = "chat",
        source: dict[str, Any] | None = None,
        session_id: str | None = None,
    ) -> EventResult:
        payload = {
            "project": project,
            "date": date,
            "title": title,
            "summary": summary,
            "decisions": decisions or [],
            "blockers": blockers or [],
            "next_steps": next_steps or [],
            "tags": tags or [],
            "visibility": visibility,
            "source": source or {"client": "cli", "type": "diary"},
        }
        return self.append_event(
            EventType.DIARY_PUBLISH,
            payload,
            scope="diary",
            category="project",
            kind="diary",
            session_id=session_id,
        )

    # -- reads ------------------------------------------------------------------

    def _item_to_dict(self, row: sqlite3.Row, *, raw: bool = False) -> dict[str, Any]:
        data = dict(row)
        data["tags"] = json.loads(data.pop("tags_json") or "[]")
        data["source"] = json.loads(data.pop("source_json") or "{}")
        data["pinned"] = bool(data["pinned"])
        if not raw and data["fidelity"] != "full":
            data["text"] = None
        data["content"] = data["text"] if data["fidelity"] == "full" and not raw else data["gist_text"]
        if raw:
            data["content"] = data["text"]
        return data

    def get_item(self, item_id: str, *, raw: bool = False) -> dict[str, Any]:
        return self._item_to_dict(self._require_item(item_id), raw=raw)

    def history(
        self,
        item_id: str,
        *,
        raw: bool = False,
        diary_visibility: str | None = None,
    ) -> list[dict[str, Any]]:
        target = self._require_item(item_id)
        items = [
            self._item_to_dict(item, raw=raw)
            for item in self._chain_items(str(target["version_root_id"]))
        ]
        if diary_visibility is not None:
            items = [
                item
                for item in items
                if item["scope"] != "diary" or item["visibility"] == diary_visibility
            ]
        return items

    def pending_reviews(self) -> list[dict[str, Any]]:
        rows = self.conn.execute(
            "SELECT * FROM memory_items WHERE status='pending' ORDER BY created_event_seq"
        ).fetchall()
        return [self._item_to_dict(row) for row in rows]

    def search(
        self,
        query: str,
        *,
        scopes: Sequence[str],
        category: str | None = None,
        project: str | None = None,
        start_ms: int | None = None,
        end_ms: int | None = None,
        include_archived: bool = False,
        limit: int = 20,
        now_ms: int | None = None,
        diary_visibility: str | None = None,
    ) -> list[dict[str, Any]]:
        if not scopes:
            return []
        statuses = ["active"]
        if include_archived:
            statuses.append("archived")
        scope_ph = ",".join("?" for _ in scopes)
        status_ph = ",".join("?" for _ in statuses)
        conditions = [
            f"i.scope IN ({scope_ph})",
            f"i.status IN ({status_ph})",
        ]
        params: list[Any] = [*scopes, *statuses]
        if category:
            conditions.append("i.category=?")
            params.append(category)
        if project:
            conditions.append("i.project=?")
            params.append(project)
        if diary_visibility is not None:
            conditions.append("(i.scope <> 'diary' OR i.visibility = ?)")
            params.append(diary_visibility)
        if start_ms is not None:
            conditions.append("COALESCE(i.occurred_end_ms, i.occurred_ms, i.sort_ms)>=?")
            params.append(start_ms)
        if end_ms is not None:
            conditions.append("COALESCE(i.occurred_ms, i.sort_ms)<=?")
            params.append(end_ms)
        where = " AND ".join(conditions)
        match = build_match_query(query) if self.fts_enabled and not is_single_character_query(query) else None
        if match:
            sql = (
                "SELECT i.*, bm25(memory_fts) AS rank FROM memory_fts f "
                "JOIN memory_items i ON i.item_id=f.item_id "
                f"WHERE memory_fts MATCH ? AND {where} "
                "ORDER BY rank ASC, i.sort_ms DESC, i.updated_event_seq DESC LIMIT ?"
            )
            args: list[Any] = [match, *params, limit]
        else:
            pattern = "%" + escape_like(query) + "%"
            like_conditions = conditions + [
                "COALESCE(CASE WHEN i.fidelity='full' THEN i.text ELSE i.gist_text END,'') LIKE ? ESCAPE '\\'"
            ]
            sql = (
                "SELECT i.*, NULL AS rank FROM memory_items i "
                f"WHERE {' AND '.join(like_conditions)} "
                "ORDER BY i.sort_ms DESC, i.updated_event_seq DESC LIMIT ?"
            )
            args = [*params, pattern, limit]
        rows = self.conn.execute(sql, args).fetchall()
        return [self._item_to_dict(row) | {"rank": row["rank"]} for row in rows]

    def timeline(
        self,
        *,
        scopes: Sequence[str],
        start_ms: int | None = None,
        end_ms: int | None = None,
        category: str | None = None,
        project: str | None = None,
        include_archived: bool = False,
        limit: int = 50,
        diary_visibility: str | None = None,
    ) -> list[dict[str, Any]]:
        if not scopes:
            return []
        statuses = ["active"] + (["archived"] if include_archived else [])
        scope_ph = ",".join("?" for _ in scopes)
        status_ph = ",".join("?" for _ in statuses)
        sql = (
            "SELECT * FROM memory_items "
            f"WHERE scope IN ({scope_ph}) AND status IN ({status_ph})"
        )
        args: list[Any] = [*scopes, *statuses]
        if start_ms is not None:
            sql += " AND COALESCE(occurred_end_ms, occurred_ms, sort_ms)>=?"
            args.append(start_ms)
        if end_ms is not None:
            sql += " AND COALESCE(occurred_ms, sort_ms)<=?"
            args.append(end_ms)
        if category:
            sql += " AND category=?"
            args.append(category)
        if project:
            sql += " AND project=?"
            args.append(project)
        if diary_visibility is not None:
            sql += " AND (scope <> 'diary' OR visibility = ?)"
            args.append(diary_visibility)
        sql += " ORDER BY sort_ms DESC, updated_event_seq DESC LIMIT ?"
        args.append(limit)
        return [self._item_to_dict(row) for row in self.conn.execute(sql, args).fetchall()]

    # -- rebuild, doctor, backup ------------------------------------------------

    def rebuild(self) -> dict[str, int]:
        with self._tx("EXCLUSIVE"):
            self.conn.execute("DELETE FROM memory_items")
            self.conn.execute("DELETE FROM memory_fts")
            self.conn.execute("DELETE FROM memory_derivations")
            self.conn.execute("DELETE FROM memory_vectors")
            events = self.conn.execute("SELECT * FROM memory_events ORDER BY seq").fetchall()
            for event in events:
                self._apply_event(event)
            content_count = int(
                self.conn.execute(
                    f"SELECT count(*) FROM memory_events WHERE event_type IN ({','.join('?' for _ in CONTENT_TYPES)})",
                    tuple(CONTENT_TYPES),
                ).fetchone()[0]
            )
            item_count = int(self.conn.execute("SELECT count(*) FROM memory_items").fetchone()[0])
            if content_count != item_count:
                raise DatabaseIntegrity(f"rebuild mismatch: {content_count} content events, {item_count} items")
            self.conn.execute(
                "INSERT INTO meta(key,value) VALUES('last_rebuild_at', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (format_rfc3339(self._now()),),
            )
        return {
            "events": len(events),
            "items": item_count,
            "fts": int(self.conn.execute("SELECT count(*) FROM memory_fts").fetchone()[0]),
            "derivations": int(self.conn.execute("SELECT count(*) FROM memory_derivations").fetchone()[0]),
        }

    def doctor(self) -> dict[str, Any]:
        report = healthcheck(self.conn)
        issues: list[dict[str, str]] = []

        def issue(code: str, detail: str) -> None:
            issues.append({"code": code, "detail": detail})

        for row in self.conn.execute("SELECT * FROM memory_items").fetchall():
            try:
                validate_classification(row["scope"], row["category"], row["kind"], row["canonical_key"])
            except SteelheadError as exc:
                issue("INVALID_CLASSIFICATION", f"{row['item_id']}: {exc}")
            if row["status"] == "purged" and (row["text"] or row["gist_text"]):
                issue("PURGED_TEXT_REMAINS", str(row["item_id"]))
            expected_terms = ""
            if row["status"] not in {"deleted", "purged", "rejected", "stale"}:
                source_text = row["text"] if row["fidelity"] == "full" else row["gist_text"]
                expected_terms = terms_for(None if source_text is None else str(source_text))
            actual = self.conn.execute(
                "SELECT terms FROM memory_fts WHERE item_id=?",
                (row["item_id"],),
            ).fetchone()
            actual_terms = str(actual["terms"]) if actual else ""
            if expected_terms != actual_terms:
                issue("FTS_MISMATCH", f"{row['item_id']}: expected {expected_terms!r}, got {actual_terms!r}")

        for row in self.conn.execute(
            "SELECT scope, canonical_key, count(*) AS n FROM memory_items "
            "WHERE status='active' AND canonical_key IS NOT NULL GROUP BY scope, canonical_key HAVING n>1"
        ).fetchall():
            issue("DUPLICATE_ACTIVE_KEY", f"{row['scope']}/{row['canonical_key']}: {row['n']}")

        for row in self.conn.execute(
            "SELECT d.derived_id, d.source_id FROM memory_derivations d "
            "LEFT JOIN memory_items i ON i.item_id=d.derived_id "
            "LEFT JOIN memory_items s ON s.item_id=d.source_id "
            "WHERE i.item_id IS NULL OR s.item_id IS NULL"
        ).fetchall():
            issue("ORPHAN_DERIVATION", f"{row['derived_id']} <- {row['source_id']}")

        for row in self.conn.execute(
            "SELECT event_id, target_id FROM memory_events WHERE target_id IS NOT NULL"
        ).fetchall():
            if self._get_item_row(str(row["target_id"])) is None:
                issue("DANGLING_TARGET", f"{row['event_id']} -> {row['target_id']}")

        cutoff = to_ms(self._now()) - self.review_delay_hours * 3600 * 1000
        for row in self.conn.execute(
            "SELECT item_id, recorded_ms FROM memory_items WHERE status='pending' AND recorded_ms<?",
            (cutoff,),
        ).fetchall():
            issue("PENDING_REVIEW_OVERDUE", str(row["item_id"]))

        content_count = int(
            self.conn.execute(
                f"SELECT count(*) FROM memory_events WHERE event_type IN ({','.join('?' for _ in CONTENT_TYPES)})",
                tuple(CONTENT_TYPES),
            ).fetchone()[0]
        )
        item_count = int(self.conn.execute("SELECT count(*) FROM memory_items").fetchone()[0])
        if content_count != item_count:
            issue("CONTENT_ITEM_MISMATCH", f"{content_count} content events vs {item_count} items")

        report["issues"] = issues
        report["ok"] = bool(report["ok"] and not issues)
        report["counts"] = {
            "memory_events": int(self.conn.execute("SELECT count(*) FROM memory_events").fetchone()[0]),
            "memory_items": item_count,
            "memory_fts": int(self.conn.execute("SELECT count(*) FROM memory_fts").fetchone()[0]),
            "memory_derivations": int(self.conn.execute("SELECT count(*) FROM memory_derivations").fetchone()[0]),
        }
        return report

    def enqueue_task(self, task_type: str, payload: dict[str, Any], *, target_id: str | None = None) -> str:
        task_id = uuid7()
        now = format_rfc3339(self._now())
        with self._tx():
            self.conn.execute(
                "INSERT INTO maintenance_tasks(task_id, task_type, target_id, status, payload_json, created_at) "
                "VALUES(?,?,?,?,?,?)",
                (task_id, task_type, target_id, "pending", json.dumps(payload, ensure_ascii=False), now),
            )
        return task_id

    def get_task(self, task_id: str) -> dict[str, Any]:
        row = self.conn.execute("SELECT * FROM maintenance_tasks WHERE task_id=?", (task_id,)).fetchone()
        if row is None:
            raise NotFound(f"maintenance task not found: {task_id}")
        return self._task_to_dict(row)

    @staticmethod
    def _task_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        data = dict(row)
        data["payload"] = json.loads(data.pop("payload_json") or "{}")
        if data.get("result_json"):
            data["result"] = json.loads(data["result_json"])
        if data.get("error_json"):
            data["error"] = json.loads(data["error_json"])
        return data

    def claim_task(self) -> dict[str, Any] | None:
        with self._tx():
            row = self.conn.execute(
                "SELECT * FROM maintenance_tasks WHERE status='pending' ORDER BY created_at, task_id LIMIT 1"
            ).fetchone()
            if row is None:
                return None
            now = format_rfc3339(self._now())
            self.conn.execute(
                "UPDATE maintenance_tasks SET status='claimed', claimed_at=? WHERE task_id=?",
                (now, row["task_id"]),
            )
            return self.get_task(str(row["task_id"]))

    def submit_task(self, task_id: str, result: dict[str, Any] | None = None, *, error: str | None = None) -> dict[str, Any]:
        task = self.get_task(task_id)
        if task["status"] not in {"pending", "claimed"}:
            raise InvalidState(f"maintenance task is already {task['status']}")
        now = format_rfc3339(self._now())
        status = "failed" if error else "completed"
        with self._tx():
            self.conn.execute(
                "UPDATE maintenance_tasks SET status=?, result_json=?, error_json=?, completed_at=? WHERE task_id=?",
                (
                    status,
                    json.dumps(result, ensure_ascii=False) if result is not None else None,
                    json.dumps({"message": error}, ensure_ascii=False) if error else None,
                    now,
                    task_id,
                ),
            )
        return self.get_task(task_id)

    def requeue_task(self, task_id: str) -> dict[str, Any]:
        task = self.get_task(task_id)
        if task["status"] != "failed":
            raise InvalidState(f"only failed maintenance tasks can be requeued, got {task['status']}")
        with self._tx():
            self.conn.execute(
                "UPDATE maintenance_tasks SET status='pending', result_json=NULL, error_json=NULL, "
                "claimed_at=NULL, completed_at=NULL WHERE task_id=?",
                (task_id,),
            )
        return self.get_task(task_id)

    def list_tasks(self, *, status: str | None = None) -> list[dict[str, Any]]:
        if status:
            rows = self.conn.execute(
                "SELECT * FROM maintenance_tasks WHERE status=? ORDER BY created_at",
                (status,),
            ).fetchall()
        else:
            rows = self.conn.execute("SELECT * FROM maintenance_tasks ORDER BY created_at").fetchall()
        return [self._task_to_dict(row) for row in rows]

    def health(self) -> dict[str, Any]:
        return healthcheck(self.conn)

    def stats(self) -> dict[str, int]:
        result: dict[str, int] = {}
        for table in ("memory_events", "memory_items", "memory_derivations", "memory_fts", "maintenance_tasks"):
            result[table] = int(self.conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0])
        return result

    def rebuild_fts(self) -> int:
        with self._tx():
            self.conn.execute("DELETE FROM memory_fts")
            rows = self.conn.execute("SELECT item_id FROM memory_items ORDER BY created_event_seq").fetchall()
            for row in rows:
                self._index_item(str(row[0]))
            return int(self.conn.execute("SELECT count(*) FROM memory_fts").fetchone()[0])

    def backup(self, destination: str | Path) -> Path:
        return db_backup(self.conn, destination)

    def export_events(self, destination: str | Path) -> Path:
        path = Path(destination)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8") as handle:
            for row in self.conn.execute("SELECT * FROM memory_events ORDER BY seq"):
                handle.write(json.dumps(dict(row), ensure_ascii=False) + "\n")
        return path


def payload_scope(payload: Any) -> str | None:
    return getattr(payload, "scope", None)


def payload_category(payload: Any) -> str | None:
    return getattr(payload, "category", None)


def payload_kind(payload: Any) -> str | None:
    return getattr(payload, "kind", None)
