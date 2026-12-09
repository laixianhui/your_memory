"""Markdown diary frontmatter parser."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .errors import ValidationFailure

_SECTION_NAMES = {
    "summary": {"summary", "摘要", "概述"},
    "decisions": {"decisions", "decision", "决策", "关键决策"},
    "blockers": {"blockers", "blocker", "卡点", "阻塞"},
    "next_steps": {"next_steps", "next steps", "下一步", "后续"},
}


@dataclass
class DiaryEntry:
    project: str
    date: str
    title: str
    summary: str
    decisions: list[str] = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)
    next_steps: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    visibility: str = "chat"
    raw: str = ""


def _bullets(text: str) -> list[str]:
    values = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(("- ", "* ")):
            values.append(stripped[2:].strip())
    return [value for value in values if value]


def parse_diary_text(text: str) -> DiaryEntry:
    raw = text
    front: dict = {}
    body = text
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) >= 3:
            try:
                loaded = yaml.safe_load(parts[1]) or {}
            except yaml.YAMLError as exc:
                raise ValidationFailure(f"invalid diary frontmatter: {exc}") from exc
            if not isinstance(loaded, dict):
                raise ValidationFailure("diary frontmatter must be a mapping")
            front = loaded
            body = parts[2].lstrip("\n")

    project = str(front.get("project") or "").strip()
    date = str(front.get("date") or "").strip()
    visibility = str(front.get("visibility") or "chat").strip()
    if visibility not in {"chat", "private"}:
        raise ValidationFailure("diary visibility must be chat or private")

    title = str(front.get("title") or "").strip()
    lines = body.splitlines()
    if not title:
        for index, line in enumerate(lines):
            if line.startswith("# "):
                title = line[2:].strip()
                lines = lines[:index] + lines[index + 1 :]
                break
    if not title:
        title = f"{project} {date}".strip()

    sections: dict[str, str] = {"summary": ""}
    current = "summary"
    buffer: list[str] = []
    for line in lines:
        if line.startswith("## "):
            sections[current] = "\n".join(buffer).strip()
            heading = line[3:].strip().lower()
            current = ""
            for name, aliases in _SECTION_NAMES.items():
                if heading in aliases:
                    current = name
                    break
            if not current:
                current = heading
            buffer = []
        else:
            buffer.append(line)
    sections[current] = "\n".join(buffer).strip()

    summary = sections.get("summary", "").strip()
    if not summary:
        first = next((section for name, section in sections.items() if name != "summary" and section), "")
        summary = first.split("\n\n", 1)[0].strip()
    if not project or not date or not title or not summary:
        raise ValidationFailure("diary requires project, date, title and summary")

    tags = front.get("tags") or []
    if isinstance(tags, str):
        tags = [tags]
    if not isinstance(tags, list):
        raise ValidationFailure("diary tags must be a list")
    return DiaryEntry(
        project=project,
        date=date,
        title=title,
        summary=summary,
        decisions=_bullets(sections.get("decisions", "")),
        blockers=_bullets(sections.get("blockers", "")),
        next_steps=_bullets(sections.get("next_steps", "")),
        tags=[str(tag) for tag in tags],
        visibility=visibility,
        raw=raw,
    )


def parse_diary_file(path: str | Path) -> DiaryEntry:
    file_path = Path(path)
    if not file_path.exists():
        raise ValidationFailure(f"diary file not found: {file_path}")
    return parse_diary_text(file_path.read_text(encoding="utf-8"))
