"""Core enums and event type constants.

Payload models will be added with the event store implementation. Keeping the
vocabulary in one module avoids string drift between migrations, CLI and MCP.
"""

from __future__ import annotations

from enum import StrEnum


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


class Fidelity(StrEnum):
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
