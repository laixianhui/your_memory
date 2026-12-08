"""Scope x category x kind rules from the design document."""

from __future__ import annotations

from .errors import InvalidScopeForCategory, ValidationFailure

SCOPES = ("core", "chat", "work", "diary")
CATEGORIES = ("personality", "relationship", "episodic", "skill", "expert", "project")
KINDS = ("event", "fact", "preference", "commitment", "reflection", "state", "diary")

MATRIX: dict[str, frozenset[str]] = {
    "personality": frozenset({"core"}),
    "relationship": frozenset({"chat"}),
    "episodic": frozenset({"chat", "work"}),
    "skill": frozenset({"core", "chat", "work"}),
    "expert": frozenset({"chat", "work"}),
    "project": frozenset({"work", "diary"}),
}

PERSONALITY_CARD_KEY = "personality.card"

CORE_KIND_RULES = {
    "personality": frozenset({"preference", "fact"}),
    "skill": frozenset({"preference"}),
}

CATEGORY_KINDS = {
    "personality": frozenset({"preference", "fact", "reflection"}),
    "relationship": frozenset({"event", "fact", "preference", "commitment", "reflection", "state"}),
    "episodic": frozenset({"event", "reflection", "state"}),
    "skill": frozenset({"fact", "preference", "reflection"}),
    "expert": frozenset({"fact", "reflection", "state"}),
    "project": frozenset({"event", "fact", "commitment", "reflection", "state", "diary"}),
}


def validate_classification(
    scope: str | None,
    category: str | None,
    kind: str | None,
    canonical_key: str | None = None,
    *,
    system_event: bool = False,
) -> None:
    """Validate a memory classification.

    System events (reinforce/purge/review) may carry NULL scope/category/kind.
    Content events must always be fully classified.
    """

    if system_event and scope is None and category is None and kind is None:
        return
    if scope not in SCOPES:
        raise ValidationFailure(f"unknown scope: {scope!r}")
    if category not in CATEGORIES:
        raise ValidationFailure(f"unknown category: {category!r}")
    if kind not in KINDS:
        raise ValidationFailure(f"unknown kind: {kind!r}")

    allowed_scopes = MATRIX[category]
    if scope not in allowed_scopes:
        raise InvalidScopeForCategory(
            f"category {category!r} cannot be written to scope {scope!r}; allowed: {sorted(allowed_scopes)}"
        )

    if scope == "core":
        if canonical_key == PERSONALITY_CARD_KEY:
            if category != "personality" or kind != "reflection":
                raise InvalidScopeForCategory("personality.card must be category=personality and kind=reflection")
        elif kind not in CORE_KIND_RULES.get(category, frozenset()):
            allowed = sorted(CORE_KIND_RULES.get(category, frozenset()))
            raise InvalidScopeForCategory(
                f"core category {category!r} cannot use kind {kind!r}; allowed: {allowed}"
            )

    if scope == "diary" and kind != "diary":
        raise InvalidScopeForCategory("scope=diary only accepts kind=diary")
    if category == "project" and scope == "diary" and kind != "diary":
        raise InvalidScopeForCategory("diary project memories must use kind=diary")
    if kind == "diary" and scope != "diary":
        raise InvalidScopeForCategory("kind=diary is only valid in scope=diary")

    allowed_kinds = CATEGORY_KINDS.get(category, frozenset())
    if kind not in allowed_kinds:
        raise ValidationFailure(
            f"kind {kind!r} is not valid for category {category!r}; allowed: {sorted(allowed_kinds)}"
        )


def requires_confirmation(scope: str) -> bool:
    return scope == "core"
