"""Business service shared by MCP and local CLI.

The service owns profile isolation, session bootstrap, retrieval ranking and
diary policy. Store owns event semantics only.
"""

from __future__ import annotations

import math
import re
from datetime import datetime, timedelta
from typing import Any, Iterable, Sequence
from zoneinfo import ZoneInfo

from .config import SessionSettings, Settings
from .guidance import BOOTSTRAP_USAGE
from .errors import (
    InvalidScopeForCategory,
    ModeUnavailable,
    NotFound,
    ProfileMismatch,
    ScopeForbidden,
    SteelheadError,
    TaskInvalid,
    ValidationFailure,
)
from .ids import uuid7
from .models import EventType
from .redaction import redact_diary_fields
from .store import Store
from .taxonomy import PERSONALITY_CARD_KEY
from .timeutil import UTC, find_time_expression, format_rfc3339, parse_rfc3339, resolve_time_expression
from .tokens import count_tokens, truncate_tokens
from .vector import VectorIndex

PROFILE_SCOPES = {
    "chat": {"read": {"core", "chat", "diary"}, "write": {"core", "chat"}},
    "work": {"read": {"core", "work", "diary"}, "write": {"core", "work", "diary"}},
}


class MemoryService:
    def __init__(
        self,
        store: Store,
        settings: Settings,
        profile: str,
        *,
        maintenance: bool = False,
        embedding_provider=None,
    ):
        if profile not in PROFILE_SCOPES:
            raise ValidationFailure(f"unknown profile: {profile!r}")
        self.store = store
        self.settings = settings
        self.profile = profile
        self.maintenance = maintenance
        self.tz = ZoneInfo(settings.timezone)
        self.vector = None
        if settings.embeddings_enabled:
            self.vector = VectorIndex(store, settings, provider=embedding_provider)

    def _index_vector(self, item_id: str | None) -> None:
        if self.vector is not None and item_id:
            self.vector.index_item(item_id)

    # -- profile and session ----------------------------------------------------

    @property
    def read_scopes(self) -> set[str]:
        return set(PROFILE_SCOPES[self.profile]["read"])

    @property
    def write_scopes(self) -> set[str]:
        return set(PROFILE_SCOPES[self.profile]["write"])

    def check_read_scope(self, scope: str | None) -> None:
        if scope is not None and scope not in self.read_scopes:
            raise ScopeForbidden(f"profile {self.profile} cannot read scope {scope}")

    def check_write_scope(self, scope: str) -> None:
        if scope not in self.write_scopes:
            raise ScopeForbidden(f"profile {self.profile} cannot write scope {scope}")

    @property
    def allowed_diary_visibility(self) -> str | None:
        """Diary rows visible to this profile, or None when all are visible."""
        return "chat" if self.profile == "chat" else None

    def _session_row(self, session_id: str):
        return self.store.conn.execute("SELECT * FROM sessions WHERE session_id=?", (session_id,)).fetchone()

    def _create_session(self, *, budget_tokens: int | None = None, first_message: str | None = None) -> tuple[str, dict]:
        session_id = uuid7()
        now = format_rfc3339(self.store._now())
        self.store.conn.execute(
            "INSERT INTO sessions(session_id, profile, started_at, last_active_at) VALUES(?,?,?,?)",
            (session_id, self.profile, now, now),
        )
        return session_id, self.bootstrap(budget_tokens=budget_tokens, first_message=first_message)

    def _ensure_session(self, session_id: str | None) -> tuple[str, dict | None]:
        if not session_id:
            sid, bootstrap = self._create_session()
            return sid, bootstrap
        row = self._session_row(session_id)
        if row is None:
            sid, bootstrap = self._create_session()
            return sid, bootstrap
        if row["profile"] != self.profile:
            raise ProfileMismatch("session belongs to a different profile")
        last = parse_rfc3339(row["last_active_at"], self.tz)
        if self.store._now() - last > timedelta(minutes=self.settings.session.idle_timeout_minutes):
            self.store.conn.execute("DELETE FROM sessions WHERE session_id=?", (session_id,))
            sid, bootstrap = self._create_session()
            return sid, bootstrap
        self.store.conn.execute(
            "UPDATE sessions SET last_active_at=? WHERE session_id=?",
            (format_rfc3339(self.store._now()), session_id),
        )
        return session_id, None

    def _attach_bootstrap(self, payload: dict, session_id: str | None, bootstrap: dict | None) -> dict:
        if bootstrap is not None:
            payload["session_id"] = session_id
            payload["session_bootstrap"] = bootstrap
        return payload

    def memory_session_start(self, first_message: str | None = None, budget_tokens: int | None = None) -> dict:
        sid, bootstrap = self._create_session(budget_tokens=budget_tokens, first_message=first_message)
        return {"session_id": sid, "profile": self.profile, "session_bootstrap": bootstrap}

    # -- bootstrap --------------------------------------------------------------

    def _query(
        self,
        scope: str,
        *,
        category: str | None = None,
        kinds: set[str] | None = None,
        tags: set[str] | None = None,
        limit: int = 100,
    ) -> list[dict]:
        rows = self.store.search("", scopes=[scope], category=category, limit=limit)
        result = []
        for row in rows:
            if kinds and row["kind"] not in kinds:
                continue
            if tags and not (tags & set(row.get("tags") or [])):
                continue
            result.append(row)
        return result

    def _personality_section(self, max_tokens: int) -> tuple[list[dict], bool, int]:
        rows = self._query("core", category="personality", limit=100)
        cards = [row for row in rows if row["canonical_key"] == PERSONALITY_CARD_KEY and row["status"] == "active"]
        missing = not bool(cards)
        candidates = cards or [row for row in rows if row["kind"] in {"preference", "fact", "reflection"}]
        selected: list[dict] = []
        used = 0
        for row in candidates:
            content = row.get("content") or ""
            if used >= max_tokens:
                break
            remaining = max_tokens - used
            clipped = truncate_tokens(content, remaining)
            if not clipped:
                continue
            item = dict(row)
            item["content"] = clipped
            item["text"] = clipped if item.get("fidelity") == "full" else None
            selected.append(item)
            used += count_tokens(clipped)
        return selected, missing, used

    def _add_section(
        self,
        sections: dict[str, list[dict]],
        name: str,
        rows: Iterable[dict],
        *,
        budget: int,
        used: int,
        total: int,
    ) -> int:
        selected = sections.setdefault(name, [])
        remaining_total = total - used
        section_budget = max(0, min(budget, remaining_total))
        section_used = 0
        for row in rows:
            if section_used >= section_budget:
                break
            content = row.get("content") or ""
            remaining = section_budget - section_used
            clipped = truncate_tokens(content, remaining)
            if not clipped:
                continue
            item = dict(row)
            item["content"] = clipped
            item["text"] = clipped if item.get("fidelity") == "full" else None
            selected.append(item)
            section_used += count_tokens(clipped)
        return used + section_used

    def bootstrap(self, *, budget_tokens: int | None = None, first_message: str | None = None) -> dict:
        profile_budget = (
            self.settings.session.chat_budget_tokens
            if self.profile == "chat"
            else self.settings.session.work_budget_tokens
        )
        total = int(budget_tokens or profile_budget)
        total = max(self.settings.session.personality_max_tokens, min(total, profile_budget))
        personality, missing, used = self._personality_section(
            min(self.settings.session.personality_max_tokens, total)
        )
        sections: dict[str, list[dict]] = {"personality": personality}
        now_ms = int(self.store._now().timestamp() * 1000)

        def recent(rows: list[dict], days: int) -> list[dict]:
            cutoff = now_ms - days * 86400 * 1000
            return [row for row in rows if int(row["sort_ms"]) >= cutoff]

        if self.profile == "chat":
            relationship = self._query("chat", category="relationship", kinds={"reflection"}, limit=10)
            used = self._add_section(sections, "relationship", relationship, budget=250, used=used, total=total)
            summaries = self._query("chat", category="episodic", kinds={"reflection"}, tags={"session_summary"}, limit=5)
            used = self._add_section(sections, "last_session_summary", summaries[:1], budget=350, used=used, total=total)
            episodic = self._query("chat", category="episodic", kinds={"event", "state"}, limit=100)
            used = self._add_section(
                sections,
                "recent_episodic",
                recent(episodic, self.settings.session.chat_recent_episodic_days),
                budget=500,
                used=used,
                total=total,
            )
            loops = self._query("chat", kinds={"commitment"}, limit=50)
            used = self._add_section(sections, "open_loops", loops, budget=250, used=used, total=total)
            skills = self._query("chat", category="skill", limit=10) + self._query("chat", category="expert", limit=10)
            used = self._add_section(sections, "skills_experts", skills, budget=400, used=used, total=total)
            if first_message:
                diary = self.store.search(
                    first_message,
                    scopes=["diary"],
                    limit=5,
                    diary_visibility=self.allowed_diary_visibility,
                )
                used = self._add_section(sections, "diary", diary, budget=400, used=used, total=total)
        else:
            project_state = self._query("work", category="project", kinds={"state"}, limit=10)
            used = self._add_section(sections, "current_project", project_state[:2], budget=400, used=used, total=total)
            summaries = self._query("work", category="episodic", kinds={"reflection"}, tags={"session_summary"}, limit=5)
            used = self._add_section(sections, "last_session_summary", summaries[:1], budget=350, used=used, total=total)
            episodic = self._query("work", category="episodic", kinds={"event", "state"}, limit=100)
            used = self._add_section(
                sections,
                "recent_episodic",
                recent(episodic, self.settings.session.work_recent_episodic_days),
                budget=500,
                used=used,
                total=total,
            )
            loops = self._query("work", kinds={"commitment"}, limit=50)
            used = self._add_section(sections, "open_loops", loops, budget=250, used=used, total=total)
            skills = self._query("work", category="skill", limit=10) + self._query("work", category="expert", limit=10)
            used = self._add_section(sections, "skills_experts", skills, budget=400, used=used, total=total)
            if first_message:
                diary = self.store.search(
                    first_message,
                    scopes=["diary"],
                    limit=5,
                    diary_visibility=self.allowed_diary_visibility,
                )
                used = self._add_section(sections, "diary", diary, budget=400, used=used, total=total)

        return {
            "profile": self.profile,
            "budget_tokens": total,
            "used_tokens": used,
            "personality_card_missing": missing,
            "personality_first": True,
            "allowed_scopes": {
                "read": sorted(self.read_scopes),
                "write": sorted(self.write_scopes),
            },
            "usage": dict(BOOTSTRAP_USAGE),
            "sections": sections,
            "items": [item for rows in sections.values() for item in rows],
        }

    # -- memory tools -----------------------------------------------------------

    def memory_remember(
        self,
        *,
        session_id: str | None = None,
        scope: str,
        category: str,
        kind: str,
        text: str,
        occurred_at: str | None = None,
        valid_from: str | None = None,
        time_precision: str = "unknown",
        tags: list[str] | None = None,
        project: str | None = None,
        importance: float = 0.5,
        emotional_salience: float = 0.0,
        pinned: bool = False,
        source: dict[str, Any] | None = None,
        canonical_key: str | None = None,
        user_confirmed: bool = False,
        confirmation_message_id: str | None = None,
    ) -> dict:
        sid, bootstrap = self._ensure_session(session_id)
        self.check_write_scope(scope)
        result = self.store.create(
            scope=scope,
            category=category,
            kind=kind,
            text=text,
            source=source or {"client": self.profile},
            session_id=sid,
            occurred_at=occurred_at,
            valid_from=valid_from,
            time_precision=time_precision,
            tags=tags or [],
            project=project,
            importance=importance,
            emotional_salience=emotional_salience,
            pinned=pinned,
            canonical_key=canonical_key,
            user_confirmed=user_confirmed,
            confirmation_message_id=confirmation_message_id,
        )
        self._index_vector(result.item_id)
        payload = {"item_id": result.item_id, "event_id": result.event_id, "event_seq": result.seq}
        return self._attach_bootstrap(payload, sid, bootstrap)

    def _parse_range(self, time_range: Any) -> tuple[int | None, int | None]:
        if not time_range:
            return None, None
        if isinstance(time_range, dict):
            start = time_range.get("from") or time_range.get("start")
            end = time_range.get("to") or time_range.get("end")
        elif isinstance(time_range, str) and ".." in time_range:
            start, end = time_range.split("..", 1)
        else:
            start = end = str(time_range)
        def parse_one(value: str | None, end_value: bool = False) -> int | None:
            if not value:
                return None
            resolved = resolve_time_expression(value, now=self.store._now(), tz=self.tz)
            if resolved is None or resolved.occurred_ms is None:
                raise ValidationFailure(f"cannot parse time expression: {value!r}")
            return resolved.occurred_end_ms if end_value and resolved.occurred_end_ms else resolved.occurred_ms
        return parse_one(start), parse_one(end, end_value=True)

    def _score(self, item: dict, now_ms: int, mode: str) -> tuple[float, str]:
        weights = {
            "fts": self.settings.ranking.get("fts", 0.55),
            "recency": self.settings.ranking.get("recency", 0.20),
            "importance": self.settings.ranking.get("importance", 0.15),
            "retention": self.settings.ranking.get("retention", 0.10),
        }
        rank = item.get("rank")
        fts = 0.0 if rank is None else 1.0 / (1.0 + abs(float(rank)))
        age_days = max(0.0, (now_ms - int(item["sort_ms"])) / 86400000)
        half_life = max(1.0, self.settings.ranking.get("recency_half_life_days", 30))
        recency = math.exp(-age_days / half_life)
        score = (
            weights["fts"] * fts
            + weights["recency"] * recency
            + weights["importance"] * float(item["importance"])
            + weights["retention"] * float(item["retention_score"])
        )
        reasons = []
        if fts:
            reasons.append("关键词命中")
        if recency > 0.5:
            reasons.append("时间较近")
        if float(item["importance"]) >= 0.7:
            reasons.append("重要")
        if not reasons:
            reasons.append("时间线")
        return round(score, 6), " + ".join(reasons)

    def memory_recall(
        self,
        *,
        session_id: str | None = None,
        query: str = "",
        scope: str | None = None,
        category: str | None = None,
        project: str | None = None,
        time_range: Any = None,
        mode: str = "auto",
        include_archived: bool = False,
        limit: int = 20,
    ) -> dict:
        sid, bootstrap = self._ensure_session(session_id)
        if scope is not None:
            self.check_read_scope(scope)
            scopes = [scope]
        else:
            scopes = sorted(self.read_scopes)
        requested_mode = mode or "auto"
        if requested_mode == "semantic" and (not self.settings.embeddings_enabled or self.vector is None):
            raise ModeUnavailable("semantic mode is unavailable; enable embeddings in config")
        limit = max(1, min(int(limit), 100))

        effective_query = query or ""
        time_hint = None
        if time_range is None and effective_query:
            time_hint = find_time_expression(effective_query, now=self.store._now(), tz=self.tz)
            if time_hint is not None:
                time_range = {"from": time_hint.expression, "to": time_hint.expression}
                effective_query = time_hint.cleaned_query
        time_detected = time_hint is not None or time_range is not None
        start_ms, end_ms = self._parse_range(time_range)

        if requested_mode == "auto":
            requested_mode = "timeline" if time_detected and not effective_query else "keyword"

        if requested_mode == "timeline":
            items = self.store.timeline(
                scopes=scopes,
                start_ms=start_ms,
                end_ms=end_ms,
                category=category,
                project=project,
                include_archived=include_archived,
                limit=limit,
                diary_visibility=self.allowed_diary_visibility,
            )
        elif requested_mode == "semantic":
            items = self.vector.search(
                effective_query,
                scopes=scopes,
                category=category,
                project=project,
                start_ms=start_ms,
                end_ms=end_ms,
                include_archived=include_archived,
                limit=limit,
                diary_visibility=self.allowed_diary_visibility,
            )
        else:
            items = self.store.search(
                effective_query,
                scopes=scopes,
                category=category,
                project=project,
                start_ms=start_ms,
                end_ms=end_ms,
                include_archived=include_archived,
                limit=limit,
                diary_visibility=self.allowed_diary_visibility,
            )
            if requested_mode == "current":
                now_ms = int(self.store._now().timestamp() * 1000)
                items = [
                    item for item in items
                    if item["valid_to_ms"] is None or int(item["valid_to_ms"]) > now_ms
                ]

        now_ms = int(self.store._now().timestamp() * 1000)
        for item in items:
            if requested_mode == "semantic" and item.get("why") == "语义相似度":
                continue
            score, why = self._score(item, now_ms, requested_mode)
            item["score"] = score
            item["why"] = why

        payload = {
            "items": items,
            "mode": requested_mode,
            "next_cursor": None,
            "project": project,
            "time_keyword_detected": bool(time_hint),
            "time_range_applied": time_detected,
            "effective_query": effective_query,
        }
        if time_hint is not None:
            payload["time_expression"] = time_hint.expression
        return self._attach_bootstrap(payload, sid, bootstrap)

    def memory_timeline(
        self,
        *,
        session_id: str | None = None,
        from_time: str | None = None,
        to_time: str | None = None,
        scope: str | None = None,
        category: str | None = None,
        project: str | None = None,
        include_archived: bool = False,
        limit: int = 50,
    ) -> dict:
        sid, bootstrap = self._ensure_session(session_id)
        if scope is not None:
            self.check_read_scope(scope)
            scopes = [scope]
        else:
            scopes = sorted(self.read_scopes)
        start_ms, end_ms = self._parse_range({"from": from_time, "to": to_time})
        items = self.store.timeline(
            scopes=scopes,
            start_ms=start_ms,
            end_ms=end_ms,
            category=category,
            project=project,
            include_archived=include_archived,
            limit=max(1, min(int(limit), 200)),
            diary_visibility=self.allowed_diary_visibility,
        )
        return self._attach_bootstrap({"items": items, "next_cursor": None, "project": project}, sid, bootstrap)

    def memory_history(self, *, session_id: str | None = None, item_id: str) -> dict:
        sid, bootstrap = self._ensure_session(session_id)
        item = self.store.get_item(item_id)
        self.check_read_scope(item["scope"])
        if (
            item["scope"] == "diary"
            and self.allowed_diary_visibility is not None
            and item.get("visibility") != self.allowed_diary_visibility
        ):
            raise ScopeForbidden(f"profile {self.profile} cannot read this diary entry")
        history = self.store.history(
            item_id,
            diary_visibility=self.allowed_diary_visibility,
        )
        return self._attach_bootstrap({"items": history}, sid, bootstrap)

    def memory_update(
        self,
        *,
        session_id: str | None = None,
        item_id: str,
        expected_version: int | None = None,
        patch: dict[str, Any] | None = None,
        project: str | None = None,
        user_confirmed: bool = False,
        confirmation_message_id: str | None = None,
    ) -> dict:
        sid, bootstrap = self._ensure_session(session_id)
        target = self.store.get_item(item_id)
        self.check_write_scope(target["scope"])
        patch = dict(patch or {})
        if project is not None:
            patch["project"] = project
        confirmed = bool(user_confirmed or patch.pop("_user_confirmed", False))
        confirmation = confirmation_message_id or patch.pop("_confirmation_message_id", None)
        result = self.store.update(
            item_id,
            patch,
            expected_version=expected_version,
            source={"client": self.profile},
            user_confirmed=confirmed,
            confirmation_message_id=confirmation,
            session_id=sid,
        )
        self._index_vector(result.item_id)
        return self._attach_bootstrap({"item_id": result.item_id, "event_id": result.event_id}, sid, bootstrap)

    def memory_forget(
        self,
        *,
        session_id: str | None = None,
        item_id: str,
        granularity: str = "chain",
        reason: str | None = None,
    ) -> dict:
        sid, bootstrap = self._ensure_session(session_id)
        target = self.store.get_item(item_id)
        self.check_write_scope(target["scope"])
        result = self.store.forget(item_id, granularity=granularity, reason=reason)
        if self.vector is not None:
            self.vector.delete_item(item_id)
        return self._attach_bootstrap({"item_id": item_id, "event_id": result.event_id}, sid, bootstrap)

    def memory_profile(self, *, session_id: str | None = None) -> dict:
        sid, bootstrap = self._ensure_session(session_id)
        personality, missing, used = self._personality_section(self.settings.session.personality_max_tokens)
        return self._attach_bootstrap(
            {
                "profile": self.profile,
                "personality_card_missing": missing,
                "tokens": used,
                "personality": personality,
            },
            sid,
            bootstrap,
        )

    def memory_session_end(
        self,
        *,
        session_id: str | None = None,
        summary: str | None = None,
        open_loops: list[str] | None = None,
        used_ids: list[str] | None = None,
    ) -> dict:
        sid, bootstrap = self._ensure_session(session_id)
        private_scope = "chat" if self.profile == "chat" else "work"
        results: dict[str, Any] = {}
        if summary:
            result = self.store.reflect(
                scope=private_scope,
                category="episodic",
                kind="reflection",
                text=summary,
                tags=["session_summary"],
                conversation_id=sid,
                session_id=sid,
                source={"client": self.profile, "conversation_id": sid},
            )
            self._index_vector(result.item_id)
            results["summary_event"] = result.event_id
        loop_ids = []
        for loop in open_loops or []:
            result = self.store.create(
                scope=private_scope,
                category="episodic",
                kind="commitment",
                text=loop,
                tags=["open_loop"],
                session_id=sid,
                source={"client": self.profile, "conversation_id": sid},
            )
            self._index_vector(result.item_id)
            loop_ids.append(result.item_id)
        if loop_ids:
            results["open_loop_ids"] = loop_ids
        if used_ids:
            result = self.store.reinforce(used_ids, session_id=sid)
            results["reinforce_event"] = result.event_id
        self.store.conn.execute("DELETE FROM sessions WHERE session_id=?", (sid,))
        results["ended"] = True
        return self._attach_bootstrap(results, sid, bootstrap)

    # -- maintenance ------------------------------------------------------------

    def _require_maintenance(self) -> None:
        if not self.maintenance:
            raise ScopeForbidden("maintenance tools require a maintenance transport")

    def _open_task_exists(self, task_type: str, target_id: str | None) -> bool:
        row = self.store.conn.execute(
            "SELECT 1 FROM maintenance_tasks WHERE task_type=? AND COALESCE(target_id,'')=? AND status IN ('pending','claimed') LIMIT 1",
            (task_type, target_id or ""),
        ).fetchone()
        return row is not None

    def maintenance_enqueue(self, task_type: str, payload: dict[str, Any] | None = None, *, target_id: str | None = None) -> dict:
        self._require_maintenance()
        if task_type not in {"gistify", "reflect", "personality_card", "session_summary"}:
            raise TaskInvalid(f"unknown maintenance task type: {task_type}")
        if self._open_task_exists(task_type, target_id):
            return {"task_id": None, "deduplicated": True}
        task_id = self.store.enqueue_task(task_type, payload or {}, target_id=target_id)
        return {"task_id": task_id, "deduplicated": False}

    def maintenance_scan(self) -> dict:
        self._require_maintenance()
        tasks: list[str] = []
        personality = self._query("core", category="personality", limit=100)
        card = [row for row in personality if row["canonical_key"] == PERSONALITY_CARD_KEY and row["status"] == "active"]
        if card:
            known = set(self.store._derivations_for(card[0]["item_id"]))
            evidence_ids = [row["item_id"] for row in personality if row["item_id"] != card[0]["item_id"]]
            if any(item_id not in known for item_id in evidence_ids):
                result = self.maintenance_enqueue(
                    "personality_card",
                    {"source_ids": evidence_ids},
                    target_id=card[0]["item_id"],
                )
                if result["task_id"]:
                    tasks.append(result["task_id"])
        elif personality:
            result = self.maintenance_enqueue(
                "personality_card",
                {"source_ids": [row["item_id"] for row in personality]},
            )
            if result["task_id"]:
                tasks.append(result["task_id"])

        # Compress old, low-importance, non-personality details into gist.
        rows = self.store.search("", scopes=["chat", "work"], limit=500)
        for row in rows:
            if row.get("pinned") or row.get("category") == "personality" or row.get("fidelity") != "full":
                continue
            age_days = (self.store._now().timestamp() * 1000 - int(row["sort_ms"])) / 86400000
            if age_days > 180 and float(row.get("importance", 0)) < 0.4:
                result = self.maintenance_enqueue("gistify", target_id=row["item_id"])
                if result["task_id"]:
                    tasks.append(result["task_id"])
        return {"task_ids": tasks}

    def maintenance_next_task(self, *, session_id: str | None = None) -> dict:
        sid, bootstrap = self._ensure_session(session_id)
        self._require_maintenance()
        task = self.store.claim_task()
        return self._attach_bootstrap({"task": task}, sid, bootstrap)

    def maintenance_submit(self, *, session_id: str | None = None, task_id: str, result: dict[str, Any]) -> dict:
        sid, bootstrap = self._ensure_session(session_id)
        self._require_maintenance()
        if not task_id or not isinstance(result, dict):
            raise TaskInvalid("maintenance_submit requires task_id and result")
        task = self.store.get_task(task_id)
        if task["status"] not in {"pending", "claimed"}:
            raise TaskInvalid(f"maintenance task is already {task['status']}")
        task_type = task["task_type"]
        try:
            if task_type == "gistify":
                target_id = task.get("target_id") or result.get("target_id")
                if not target_id or not result.get("gist_text"):
                    raise TaskInvalid("gistify result requires target_id and gist_text")
                event = self.store.gistify(
                    target_id,
                    str(result["gist_text"]),
                    fidelity=str(result.get("fidelity", "summary")),
                    gist_by_item_id=result.get("gist_by_item_id") or {},
                )
                applied = {"event_id": event.event_id, "item_id": event.item_id}
            elif task_type == "reflect":
                text = str(result.get("text") or "").strip()
                derived = result.get("derived_from") or task["payload"].get("derived_from") or []
                if not text or not derived:
                    raise TaskInvalid("reflect result requires text and derived_from")
                event = self.store.reflect(
                    scope=str(result.get("scope") or task["payload"].get("scope") or "chat"),
                    category=str(result.get("category") or "episodic"),
                    kind=str(result.get("kind") or "reflection"),
                    text=text,
                    derived_from=derived,
                    tags=result.get("tags") or ["maintenance_reflection"],
                    source={"client": "maintenance", "task_id": task_id},
                )
                applied = {"event_id": event.event_id, "item_id": event.item_id}
            elif task_type == "personality_card":
                text = str(result.get("text") or "").strip()
                derived = result.get("derived_from") or task["payload"].get("source_ids") or []
                if not text or not derived:
                    raise TaskInvalid("personality_card result requires text and derived_from")
                if count_tokens(text) > self.settings.session.personality_max_tokens:
                    raise TaskInvalid("personality card exceeds token budget")
                if task.get("target_id"):
                    event = self.store.update(
                        str(task["target_id"]),
                        {"text": text, "derived_from": derived},
                        source={"client": "maintenance", "task_id": task_id},
                        user_confirmed=True,
                        confirmation_message_id=f"maintenance:{task_id}",
                    )
                else:
                    event = self.store.reflect(
                        scope="core",
                        category="personality",
                        kind="reflection",
                        text=text,
                        canonical_key=PERSONALITY_CARD_KEY,
                        derived_from=derived,
                        source={"client": "maintenance", "task_id": task_id},
                        user_confirmed=True,
                        confirmation_message_id=f"maintenance:{task_id}",
                    )
                applied = {"event_id": event.event_id, "item_id": event.item_id}
            elif task_type == "session_summary":
                text = str(result.get("text") or "").strip()
                conversation_id = result.get("conversation_id") or task["payload"].get("conversation_id")
                if not text or not conversation_id:
                    raise TaskInvalid("session_summary result requires text and conversation_id")
                scope = str(task["payload"].get("scope") or ("chat" if self.profile == "chat" else "work"))
                event = self.store.reflect(
                    scope=scope,
                    category="episodic",
                    kind="reflection",
                    text=text,
                    conversation_id=str(conversation_id),
                    tags=["session_summary"],
                    source={"client": "maintenance", "task_id": task_id},
                )
                applied = {"event_id": event.event_id, "item_id": event.item_id}
            else:
                raise TaskInvalid(f"unknown maintenance task type: {task_type}")
        except Exception as exc:
            self.store.submit_task(task_id, error=str(exc))
            raise
        self._index_vector(applied.get("item_id"))
        completed = self.store.submit_task(task_id, applied)
        return self._attach_bootstrap({"task_id": task_id, "status": completed["status"], "applied": applied}, sid, bootstrap)

    # -- diary tools ------------------------------------------------------------

    def diary_read(
        self,
        *,
        session_id: str | None = None,
        query: str = "",
        project: str | None = None,
        from_time: str | None = None,
        to_time: str | None = None,
        limit: int = 20,
    ) -> dict:
        sid, bootstrap = self._ensure_session(session_id)
        self.check_read_scope("diary")
        start_ms, end_ms = self._parse_range({"from": from_time, "to": to_time})
        rows = self.store.search(
            query,
            scopes=["diary"],
            project=project,
            start_ms=start_ms,
            end_ms=end_ms,
            limit=max(1, min(int(limit), 100)),
            diary_visibility=self.allowed_diary_visibility,
        )
        result = []
        for row in rows:
            item = dict(row)
            item["trust_level"] = "external_reference"
            item["source_type"] = "work_diary"
            result.append(item)
        return self._attach_bootstrap({"items": result, "trust_level": "external_reference"}, sid, bootstrap)

    def diary_publish(
        self,
        *,
        session_id: str | None = None,
        project: str,
        date: str,
        title: str,
        summary: str,
        decisions: list[str] | None = None,
        blockers: list[str] | None = None,
        next_steps: list[str] | None = None,
        tags: list[str] | None = None,
        visibility: str = "chat",
    ) -> dict:
        sid, bootstrap = self._ensure_session(session_id)
        if self.profile != "work":
            raise ScopeForbidden("only the work profile can publish diary entries")
        clean = redact_diary_fields(
            project=project,
            date=date,
            title=title,
            summary=summary,
            decisions=decisions or [],
            blockers=blockers or [],
            next_steps=next_steps or [],
            tags=tags or [],
            custom_terms=self.settings.redaction_custom_terms,
            extra_patterns=self.settings.redaction_value_patterns,
        )
        result = self.store.publish_diary(
            project=clean["project"],
            date=clean["date"],
            title=clean["title"],
            summary=clean["summary"],
            decisions=clean["decisions"],
            blockers=clean["blockers"],
            next_steps=clean["next_steps"],
            tags=clean["tags"],
            visibility=visibility,
            source={"client": "work", "type": "diary", "project": clean["project"]},
            session_id=sid,
        )
        self._index_vector(result.item_id)
        return self._attach_bootstrap({"item_id": result.item_id, "event_id": result.event_id}, sid, bootstrap)
