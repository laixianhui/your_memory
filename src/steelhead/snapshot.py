"""Derived profile.md snapshot."""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

from .config import Settings
from .taxonomy import PERSONALITY_CARD_KEY
from .timeutil import UTC, format_rfc3339
from .store import Store


def build_profile_snapshot(store: Store, settings: Settings) -> Path:
    rows = store.search("", scopes=["core"], category="personality", limit=100)
    cards = [row for row in rows if row.get("canonical_key") == PERSONALITY_CARD_KEY]
    evidence = [row for row in rows if row not in cards]
    lines = ["# Steelhead profile", "", f"Generated: {format_rfc3339(datetime.now(tz=UTC))}", ""]
    if cards:
        lines.extend(["## Personality card", "", cards[0].get("content") or "", ""])
    else:
        lines.extend(["## Personality card", "", "_No approved personality card._", ""])
        if evidence:
            lines.extend(["## Evidence", ""])
            for row in evidence:
                lines.append(f"- {row.get('content') or ''}")
            lines.append("")
    destination = settings.paths.snapshots / "profile.md"
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp = destination.with_suffix(".tmp")
    temp.write_text("\n".join(lines), encoding="utf-8")
    os.replace(temp, destination)
    return destination
