from __future__ import annotations

from datetime import datetime, timezone

import pytest

from steelhead.backup import create_backup, generate_key, restore_backup
from steelhead.config import load_settings
from steelhead.service import MemoryService
from steelhead.store import Store

FIXED = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)


@pytest.fixture()
def runtime(tmp_path):
    settings = load_settings(tmp_path / "home")
    store = Store(tmp_path / "home" / "data" / "steelhead.sqlite", clock=lambda: FIXED)
    chat = MemoryService(store, settings, "chat", maintenance=True)
    try:
        yield settings, store, chat
    finally:
        store.close()


def test_maintenance_gistify_task(runtime):
    settings, store, chat = runtime
    created = chat.memory_remember(scope="chat", category="episodic", kind="event", text="原始细节")
    enqueued = chat.maintenance_enqueue("gistify", target_id=created["item_id"])
    assert enqueued["task_id"]
    assert chat.maintenance_enqueue("gistify", target_id=created["item_id"])["deduplicated"] is True

    task = chat.maintenance_next_task()["task"]
    assert task["task_type"] == "gistify"
    result = chat.maintenance_submit(
        task_id=task["task_id"],
        result={"gist_text": "概括后的内容", "fidelity": "summary"},
    )
    assert result["status"] == "completed"
    assert store.get_item(created["item_id"])["fidelity"] == "summary"


def test_personality_card_scan_and_submit(runtime):
    settings, store, chat = runtime
    evidence = store.create(
        scope="core",
        category="personality",
        kind="preference",
        text="用户偏好简洁回答",
        source={"client": "test"},
        user_confirmed=True,
        confirmation_message_id="m1",
    )
    store.review(evidence.item_id, approve=True)
    scan = chat.maintenance_scan()
    assert scan["task_ids"]
    task = chat.maintenance_next_task()["task"]
    assert task["task_type"] == "personality_card"
    result = chat.maintenance_submit(
        task_id=task["task_id"],
        result={"text": "沟通：偏好简洁直接。", "derived_from": [evidence.item_id]},
    )
    assert result["status"] == "completed"
    pending = store.pending_reviews()
    assert pending and pending[0]["canonical_key"] == "personality.card"


def test_encrypted_backup_roundtrip(runtime, tmp_path):
    settings, store, chat = runtime
    chat.memory_remember(scope="chat", category="episodic", kind="event", text="备份内容")
    key = generate_key(tmp_path / "backup.key")
    encrypted = create_backup(store, tmp_path / "snapshot.sqlite.enc", key_path=key)
    assert encrypted.exists()

    restored_path = tmp_path / "restored.sqlite"
    restore_backup(encrypted, restored_path, key_path=key, yes=True)
    restored = Store(restored_path, clock=lambda: FIXED)
    try:
        assert restored.stats()["memory_items"] == 1
        assert restored.doctor()["ok"] is True
    finally:
        restored.close()


def test_backup_requires_explicit_restore_flag(runtime, tmp_path):
    settings, store, chat = runtime
    key = generate_key(tmp_path / "backup.key")
    encrypted = create_backup(store, tmp_path / "snapshot.sqlite.enc", key_path=key)
    with pytest.raises(Exception):
        restore_backup(encrypted, tmp_path / "restored.sqlite", key_path=key, yes=False)
