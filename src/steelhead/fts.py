"""Chinese keyword indexing helpers.

The application never accepts raw FTS MATCH expressions. Query text is
tokenized, quoted and joined with OR.
"""

from __future__ import annotations

import logging
import re
import unicodedata

import jieba

jieba.setLogLevel(logging.WARNING)

_PUNCT_ONLY = re.compile(r"^[^\w\u4e00-\u9fff]+$", re.UNICODE)


def tokenize(text: str | None) -> list[str]:
    if not text:
        return []
    result: list[str] = []
    seen: set[str] = set()
    for token in jieba.cut_for_search(text):
        cleaned = token.strip()
        if not cleaned or _PUNCT_ONLY.match(cleaned):
            continue
        key = cleaned.casefold()
        if key in seen:
            continue
        seen.add(key)
        result.append(cleaned)
    return result


def terms_for(text: str | None) -> str:
    return " ".join(tokenize(text))


def tag_terms_for(tags: list[str] | tuple[str, ...]) -> str:
    return terms_for(" ".join(tags))


def build_match_query(query: str, max_terms: int = 16) -> str | None:
    tokens = tokenize(query)[:max_terms]
    if not tokens:
        return None
    quoted = []
    for token in tokens:
        escaped = token.replace('"', '""')
        quoted.append(f'"{escaped}"')
    return " OR ".join(quoted)


def is_single_character_query(query: str) -> bool:
    chars = [ch for ch in unicodedata.normalize("NFKC", query).strip() if not ch.isspace()]
    return 0 < len(chars) <= 1


def escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
