from __future__ import annotations

import pytest

from steelhead.errors import InvalidScopeForCategory, ValidationFailure
from steelhead.taxonomy import validate_classification


def test_valid_matrix_combinations():
    validate_classification("core", "personality", "preference")
    validate_classification("chat", "relationship", "reflection")
    validate_classification("work", "project", "state")
    validate_classification("diary", "project", "diary")
    validate_classification("chat", "skill", "reflection")


def test_personality_cannot_be_chat_memory():
    with pytest.raises(InvalidScopeForCategory):
        validate_classification("chat", "personality", "preference")


def test_relationship_is_chat_only():
    with pytest.raises(InvalidScopeForCategory):
        validate_classification("work", "relationship", "event")


def test_personality_card_is_allowed_core_reflection():
    validate_classification("core", "personality", "reflection", "personality.card")
    with pytest.raises(InvalidScopeForCategory):
        validate_classification("core", "personality", "reflection")


def test_diary_requires_diary_kind():
    with pytest.raises(InvalidScopeForCategory):
        validate_classification("diary", "project", "event")


def test_unknown_kind_is_rejected():
    with pytest.raises(ValidationFailure):
        validate_classification("chat", "episodic", "unknown")


def test_system_event_may_be_unclassified():
    validate_classification(None, None, None, system_event=True)
