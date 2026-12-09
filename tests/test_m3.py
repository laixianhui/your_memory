from __future__ import annotations

from datetime import datetime, timezone

import pytest

from steelhead.config import load_settings
from steelhead.diary import parse_diary_text
from steelhead.errors import RedactionRejected
from steelhead.redaction import redact_diary_fields, redact_text
from steelhead.service import MemoryService
from steelhead.store import Store

FIXED = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)

DIARY = """---
project: steelhead
date: 2026-12-08
visibility: chat
tags: [memory, mcp]
---
# 完成存储内核

今天完成了事件物化，联系 me@example.com，token=sk-abcdefgh12345678。

## 决策
- 使用 SQLite WAL
- 不实现 P2P

## 卡点
- 需要继续补测试

## 下一步
- 实现 MCP
"""


def test_parse_diary_frontmatter_and_sections():
    entry = parse_diary_text(DIARY)
    assert entry.project == "steelhead"
    assert entry.title == "完成存储内核"
    assert "事件物化" in entry.summary
    assert entry.decisions == ["使用 SQLite WAL", "不实现 P2P"]
    assert entry.blockers == ["需要继续补测试"]
    assert entry.next_steps == ["实现 MCP"]
    assert entry.visibility == "chat"


def test_redaction_removes_secrets_and_paths():
    result = redact_text("token=sk-abcdefgh12345678 me@example.com C:\\Users\\me\\secret.txt")
    assert "sk-abcdefgh12345678" not in result.text
    assert "me@example.com" not in result.text
    assert "secret.txt" not in result.text
    assert "[REDACTED" in result.text


def test_redaction_rejects_majority_removal():
    text = "```python\nprint('secret')\n```"
    with pytest.raises(RedactionRejected):
        redact_diary_fields(
            project="p", date="2026-12-08", title="t", summary=text,
            decisions=[], blockers=[], next_steps=[], tags=[],
        )


def test_diary_publish_redacts_and_chat_reads_visible_only(tmp_path):
    settings = load_settings(tmp_path / "home")
    store = Store(tmp_path / "home" / "data" / "steelhead.sqlite", clock=lambda: FIXED)
    work = MemoryService(store, settings, "work")
    chat = MemoryService(store, settings, "chat")
    try:
        result = work.diary_publish(
            project="steelhead",
            date="2026-12-08",
            title="安全发布",
            summary="联系 me@example.com，token=sk-abcdefgh12345678",
            decisions=["使用 WAL"],
            visibility="chat",
        )
        item = store.get_item(result["item_id"])
        assert "me@example.com" not in item["content"]
        assert "sk-abcdefgh12345678" not in item["content"]
        assert chat.diary_read(query="", project="steelhead")["items"]
    finally:
        store.close()
