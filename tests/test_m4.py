from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from steelhead.config import load_settings
from steelhead.errors import ModeUnavailable
from steelhead.service import MemoryService
from steelhead.store import Store
from steelhead.timeutil import resolve_time_expression
from steelhead.vector import FakeEmbeddingProvider, VectorIndex

FIXED = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)


@pytest.fixture()
def runtime(tmp_path):
    base_settings = load_settings(tmp_path / "home")
    settings = replace(base_settings, embeddings_enabled=True, embedding_model="fake", embedding_dim=8)
    store = Store(tmp_path / "home" / "data" / "steelhead.sqlite", clock=lambda: FIXED)
    service = MemoryService(store, settings, "chat", embedding_provider=FakeEmbeddingProvider(8))
    try:
        yield settings, store, service
    finally:
        store.close()


def test_semantic_recall_uses_optional_provider(runtime):
    settings, store, service = runtime
    first = service.memory_remember(scope="chat", category="episodic", kind="event", text="用户喜欢简洁回答")
    second = service.memory_remember(scope="chat", category="episodic", kind="event", text="周末去山里徒步")
    result = service.memory_recall(query="简洁回答", scope="chat", mode="semantic", limit=5)
    assert result["mode"] == "semantic"
    assert result["items"]
    assert result["items"][0]["item_id"] == first["item_id"]
    assert store.conn.execute("SELECT count(*) FROM memory_vectors").fetchone()[0] == 2
    assert second["item_id"] != first["item_id"]


def test_semantic_mode_disabled(runtime):
    settings, store, service = runtime
    disabled = replace(settings, embeddings_enabled=False)
    service2 = MemoryService(store, disabled, "chat")
    with pytest.raises(ModeUnavailable):
        service2.memory_recall(query="简洁", mode="semantic")


def test_vector_rebuild(runtime):
    settings, store, service = runtime
    service.memory_remember(scope="chat", category="episodic", kind="event", text="索引重建测试")
    index = VectorIndex(store, settings, provider=FakeEmbeddingProvider(8))
    count = index.rebuild()
    assert count >= 1
    assert store.conn.execute("SELECT count(*) FROM memory_vectors").fetchone()[0] == count


def test_time_expressions_for_week_month_year():
    tz = ZoneInfo("Asia/Shanghai")
    now = datetime(2026, 12, 8, 12, 0, tzinfo=tz)
    for expression, precision in (("本周", "week"), ("上周", "week"), ("本月", "month"), ("上个月", "month"), ("今年", "year"), ("去年", "year")):
        resolved = resolve_time_expression(expression, now=now, tz=tz)
        assert resolved is not None
        assert resolved.occurred_ms is not None
        assert resolved.precision == precision


def test_personality_card_updates_through_pending_review(tmp_path):
    base_settings = load_settings(tmp_path / "home")
    store = Store(tmp_path / "home" / "data" / "steelhead.sqlite", clock=lambda: FIXED)
    service = MemoryService(store, base_settings, "chat", maintenance=True)
    try:
        card = store.create(
            scope="core",
            category="personality",
            kind="reflection",
            text="沟通：简洁直接。",
            canonical_key="personality.card",
            source={"client": "test"},
            user_confirmed=True,
            confirmation_message_id="card-v1",
        )
        store.review(card.item_id, approve=True)
        evidence = store.create(
            scope="core",
            category="personality",
            kind="preference",
            text="用户重视边界。",
            source={"client": "test"},
            user_confirmed=True,
            confirmation_message_id="evidence-1",
        )
        store.review(evidence.item_id, approve=True)
        scan = service.maintenance_scan()
        assert scan["task_ids"]
        task = service.maintenance_next_task()["task"]
        assert task["task_type"] == "personality_card"
        assert task["target_id"] == card.item_id
        service.maintenance_submit(
            task_id=task["task_id"],
            result={"text": "沟通：简洁直接。边界：重视边界。", "derived_from": [evidence.item_id]},
        )
        pending = [item for item in store.pending_reviews() if item["canonical_key"] == "personality.card"]
        assert pending
        assert store.get_item(card.item_id)["status"] == "active"
        store.review(pending[0]["item_id"], approve=True)
        assert store.get_item(card.item_id)["status"] == "superseded"
    finally:
        store.close()
