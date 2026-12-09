"""Token budgeting helpers.

Chinese characters count as one token; other text uses a four-character
approximation from the design document.
"""

from __future__ import annotations

import unicodedata


def count_tokens(text: str | None) -> int:
    if not text:
        return 0
    chinese = 0
    other = 0
    for char in text:
        if "\u4e00" <= char <= "\u9fff":
            chinese += 1
        elif not char.isspace():
            other += 1
    return chinese + (other + 3) // 4


def truncate_tokens(text: str | None, max_tokens: int) -> str:
    if not text or max_tokens <= 0:
        return ""
    if count_tokens(text) <= max_tokens:
        return text
    result: list[str] = []
    used = 0
    for char in text:
        cost = 1 if "\u4e00" <= char <= "\u9fff" else 0.25
        if used + cost > max_tokens:
            break
        result.append(char)
        used += cost
    return "".join(result)
