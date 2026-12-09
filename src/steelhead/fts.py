"""Chinese keyword indexing helpers.

Indexing preserves token repetition so SQLite FTS5 BM25 can calculate term
frequency. Query construction deduplicates tokens, removes stopwords and never
accepts raw MATCH expressions.
"""

from __future__ import annotations

import hashlib
import logging
import re
import unicodedata
from pathlib import Path

import jieba

jieba.setLogLevel(logging.WARNING)

_PUNCT_ONLY = re.compile(r"^[^\w\u4e00-\u9fff]+$", re.UNICODE)
_USERDICT_HASH = "none"

# Lightweight mixed Chinese/English stopword list. It is intentionally
# conservative: content words, names and domain terms must survive.
STOPWORDS = frozenset(
    """
    的 了 着 过 我 你 他 她 它 我们 你们 他们 她们 自己 这个 那个 这些 那些
    是 在 有 和 与 及 或 就 都 也 很 还 被 把 对 从 到 为 上 下 中 里 个
    这 那 什么 怎么 为什么 如何 哪个 哪些 以前 之前 是不是 说过 类似 话
    可能 其实 然后 因为 所以 但是 如果 可以 一个 一些 请问 帮我 一下
    能否 是否 关于 对于 以及 进行 已经 比较 非常 真的 觉得 知道 记得
    告诉 说说 再次 仍然 只是 还是 就是 没有 不是 不要 需要 应该 想 要
    说 看 听 做 用 给 让 呗 吧 吗 呢 啊 呀 哦 嗯 用户
    the a an and or of to in on for with is are was were be been being
    it this that these those i you he she we they my your our their me us
    them do does did can could should would will what when where why how
    about from as at by if then than so not no yes please help
    """.split()
)


def configure_userdict(path: str | Path | None) -> str:
    """Load a jieba user dictionary and return its content hash."""

    global _USERDICT_HASH
    if path is None:
        return _USERDICT_HASH
    dict_path = Path(path)
    if not dict_path.exists():
        return _USERDICT_HASH
    data = dict_path.read_bytes()
    jieba.load_userdict(str(dict_path))
    _USERDICT_HASH = hashlib.sha256(data).hexdigest()
    return _USERDICT_HASH


def userdict_hash() -> str:
    return _USERDICT_HASH


def tokenize(text: str | None) -> list[str]:
    """Tokenize for indexing. Duplicate tokens are preserved for BM25 TF."""

    if not text:
        return []
    result: list[str] = []
    for token in jieba.cut_for_search(text):
        cleaned = token.strip()
        if not cleaned or _PUNCT_ONLY.match(cleaned):
            continue
        result.append(cleaned)
    return result


def query_tokens(text: str | None, *, max_terms: int | None = None) -> list[str]:
    """Tokenize a query, remove stopwords and deduplicate preserving order."""

    if not text:
        return []
    result: list[str] = []
    seen: set[str] = set()
    for token in tokenize(text):
        key = token.casefold()
        if key in STOPWORDS or key in seen:
            continue
        seen.add(key)
        result.append(token)
        if max_terms is not None and len(result) >= max_terms:
            break
    return result


def terms_for(text: str | None) -> str:
    return " ".join(tokenize(text))


def tag_terms_for(tags: list[str] | tuple[str, ...]) -> str:
    return terms_for(" ".join(tags))


def build_match_query(query: str, max_terms: int = 16) -> str | None:
    tokens = query_tokens(query, max_terms=max_terms)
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
