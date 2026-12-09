"""Validated event payloads and memory vocabulary."""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

TimePrecision = Literal["unknown", "day", "week", "month", "year", "minute", "second"]
Fidelity = Literal["full", "summary", "gist"]


class Scope(StrEnum):
    CORE = "core"
    CHAT = "chat"
    WORK = "work"
    DIARY = "diary"


class Category(StrEnum):
    PERSONALITY = "personality"
    RELATIONSHIP = "relationship"
    EPISODIC = "episodic"
    SKILL = "skill"
    EXPERT = "expert"
    PROJECT = "project"


class Kind(StrEnum):
    EVENT = "event"
    FACT = "fact"
    PREFERENCE = "preference"
    COMMITMENT = "commitment"
    REFLECTION = "reflection"
    STATE = "state"
    DIARY = "diary"


class MemoryStatus(StrEnum):
    ACTIVE = "active"
    PENDING = "pending"
    REJECTED = "rejected"
    SUPERSEDED = "superseded"
    ARCHIVED = "archived"
    STALE = "stale"
    DELETED = "deleted"
    PURGED = "purged"


class FidelityLevel(StrEnum):
    FULL = "full"
    SUMMARY = "summary"
    GIST = "gist"


class EventType(StrEnum):
    CREATE = "memory.create"
    UPDATE = "memory.update"
    REVIEW = "memory.review"
    GISTIFY = "memory.gistify"
    RESTORE = "memory.restore"
    ARCHIVE = "memory.archive"
    REINFORCE = "memory.reinforce"
    FORGET = "memory.forget"
    REFLECT = "memory.reflect"
    PURGE = "memory.purge"
    DIARY_PUBLISH = "diary.publish"


CONTENT_EVENT_TYPES = frozenset({
    EventType.CREATE,
    EventType.UPDATE,
    EventType.REFLECT,
    EventType.DIARY_PUBLISH,
})

SYSTEM_EVENT_TYPES = frozenset({
    EventType.REVIEW,
    EventType.FORGET,
    EventType.PURGE,
    EventType.REINFORCE,
})

ALL_EVENT_TYPES = frozenset(EventType)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class CreatePayload(StrictModel):
    text: str = Field(min_length=1)
    occurred_at: str | None = None
    valid_from: str | None = None
    valid_to: str | None = None
    time_precision: TimePrecision = "unknown"
    time_phrase: str | None = None
    importance: float = Field(0.5, ge=0.0, le=1.0)
    emotional_salience: float = Field(0.0, ge=0.0, le=1.0)
    pinned: bool = False
    confidence: float = Field(0.8, ge=0.0, le=1.0)
    sensitivity: Literal["public", "private", "secret"] = "private"
    tags: list[str] = Field(default_factory=list)
    canonical_key: str | None = None
    source: dict[str, Any] = Field(default_factory=dict)
    user_confirmed: bool = False
    confirmation_message_id: str | None = None
    derived_from: list[str] = Field(default_factory=list)
    conversation_id: str | None = None
    visibility: Literal["chat", "private"] = "private"
    project: str | None = None

    @field_validator("tags")
    @classmethod
    def clean_tags(cls, value: list[str]) -> list[str]:
        return [tag.strip() for tag in value if tag and tag.strip()]


PATCH_FIELDS = {
    "text",
    "occurred_at",
    "valid_from",
    "valid_to",
    "time_precision",
    "time_phrase",
    "importance",
    "emotional_salience",
    "pinned",
    "confidence",
    "sensitivity",
    "tags",
    "canonical_key",
    "gist_text",
    "derived_from",
    "conversation_id",
    "visibility",
    "project",
}


class UpdatePayload(StrictModel):
    patch: dict[str, Any] = Field(min_length=1)
    expected_version: int | None = None
    source: dict[str, Any] = Field(default_factory=dict)
    user_confirmed: bool = False
    confirmation_message_id: str | None = None
    auto_rejected_pending_ids: list[str] = Field(default_factory=list)

    @field_validator("patch")
    @classmethod
    def check_patch(cls, value: dict[str, Any]) -> dict[str, Any]:
        unknown = set(value) - PATCH_FIELDS
        if unknown:
            raise ValueError(f"unknown patch fields: {sorted(unknown)}")
        if "text" in value and not str(value["text"] or "").strip():
            raise ValueError("patch.text cannot be empty")
        return value


class ReviewPayload(StrictModel):
    decision: Literal["approve", "reject"]
    reviewer: str = Field(min_length=1)
    reviewed_at: str
    reason: str | None = None


class GistifyPayload(StrictModel):
    gist_text: str = Field(min_length=1)
    gist_by_item_id: dict[str, str] = Field(default_factory=dict)
    fidelity: Literal["summary", "gist"] = "summary"
    force: bool = False


class RestorePayload(StrictModel):
    reason: str | None = None


class ArchivePayload(StrictModel):
    as_of: str | None = None
    idempotency_key: str = Field(min_length=1)


class ForgetPayload(StrictModel):
    granularity: Literal["chain", "version"] = "chain"
    reason: str | None = None


class PurgePayload(StrictModel):
    root_id: str | None = None
    reason: str | None = None
    purged_at: str | None = None


class ReinforcePayload(StrictModel):
    item_ids: list[str] = Field(min_length=1)
    as_of: str


class ReflectPayload(CreatePayload):
    @model_validator(mode="after")
    def require_evidence_or_conversation(self) -> "ReflectPayload":
        if not self.derived_from and not self.conversation_id:
            raise ValueError("memory.reflect requires derived_from or conversation_id")
        return self


class DiaryPublishPayload(StrictModel):
    project: str = Field(min_length=1)
    date: str = Field(min_length=1)
    title: str = Field(min_length=1)
    summary: str = Field(min_length=1)
    decisions: list[str] = Field(default_factory=list)
    blockers: list[str] = Field(default_factory=list)
    next_steps: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    visibility: Literal["chat", "private"] = "chat"
    source: dict[str, Any] = Field(default_factory=dict)

    def render_text(self) -> str:
        lines = [f"# {self.project} / {self.date}", f"## {self.title}", self.summary]
        if self.decisions:
            lines.append("决策：" + "；".join(self.decisions))
        if self.blockers:
            lines.append("卡点：" + "；".join(self.blockers))
        if self.next_steps:
            lines.append("下一步：" + "；".join(self.next_steps))
        return "\n".join(lines)


PAYLOAD_MODELS: dict[str, type[BaseModel]] = {
    EventType.CREATE.value: CreatePayload,
    EventType.UPDATE.value: UpdatePayload,
    EventType.REVIEW.value: ReviewPayload,
    EventType.GISTIFY.value: GistifyPayload,
    EventType.RESTORE.value: RestorePayload,
    EventType.ARCHIVE.value: ArchivePayload,
    EventType.FORGET.value: ForgetPayload,
    EventType.PURGE.value: PurgePayload,
    EventType.REINFORCE.value: ReinforcePayload,
    EventType.REFLECT.value: ReflectPayload,
    EventType.DIARY_PUBLISH.value: DiaryPublishPayload,
}
