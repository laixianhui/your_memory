"""Markdown diary frontmatter parser."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date as date_type
from pathlib import Path

import yaml

from .errors import ValidationFailure

_FRONTMATTER = re.compile(r"\A---[ \t]*\r?\n(.*?)^---[ \t]*(?:\r?\n|\Z)", re.MULTILINE | re.DOTALL)
_NUMBERED_ITEM = re.compile(r"^\d+[.)]\s+(.*)$")
_SECTION_NAMES = {
    "summary": {"summary", "摘要", "概述", "今天完成", "今日完成", "完成情况", "today"},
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


def _section_items(text: str) -> list[str]:
    """Extract bullets, numbered items and plain paragraphs.

    A section that mixes bullet items and prose keeps both instead of silently
    dropping the prose.
    """

    values: list[str] = []
    paragraph: list[str] = []

    def flush() -> None:
        if paragraph:
            values.append(" ".join(part.strip() for part in paragraph if part.strip()).strip())
            paragraph.clear()

    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            flush()
            continue
        if stripped.startswith(("- ", "* ", "+ ")):
            flush()
            item = stripped[2:].strip()
            if item:
                values.append(item)
            continue
        numbered = _NUMBERED_ITEM.match(stripped)
        if numbered:
            flush()
            item = numbered.group(1).strip()
            if item:
                values.append(item)
            continue
        paragraph.append(stripped)
    flush()
    return [value for value in values if value]


def _validate_date(value: str) -> None:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValidationFailure("diary date must use YYYY-MM-DD")
    try:
        date_type.fromisoformat(value)
    except ValueError as exc:
        raise ValidationFailure(f"invalid diary date: {value}") from exc


def parse_diary_text(text: str) -> DiaryEntry:
    raw = text
    normalized = text.lstrip("\ufeff")
    front: dict = {}
    body = normalized
    match = _FRONTMATTER.match(normalized)
    if match:
        try:
            loaded = yaml.safe_load(match.group(1)) or {}
        except (yaml.YAMLError, ValueError) as exc:
            raise ValidationFailure(f"invalid diary frontmatter: {exc}") from exc
        if not isinstance(loaded, dict):
            raise ValidationFailure("diary frontmatter must be a mapping")
        front = loaded
        body = normalized[match.end() :].lstrip("\r\n")
    elif normalized.startswith("---"):
        raise ValidationFailure("diary frontmatter is missing a closing --- line")

    project = str(front.get("project") or "").strip()
    date = str(front.get("date") or "").strip()
    visibility = str(front.get("visibility") or "chat").strip()
    if visibility not in {"chat", "private"}:
        raise ValidationFailure("diary visibility must be chat or private")
    if not project or not date:
        raise ValidationFailure("diary requires project and date")
    _validate_date(date)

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
        summary = next((section for name, section in sections.items() if name != "summary" and section), "")
    if not summary:
        raise ValidationFailure("diary requires a summary or 今天完成 section")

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
        decisions=_section_items(sections.get("decisions", "")),
        blockers=_section_items(sections.get("blockers", "")),
        next_steps=_section_items(sections.get("next_steps", "")),
        tags=[str(tag) for tag in tags],
        visibility=visibility,
        raw=raw,
    )


def parse_diary_file(path: str | Path) -> DiaryEntry:
    file_path = Path(path)
    if not file_path.exists():
        raise ValidationFailure(f"diary file not found: {file_path}")
    return parse_diary_text(file_path.read_text(encoding="utf-8-sig"))
