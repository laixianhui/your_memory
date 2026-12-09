from __future__ import annotations

from datetime import datetime, timezone

import pytest

from steelhead.errors import DuplicateKey, InvalidState, StaleWrite
from steelhead.store import Store

FIXED = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)


@pytest.fixture()
def store(tmp_path):
    instance = Store(tmp_path / "memory.sqlite", clock=lambda: FIXED)
    try:
        yield instance
    finally:
        instance.close()


def create(store, text="用户喜欢简洁、直接的沟通方式", **kwargs):
    values = {
        "scope": "chat",
        "category": "episodic",
        "kind": "event",
        "text": text,
        "source": {"client": "test", "conversation_id": "c1"},
        "tags": ["沟通"],
    }
    values.update(kwargs)
    return store.create(**values)


def core_create(store, text="用户偏好简洁回答", key="preference.communication.length"):
    return store.create(
        scope="core",
        category="personality",
        kind="preference",
        text=text,
        source={"client": "test"},
        canonical_key=key,
        user_confirmed=True,
        confirmation_message_id="msg-confirm-1",
    )


def test_create_update_and_history(store):
    first = create(store, "用户喜欢简洁回答")
    item = store.get_item(first.item_id)
    assert item["status"] == "active"
    assert item["text"] == "用户喜欢简洁回答"
    assert item["fidelity"] == "full"

    second = store.update(first.item_id, {"text": "用户喜欢直接回答"}, source={"client": "test"})
    assert second.item_id != first.item_id
    history = store.history(second.item_id)
    assert [row["status"] for row in history] == ["superseded", "active"]
    assert history[1]["text"] == "用户喜欢直接回答"


def test_expected_version_conflict(store):
    first = create(store)
    with pytest.raises(StaleWrite):
        store.update(first.item_id, {"text": "新内容"}, expected_version=999, source={"client": "test"})


def test_core_pending_review_and_old_version_stays_active(store):
    first = core_create(store)
    assert store.get_item(first.item_id)["status"] == "pending"
    assert store.search("简洁", scopes=["core"]) == []

    approved = store.review(first.item_id, approve=True)
    assert store.get_item(first.item_id)["status"] == "active"

    second = store.update(
        first.item_id,
        {"text": "用户偏好更直接的回答"},
        source={"client": "test"},
        user_confirmed=True,
        confirmation_message_id="msg-confirm-2",
    )
    assert store.get_item(second.item_id)["status"] == "pending"
    assert store.get_item(first.item_id)["status"] == "active"

    third = store.update(
        first.item_id,
        {"text": "用户偏好非常直接的回答"},
        source={"client": "test"},
        user_confirmed=True,
        confirmation_message_id="msg-confirm-3",
    )
    assert store.get_item(second.item_id)["status"] == "rejected"
    assert store.get_item(third.item_id)["status"] == "pending"

    store.review(third.item_id, approve=True)
    assert store.get_item(third.item_id)["status"] == "active"
    assert store.get_item(first.item_id)["status"] == "superseded"


def test_core_reject_keeps_parent_active(store):
    first = core_create(store)
    store.review(first.item_id, approve=True)
    second = store.update(
        first.item_id,
        {"text": "候选内容"},
        source={"client": "test"},
        user_confirmed=True,
        confirmation_message_id="msg-confirm-2",
    )
    store.review(second.item_id, approve=False)
    assert store.get_item(second.item_id)["status"] == "rejected"
    assert store.get_item(first.item_id)["status"] == "active"


def test_duplicate_key_rejected(store):
    first = core_create(store)
    store.review(first.item_id, approve=True)
    with pytest.raises(DuplicateKey):
        core_create(store, text="另一条")


def test_gistify_restore_and_derived_stale(store):
    first = create(store, "canary-original-123")
    second = store.update(first.item_id, {"text": "canary-original-456"}, source={"client": "test"})
    derived = store.create(
        scope="chat",
        category="episodic",
        kind="reflection",
        text="反思内容",
        source={"client": "test"},
        derived_from=[second.item_id],
    )
    denied = store.create(
        scope="chat",
        category="episodic",
        kind="event",
        text="不应出现",
        source={"client": "test"},
    )

    store.gistify(second.item_id, "用户偏好简洁回答", fidelity="summary")

    assert store.get_item(first.item_id)["fidelity"] == "summary"
    assert store.get_item(second.item_id)["fidelity"] == "summary"
    assert store.get_item(first.item_id)["text"] is None
    assert store.get_item(first.item_id)["content"] == "用户偏好简洁回答"
    assert store.get_item(derived.item_id)["status"] == "stale"
    assert all("canary" not in (row["content"] or "") for row in store.search("canary", scopes=["chat"]))
    assert any(row["item_id"] == denied.item_id for row in store.search("不应出现", scopes=["chat"]))

    store.restore(second.item_id)
    assert store.get_item(first.item_id)["fidelity"] == "full"
    assert store.get_item(second.item_id)["fidelity"] == "full"
    assert any("canary-original-456" in (row["content"] or "") for row in store.search("canary", scopes=["chat"], limit=10))


def test_forget_purge_and_rebuild_do_not_restore_text(store):
    first = create(store, "需要彻底删除的原文 canary")
    second = store.update(first.item_id, {"text": "需要彻底删除的原文 v2 canary"}, source={"client": "test"})
    store.forget(second.item_id, granularity="chain")
    assert store.get_item(first.item_id)["status"] == "deleted"
    assert store.get_item(second.item_id)["status"] == "deleted"

    store.purge(second.item_id)
    assert store.get_item(first.item_id)["status"] == "purged"
    assert store.get_item(second.item_id)["text"] is None
    assert all("canary" not in (row["content"] or "") for row in store.search("canary", scopes=["chat"]))

    events = store.conn.execute(
        "SELECT event_type, payload_json, purged_json FROM memory_events ORDER BY seq"
    ).fetchall()
    content_events = [row for row in events if row["event_type"] in {"memory.create", "memory.update"}]
    assert content_events
    assert all(row["payload_json"] is None and row["purged_json"] for row in content_events)

    stats = store.rebuild()
    assert stats["items"] == 2
    assert store.get_item(first.item_id)["status"] == "purged"
    assert store.get_item(second.item_id)["text"] is None
    assert store.doctor()["ok"] is True


def test_purge_requires_deleted_chain(store):
    first = create(store)
    with pytest.raises(InvalidState):
        store.purge(first.item_id)


def test_review_only_pending(store):
    first = create(store)
    with pytest.raises(InvalidState):
        store.review(first.item_id, approve=True)


def test_fts_search_and_single_character_fallback(store):
    create(store, "用户喜欢简洁直接的沟通方式")
    assert store.search("简洁", scopes=["chat"])
    assert store.search("直", scopes=["chat"])
    assert store.search('" OR 1', scopes=["chat"]) == []


def test_backup_and_doctor(store, tmp_path):
    create(store)
    backup_path = store.backup(tmp_path / "backup.sqlite")
    assert backup_path.exists()
    copied = Store(backup_path, clock=lambda: FIXED)
    try:
        assert copied.stats()["memory_items"] == 1
        assert copied.doctor()["ok"] is True
    finally:
        copied.close()
