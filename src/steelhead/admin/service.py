"""Read models and governance actions for the web admin console.

AdminService talks to the same Store as MCP and CLI. Every write goes through a
Store event method, so the console never edits materialized views directly.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from ..backup import create_backup, prune_backups
from ..oss_backup import prune_remote, upload_backup
from ..config import Settings
from ..errors import InvalidState, NotFound, PolicyProtected, SteelheadError, ValidationFailure
from ..fts import escape_like
from ..store import EventResult, Store
from ..taxonomy import PERSONALITY_CARD_KEY
from ..timeutil import UTC, format_ms, format_rfc3339, parse_rfc3339, to_ms

HIGH_IMPORTANCE = 0.8
MAX_PAGE_SIZE = 100
SORTS = {
    "recent": "sort_ms DESC, updated_event_seq DESC",
    "importance": "importance DESC, sort_ms DESC",
    "updated": "updated_event_seq DESC",
}
DOCTOR_REPORT_KEY = "admin_doctor_report"
DOCTOR_AT_KEY = "admin_doctor_at"
MASKED_TEXT = "（原文已梗概化，需显式揭示）"


class AdminService:
    def __init__(self, store: Store, settings: Settings):
        self.store = store
        self.settings = settings
        self.tz = ZoneInfo(settings.timezone)

    # -- helpers ----------------------------------------------------------------

    def _now(self) -> datetime:
        return self.store._now()

    def _now_ms(self) -> int:
        return to_ms(self._now())

    def _paging(self, page: int, page_size: int | None) -> tuple[int, int, int]:
        size = int(page_size or self.settings.admin_page_size)
        size = max(1, min(size, MAX_PAGE_SIZE))
        current = max(1, int(page or 1))
        return current, size, (current - 1) * size

    def _item(self, row) -> dict[str, Any]:
        return self.store._item_to_dict(row)

    def _require(self, item_id: str) -> dict[str, Any]:
        row = self.store.conn.execute("SELECT * FROM memory_items WHERE item_id=?", (item_id,)).fetchone()
        if row is None:
            raise NotFound(f"memory item not found: {item_id}")
        return self._item(row)

    def _meta(self, key: str) -> str | None:
        row = self.store.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return str(row[0]) if row else None

    def _result(self, action: str, item_id: str | None, event: EventResult, message: str) -> dict[str, Any]:
        return {
            "ok": True,
            "action": action,
            "item_id": item_id,
            "event_id": event.event_id,
            "event_seq": event.seq,
            "message": message,
        }

    def _protections(self, item: dict[str, Any]) -> dict[str, Any]:
        reasons: list[str] = []
        if item.get("pinned"):
            reasons.append("pinned")
        if item.get("category") == "personality":
            reasons.append("personality")
        if float(item.get("importance") or 0.0) >= HIGH_IMPORTANCE:
            reasons.append("high_importance")
        return {
            "reasons": reasons,
            "archive_requires_force": bool(reasons),
            "gistify_requires_force": item.get("canonical_key") == PERSONALITY_CARD_KEY,
        }

    def _actions(self, item: dict[str, Any], chain: list[dict[str, Any]], has_raw: bool) -> dict[str, bool]:
        status = item["status"]
        live = [entry for entry in chain if entry["status"] != "purged"]
        all_full = all(entry["fidelity"] == "full" for entry in live)
        return {
            "archive": status == "active",
            "gistify": status not in {"pending", "rejected", "deleted", "purged"},
            "restore": bool(live) and not all_full and status not in {"deleted", "purged"},
            "forget": status not in {"deleted", "purged"},
            "purge": status in {"deleted", "purged"},
            "review": status == "pending",
            "reveal": has_raw,
        }

    def _sources_of(self, item_id: str) -> list[dict[str, Any]]:
        rows = self.store.conn.execute(
            "SELECT * FROM memory_items WHERE item_id IN "
            "(SELECT source_id FROM memory_derivations WHERE derived_id=?) ORDER BY sort_ms DESC",
            (item_id,),
        ).fetchall()
        return [self._item(row) for row in rows]

    def _derived_from(self, item_id: str) -> list[dict[str, Any]]:
        rows = self.store.conn.execute(
            "SELECT * FROM memory_items WHERE item_id IN "
            "(SELECT derived_id FROM memory_derivations WHERE source_id=?) ORDER BY sort_ms DESC",
            (item_id,),
        ).fetchall()
        return [self._item(row) for row in rows]

    def _events_for(self, item_ids: Iterable[str]) -> list[dict[str, Any]]:
        ids = list(dict.fromkeys(item_ids))
        if not ids:
            return []
        placeholders = ",".join("?" for _ in ids)
        rows = self.store.conn.execute(
            f"SELECT * FROM memory_events WHERE event_id IN ({placeholders}) OR target_id IN ({placeholders}) "
            "ORDER BY seq DESC",
            [*ids, *ids],
        ).fetchall()
        masked = self._masked_item_ids()
        return [self._event(row, masked) for row in rows]

    def _masked_item_ids(self) -> set[str]:
        rows = self.store.conn.execute("SELECT item_id FROM memory_items WHERE fidelity<>'full'").fetchall()
        return {str(row[0]) for row in rows}

    def _event(self, row, masked: set[str] | None = None) -> dict[str, Any]:
        payload_json = row["payload_json"]
        purged = payload_json is None
        summary = ""
        payload: dict[str, Any] | None = None
        if payload_json:
            try:
                payload = json.loads(payload_json)
            except json.JSONDecodeError:
                payload = {}
            if not isinstance(payload, dict):
                payload = {"value": payload}
            hide_raw = bool(masked) and {str(row["event_id"]), str(row["target_id"] or "")} & masked
            if hide_raw and payload.get("text"):
                payload["text"] = MASKED_TEXT
            for key in ("text", "gist_text", "reason", "title"):
                if payload.get(key):
                    summary = MASKED_TEXT if (hide_raw and key == "text") else str(payload[key])
                    break
            else:
                summary = json.dumps(payload, ensure_ascii=False)
        return {
            "seq": int(row["seq"]),
            "event_id": str(row["event_id"]),
            "event_type": str(row["event_type"]),
            "scope": row["scope"],
            "category": row["category"],
            "kind": row["kind"],
            "target_id": row["target_id"],
            "session_id": row["session_id"],
            "recorded_at": str(row["recorded_at"]),
            "purged": purged,
            "summary": summary[:200],
            "payload": payload,
        }

    # -- reads ------------------------------------------------------------------

    def status_counts(self) -> dict[str, int]:
        counts = {
            "active": 0,
            "pending": 0,
            "rejected": 0,
            "superseded": 0,
            "archived": 0,
            "stale": 0,
            "deleted": 0,
            "purged": 0,
        }
        for row in self.store.conn.execute("SELECT status, count(*) AS n FROM memory_items GROUP BY status"):
            counts[str(row["status"])] = int(row["n"])
        return counts

    def dashboard(self) -> dict[str, Any]:
        counts = self.status_counts()
        cutoff = self._now_ms() - self.settings.core_review_delay_hours * 3600 * 1000
        overdue = int(
            self.store.conn.execute(
                "SELECT count(*) FROM memory_items WHERE status='pending' AND recorded_ms<?",
                (cutoff,),
            ).fetchone()[0]
        )
        tasks = self.maintenance_tasks()["counts"]
        doctor = self.doctor()
        backups = self.backups()

        attention: list[dict[str, Any]] = []
        if counts["pending"]:
            attention.append(
                {"label": f"{counts['pending']} 条待审批", "detail": "core 候选等待人工决定", "href": "/reviews"}
            )
        if overdue:
            attention.append(
                {
                    "label": f"{overdue} 条审批超时",
                    "detail": f"超过 {self.settings.core_review_delay_hours} 小时未处理",
                    "href": "/reviews",
                }
            )
        if doctor["report"] is None:
            attention.append({"label": "尚未运行体检", "detail": "建议运行一次完整性检查", "href": "/doctor"})
        elif not doctor["report"].get("ok"):
            attention.append(
                {
                    "label": f"体检发现 {len(doctor['report'].get('issues', []))} 个问题",
                    "detail": "查看检查项与建议",
                    "href": "/doctor",
                }
            )
        if tasks["failed"]:
            attention.append(
                {"label": f"{tasks['failed']} 个维护任务失败", "detail": "可重新排队", "href": "/maintenance"}
            )
        if backups["count"] == 0:
            attention.append({"label": "还没有备份", "detail": "建议立即创建一次备份", "href": "/backups"})

        recent = [
            self._item(row)
            for row in self.store.conn.execute(
                "SELECT * FROM memory_items ORDER BY created_event_seq DESC LIMIT 5"
            ).fetchall()
        ]
        masked = self._masked_item_ids()
        recent_events = [
            self._event(row, masked)
            for row in self.store.conn.execute("SELECT * FROM memory_events ORDER BY seq DESC LIMIT 8").fetchall()
        ]
        health = self.store.health()
        vectors = int(self.store.conn.execute("SELECT count(*) FROM memory_vectors").fetchone()[0])

        return {
            "counts": counts,
            "attention": attention,
            "recent_memories": recent,
            "recent_events": recent_events,
            "maintenance": tasks,
            "backups": backups,
            "doctor": doctor,
            "system": {
                "database": str(self.settings.paths.database),
                "journal_mode": health.get("journal_mode"),
                "schema_version": health.get("schema_version"),
                "fts5": health.get("fts5"),
                "integrity": health.get("integrity"),
                "vector": "enabled" if self.settings.embeddings_enabled else "disabled",
                "vectors": vectors,
                "last_rebuild_at": self._meta("last_rebuild_at"),
            },
        }

    def list_memories(
        self,
        *,
        query: str = "",
        scope: str | None = None,
        category: str | None = None,
        status: str | None = None,
        fidelity: str | None = None,
        include_archived: bool = False,
        start_ms: int | None = None,
        end_ms: int | None = None,
        sort: str = "recent",
        page: int = 1,
        page_size: int | None = None,
    ) -> dict[str, Any]:
        current, size, offset = self._paging(page, page_size)
        where = ["1=1"]
        args: list[Any] = []
        if scope:
            where.append("scope=?")
            args.append(scope)
        if category:
            where.append("category=?")
            args.append(category)
        if status:
            where.append("status=?")
            args.append(status)
        elif not include_archived:
            where.append("status<>'archived'")
        if fidelity:
            where.append("fidelity=?")
            args.append(fidelity)
        if start_ms is not None:
            where.append("sort_ms>=?")
            args.append(int(start_ms))
        if end_ms is not None:
            where.append("sort_ms<=?")
            args.append(int(end_ms))
        if query.strip():
            pattern = "%" + escape_like(query.strip()) + "%"
            where.append("(COALESCE(text,'') LIKE ? ESCAPE '\\' OR COALESCE(gist_text,'') LIKE ? ESCAPE '\\')")
            args.extend([pattern, pattern])

        clause = " AND ".join(where)
        order = SORTS.get(sort, SORTS["recent"])
        total = int(
            self.store.conn.execute(f"SELECT count(*) FROM memory_items WHERE {clause}", args).fetchone()[0]
        )
        rows = self.store.conn.execute(
            f"SELECT * FROM memory_items WHERE {clause} ORDER BY {order} LIMIT ? OFFSET ?",
            [*args, size, offset],
        ).fetchall()
        return {
            "items": [self._item(row) for row in rows],
            "total": total,
            "page": current,
            "page_size": size,
            "pages": max(1, (total + size - 1) // size),
            "sort": sort if sort in SORTS else "recent",
        }

    def memory_detail(self, item_id: str) -> dict[str, Any]:
        item = self._require(item_id)
        chain = self.store.history(item_id)
        chain_ids = [entry["item_id"] for entry in chain]
        has_raw = bool(
            self.store.conn.execute(
                "SELECT text IS NOT NULL FROM memory_items WHERE item_id=?", (item_id,)
            ).fetchone()[0]
        )
        return {
            "item": item,
            "chain": chain,
            "events": self._events_for(chain_ids),
            "sources": self._sources_of(item_id),
            "derived": self._derived_from(item_id),
            "actions": self._actions(item, chain, has_raw),
            "protections": self._protections(item),
        }

    def reveal_raw(self, item_id: str) -> dict[str, Any]:
        item = self.store.get_item(item_id, raw=True)
        return {
            "item_id": item["item_id"],
            "status": item["status"],
            "fidelity": item["fidelity"],
            "text": item["text"],
        }

    def pending_reviews(self) -> list[dict[str, Any]]:
        rows = self.store.conn.execute(
            "SELECT * FROM memory_items WHERE status='pending' ORDER BY created_event_seq"
        ).fetchall()
        now_ms = self._now_ms()
        result = []
        for row in rows:
            candidate = self._item(row)
            parent = None
            if candidate.get("supersedes_id"):
                parent_row = self.store.conn.execute(
                    "SELECT * FROM memory_items WHERE item_id=?", (candidate["supersedes_id"],)
                ).fetchone()
                parent = self._item(parent_row) if parent_row else None
            result.append(
                {
                    "candidate": candidate,
                    "parent": parent,
                    "waiting_hours": round(max(0.0, (now_ms - int(candidate["recorded_ms"])) / 3600000), 1),
                }
            )
        return result

    def review_detail(self, item_id: str) -> dict[str, Any]:
        candidate = self._require(item_id)
        if candidate["status"] != "pending":
            raise InvalidState(f"only pending memories can be reviewed, got {candidate['status']}")
        parent = None
        if candidate.get("supersedes_id"):
            parent_row = self.store.conn.execute(
                "SELECT * FROM memory_items WHERE item_id=?", (candidate["supersedes_id"],)
            ).fetchone()
            parent = self._item(parent_row) if parent_row else None
        return {
            "candidate": candidate,
            "parent": parent,
            "sources": self._sources_of(item_id),
            "events": self._events_for([item_id]),
        }

    def diary_entries(
        self,
        *,
        query: str = "",
        project: str | None = None,
        start_ms: int | None = None,
        end_ms: int | None = None,
        page: int = 1,
        page_size: int | None = None,
    ) -> dict[str, Any]:
        current, size, offset = self._paging(page, page_size)
        where = ["scope='diary'"]
        args: list[Any] = []
        if project:
            where.append("project=?")
            args.append(project)
        if start_ms is not None:
            where.append("sort_ms>=?")
            args.append(int(start_ms))
        if end_ms is not None:
            where.append("sort_ms<=?")
            args.append(int(end_ms))
        if query.strip():
            pattern = "%" + escape_like(query.strip()) + "%"
            where.append("(COALESCE(text,'') LIKE ? ESCAPE '\\' OR COALESCE(gist_text,'') LIKE ? ESCAPE '\\')")
            args.extend([pattern, pattern])
        clause = " AND ".join(where)
        total = int(
            self.store.conn.execute(f"SELECT count(*) FROM memory_items WHERE {clause}", args).fetchone()[0]
        )
        rows = self.store.conn.execute(
            f"SELECT * FROM memory_items WHERE {clause} ORDER BY sort_ms DESC LIMIT ? OFFSET ?",
            [*args, size, offset],
        ).fetchall()
        items = []
        for row in rows:
            item = self._item(row)
            item["entry"] = self._diary_payload(str(item["item_id"])) if item["fidelity"] == "full" else {}
            items.append(item)
        projects = [
            str(row[0])
            for row in self.store.conn.execute(
                "SELECT DISTINCT project FROM memory_items WHERE scope='diary' AND project IS NOT NULL ORDER BY project"
            ).fetchall()
        ]
        return {
            "items": items,
            "projects": projects,
            "total": total,
            "page": current,
            "page_size": size,
            "pages": max(1, (total + size - 1) // size),
        }

    def _diary_payload(self, item_id: str) -> dict[str, Any]:
        row = self.store.conn.execute(
            "SELECT payload_json FROM memory_events WHERE event_id=?", (item_id,)
        ).fetchone()
        if not row or not row["payload_json"]:
            return {}
        try:
            payload = json.loads(row["payload_json"])
        except json.JSONDecodeError:
            return {}
        return {
            "date": payload.get("date"),
            "title": payload.get("title"),
            "summary": payload.get("summary"),
            "decisions": payload.get("decisions") or [],
            "blockers": payload.get("blockers") or [],
            "next_steps": payload.get("next_steps") or [],
        }

    def maintenance_tasks(self, *, status: str | None = None) -> dict[str, Any]:
        counts = {"pending": 0, "claimed": 0, "completed": 0, "failed": 0}
        for row in self.store.conn.execute("SELECT status, count(*) AS n FROM maintenance_tasks GROUP BY status"):
            counts[str(row["status"])] = int(row["n"])
        return {"tasks": self.store.list_tasks(status=status), "counts": counts, "status": status}

    def backups(self) -> dict[str, Any]:
        directory = Path(self.settings.backup_dir or self.settings.paths.backups)
        files = []
        if directory.exists():
            for path in sorted(directory.glob("steelhead-*"), key=lambda p: p.stat().st_mtime, reverse=True):
                stat = path.stat()
                files.append(
                    {
                        "name": path.name,
                        "size": stat.st_size,
                        "modified_at": format_rfc3339(
                            datetime.fromtimestamp(stat.st_mtime, tz=UTC)
                        ),
                        "encrypted": path.name.endswith(".enc"),
                    }
                )
        key_path = self.settings.backup_key_path
        return {
            "dir": str(directory),
            "files": files,
            "count": len(files),
            "latest_at": files[0]["modified_at"] if files else None,
            "key_present": bool(key_path and Path(key_path).exists()),
            "key_path": str(key_path) if key_path else None,
            "encrypt_default": self.settings.backup_encrypt,
            "retain": self.settings.backup_retain,
            "remote_enabled": self.settings.backup_remote_enabled,
            "remote_bucket": self.settings.backup_remote_bucket,
            "remote_prefix": self.settings.backup_remote_prefix,
            "remote_retain_days": self.settings.backup_remote_retain_days,
        }

    def doctor(self) -> dict[str, Any]:
        raw = self._meta(DOCTOR_REPORT_KEY)
        report = json.loads(raw) if raw else None
        return {"report": report, "ran_at": self._meta(DOCTOR_AT_KEY)}

    def run_doctor(self) -> dict[str, Any]:
        report = self.store.doctor()
        now = format_rfc3339(self._now())
        with self.store._tx():
            for key, value in ((DOCTOR_REPORT_KEY, json.dumps(report, ensure_ascii=False)), (DOCTOR_AT_KEY, now)):
                self.store.conn.execute(
                    "INSERT INTO meta(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (key, value),
                )
        return {"report": report, "ran_at": now}

    def events(
        self,
        *,
        event_type: str | None = None,
        scope: str | None = None,
        target_id: str | None = None,
        start_ms: int | None = None,
        end_ms: int | None = None,
        page: int = 1,
        page_size: int | None = None,
    ) -> dict[str, Any]:
        current, size, offset = self._paging(page, page_size)
        where = ["1=1"]
        args: list[Any] = []
        if event_type:
            where.append("event_type=?")
            args.append(event_type)
        if scope:
            where.append("scope=?")
            args.append(scope)
        if target_id:
            where.append("(target_id=? OR event_id=?)")
            args.extend([target_id, target_id])
        if start_ms is not None:
            where.append("recorded_at>=?")
            args.append(format_ms(int(start_ms)))
        if end_ms is not None:
            where.append("recorded_at<=?")
            args.append(format_ms(int(end_ms)))
        clause = " AND ".join(where)
        total = int(
            self.store.conn.execute(f"SELECT count(*) FROM memory_events WHERE {clause}", args).fetchone()[0]
        )
        rows = self.store.conn.execute(
            f"SELECT * FROM memory_events WHERE {clause} ORDER BY seq DESC LIMIT ? OFFSET ?",
            [*args, size, offset],
        ).fetchall()
        masked = self._masked_item_ids()
        return {
            "items": [self._event(row, masked) for row in rows],
            "total": total,
            "page": current,
            "page_size": size,
            "pages": max(1, (total + size - 1) // size),
        }

    # -- writes -----------------------------------------------------------------

    def approve(self, item_id: str, *, reason: str | None = None) -> dict[str, Any]:
        item = self._require(item_id)
        if item["status"] != "pending":
            raise InvalidState(f"only pending memories can be reviewed, got {item['status']}")
        event = self.store.review(item_id, approve=True, reviewer="admin-ui", reason=reason or None)
        return self._result("approve", item_id, event, "已批准，新版本生效，旧版本转为 superseded。")

    def reject(self, item_id: str, *, reason: str | None = None) -> dict[str, Any]:
        item = self._require(item_id)
        if item["status"] != "pending":
            raise InvalidState(f"only pending memories can be reviewed, got {item['status']}")
        if not (reason or "").strip():
            raise ValidationFailure("拒绝审批必须填写原因")
        event = self.store.review(item_id, approve=False, reviewer="admin-ui", reason=reason.strip())
        return self._result("reject", item_id, event, "已拒绝，候选版本标记为 rejected，原版本继续生效。")

    def archive(self, item_id: str, *, as_of: str | None = None, force: bool = False) -> dict[str, Any]:
        item = self._require(item_id)
        if item["status"] != "active":
            raise InvalidState(f"只有 active 记忆可以归档，当前状态为 {item['status']}")
        protections = self._protections(item)
        if protections["archive_requires_force"] and not force:
            raise PolicyProtected(
                "该记忆受保护（" + "、".join(protections["reasons"]) + "），归档需要显式强制确认"
            )
        if as_of:
            try:
                parse_rfc3339(as_of, self.tz)
            except ValueError as exc:
                raise ValidationFailure(f"无法解析归档时间: {as_of!r}") from exc
        event = self.store.archive(item_id, as_of=as_of or None)
        return self._result("archive", item_id, event, "已归档：默认召回排除，正文仍然保留。")

    def gistify(
        self,
        item_id: str,
        *,
        gist_text: str,
        fidelity: str = "summary",
        gist_by_item_id: dict[str, str] | None = None,
        force: bool = False,
    ) -> dict[str, Any]:
        item = self._require(item_id)
        if item["status"] in {"pending", "rejected", "deleted", "purged"}:
            raise InvalidState(f"当前状态 {item['status']} 不允许梗概化")
        if fidelity not in {"summary", "gist"}:
            raise ValidationFailure("fidelity 只能是 summary 或 gist")
        if not (gist_text or "").strip():
            raise ValidationFailure("梗概文本不能为空")
        protections = self._protections(item)
        if protections["gistify_requires_force"] and not force:
            raise PolicyProtected("人格卡不参与自动梗概化，需要显式强制确认")
        chain = self.store.history(item_id)
        event = self.store.gistify(
            item_id,
            gist_text.strip(),
            fidelity=fidelity,
            gist_by_item_id=gist_by_item_id or {},
            force=force,
        )
        result = self._result("gistify", item_id, event, f"已梗概化 {len(chain)} 个版本，原文仍可在本地审计。")
        result["affected_item_ids"] = [entry["item_id"] for entry in chain]
        return result

    def restore(self, item_id: str, *, reason: str | None = None) -> dict[str, Any]:
        item = self._require(item_id)
        if item["status"] in {"deleted", "purged"}:
            raise InvalidState(f"当前状态 {item['status']} 不允许恢复原文")
        chain = self.store.history(item_id)
        live = [entry for entry in chain if entry["status"] != "purged"]
        if not live or all(entry["fidelity"] == "full" for entry in live):
            raise InvalidState("该版本链已经是 full fidelity，无需恢复")
        event = self.store.restore(item_id, reason=reason or None)
        return self._result("restore", item_id, event, "已恢复整条版本链的原文。")

    def forget(self, item_id: str, *, granularity: str = "chain", reason: str | None = None) -> dict[str, Any]:
        item = self._require(item_id)
        if item["status"] in {"deleted", "purged"}:
            raise InvalidState(f"当前状态 {item['status']} 已经遗忘或清理")
        if granularity not in {"chain", "version"}:
            raise ValidationFailure("granularity 只能是 chain 或 version")
        event = self.store.forget(item_id, granularity=granularity, reason=reason or None)
        return self._result("forget", item_id, event, "已标记遗忘，相关派生记忆同步失效。")

    def purge(self, item_id: str, *, confirm_text: str = "", reason: str | None = None) -> dict[str, Any]:
        item = self._require(item_id)
        supplied = (confirm_text or "").strip()
        if supplied not in {"PURGE", item_id}:
            raise ValidationFailure("确认文本必须输入 PURGE 或完整的 item ID")
        event = self.store.purge(item_id, reason=reason or None)
        return self._result(
            "purge",
            item_id,
            event,
            "已物理清理正文。Git、云盘、离线备份和外部副本需要你自己清理。",
        )

    def create_backup(self) -> dict[str, Any]:
        encrypt = self.settings.backup_encrypt
        suffix = ".sqlite.enc" if encrypt else ".sqlite"
        directory = Path(self.settings.backup_dir or self.settings.paths.backups)
        destination = directory / f"steelhead-{self._now().astimezone(self.tz).strftime('%Y-%m-%d-%H%M%S')}{suffix}"
        path = create_backup(
            self.store,
            destination,
            key_path=self.settings.backup_key_path if encrypt else None,
        )
        pruned = [str(item) for item in prune_backups(directory, self.settings.backup_retain)]
        remote = None
        if self.settings.backup_remote_enabled:
            if not encrypt:
                raise ValidationFailure("远程备份要求启用加密；请启用 backup.encrypt")
            try:
                remote = upload_backup(self.settings, path)
                remote_pruned = prune_remote(self.settings)
                remote["pruned"] = remote_pruned["deleted"]
                if remote_pruned["errors"]:
                    remote["prune_errors"] = remote_pruned["errors"]
            except SteelheadError as exc:
                raise SteelheadError(
                    f"{exc}; 本地备份已保留在 {path}",
                    code=exc.code,
                    details={**exc.details, "local_backup": str(path)},
                ) from exc
        return {
            "ok": True,
            "action": "backup",
            "backup": str(path),
            "encrypted": encrypt,
            "pruned": pruned,
            "remote": remote,
            "message": f"已创建备份 {Path(path).name}",
        }

    def requeue_task(self, task_id: str) -> dict[str, Any]:
        task = self.store.requeue_task(task_id)
        return {"ok": True, "action": "requeue", "task_id": task["task_id"], "message": "任务已重新排队。"}
