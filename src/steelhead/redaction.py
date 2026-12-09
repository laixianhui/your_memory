"""Redaction for the work-diary -> chat-diary bridge."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable

from .errors import RedactionRejected

_CODE_BLOCK = re.compile(r"```.*?```", re.DOTALL)
_DIFF_BLOCK = re.compile(r"^(?:diff --git|@@|\+\+\+|\-\-\-).*$", re.MULTILINE)
_SECRET_PATTERNS = [
    re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"\bghp_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bxox[bp]-[A-Za-z0-9-]{10,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"),
]
_PEM = re.compile(r"-----BEGIN [^-]+-----.*?-----END [^-]+-----", re.DOTALL)
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_PRIVATE_IP = re.compile(r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[0-1])\.\d{1,3}\.\d{1,3})\b")
_ABSOLUTE_PATH = re.compile(r"(?:[A-Za-z]:\\[^\s]+|/(?:home|Users|var|etc|opt|tmp)/[^\s]+)")
_KEY_VALUE = re.compile(r"(?i)\b(api[_-]?key|secret|token|password)\s*[:=]\s*[^\s,;]+")


@dataclass(frozen=True)
class RedactionResult:
    text: str
    original_length: int
    redacted_length: int

    @property
    def removed_ratio(self) -> float:
        if self.original_length == 0:
            return 0.0
        return 1.0 - (self.redacted_length / self.original_length)


def redact_text(text: str | None, *, custom_terms: Iterable[str] = (), extra_patterns: Iterable[str] = ()) -> RedactionResult:
    original = text or ""
    cleaned = original
    cleaned = _CODE_BLOCK.sub("", cleaned)
    cleaned = _DIFF_BLOCK.sub("", cleaned)
    cleaned = _PEM.sub("[REDACTED_PEM]", cleaned)
    for pattern in _SECRET_PATTERNS:
        cleaned = pattern.sub("[REDACTED_SECRET]", cleaned)
    cleaned = _KEY_VALUE.sub(lambda m: f"{m.group(1)}=[REDACTED]", cleaned)
    cleaned = _EMAIL.sub("[REDACTED_EMAIL]", cleaned)
    cleaned = _PHONE.sub("[REDACTED_PHONE]", cleaned)
    cleaned = _PRIVATE_IP.sub("[REDACTED_IP]", cleaned)
    cleaned = _ABSOLUTE_PATH.sub("[REDACTED_PATH]", cleaned)
    for term in custom_terms:
        if term:
            cleaned = cleaned.replace(term, "[REDACTED_TERM]")
    for pattern in extra_patterns:
        if pattern:
            try:
                cleaned = re.sub(pattern, "[REDACTED]", cleaned)
            except re.error:
                continue
    return RedactionResult(cleaned.strip(), len(original), len(cleaned.strip()))


def redact_diary_fields(
    *,
    project: str,
    date: str,
    title: str,
    summary: str,
    decisions: list[str],
    blockers: list[str],
    next_steps: list[str],
    tags: list[str],
    custom_terms: Iterable[str] = (),
    extra_patterns: Iterable[str] = (),
) -> dict:
    originals = [title, summary, *decisions, *blockers, *next_steps]
    total_original = sum(len(value) for value in originals)
    total_clean = 0
    cleaned = {
        "project": project,
        "date": date,
        "title": "",
        "summary": "",
        "decisions": [],
        "blockers": [],
        "next_steps": [],
        "tags": list(tags),
    }
    title_result = redact_text(title, custom_terms=custom_terms, extra_patterns=extra_patterns)
    cleaned["title"] = title_result.text
    total_clean += len(title_result.text)
    summary_result = redact_text(summary, custom_terms=custom_terms, extra_patterns=extra_patterns)
    cleaned["summary"] = summary_result.text
    total_clean += len(summary_result.text)
    for field, values in (("decisions", decisions), ("blockers", blockers), ("next_steps", next_steps)):
        for value in values:
            result = redact_text(value, custom_terms=custom_terms, extra_patterns=extra_patterns)
            cleaned[field].append(result.text)
            total_clean += len(result.text)
    if total_original and 1.0 - (total_clean / total_original) > 0.5:
        raise RedactionRejected("diary redaction removed more than 50% of the body")
    return cleaned
