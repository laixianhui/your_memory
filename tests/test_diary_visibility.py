from __future__ import annotations

from datetime import datetime, timezone

import pytest

from steelhead.config import load_settings
from steelhead.errors import ScopeForbidden
from steelhead.service import MemoryService
from steelhead.store import Store

FIXED = datetime(2026, 12, 9, 4, 0, tzinfo=timezone.utc)


@pytest.fixture()
def runtime(tmp_path):
    settings = load_settings(tmp_path / "home")
    store = Store(tmp_path / "home" / "data" / "steelhead.sqlite", clock=lambda: FIXED)
    chat = MemoryService(store, settings, "chat")
    work = MemoryService(store, settings, "work")
    try:
        yield store, chat, work
    finally:
        store.close()


@pytest.fixture()
def entries(runtime):
    store, chat, work = runtime
    public = work.diary_publish(
        project="steelhead",
        date="2026-12-09",
        title="public",
        summary="orangepublic",
        visibility="chat",
    )
    private = work.diary_publish(
        project="steelhead",
        date="2026-12-09",
        title="private",
        summary="blueprivate",
        visibility="private",
    )
    return store, chat, work, public["item_id"], private["item_id"]


def test_chat_recall_excludes_private_diary(entries):
    _, chat, work, public_id, private_id = entries

    chat_items = chat.memory_recall(scope="diary", limit=50)["items"]
    assert [item["item_id"] for item in chat_items] == [public_id]
    assert chat.memory_recall(query="blueprivate", scope="diary")["items"] == []

    work_items = work.memory_recall(query="blueprivate", scope="diary")["items"]
    assert [item["item_id"] for item in work_items] == [private_id]


def test_chat_recall_without_scope_does_not_leak_private_diary(entries):
    _, chat, _, _, private_id = entries

    items = chat.memory_recall(query="blueprivate")["items"]
    assert all(item["item_id"] != private_id for item in items)


def test_chat_timeline_excludes_private_diary(entries):
    _, chat, work, public_id, private_id = entries

    assert [item["item_id"] for item in chat.memory_timeline(scope="diary", limit=50)["items"]] == [public_id]
    assert private_id not in {
        item["item_id"] for item in chat.memory_timeline(limit=50)["items"]
    }
    assert private_id in {
        item["item_id"] for item in work.memory_timeline(limit=50)["items"]
    }


def test_chat_bootstrap_excludes_private_diary(entries):
    _, chat, work, _, private_id = entries

    chat_bootstrap = chat.memory_session_start(first_message="blueprivate")
    assert private_id not in {
        item["item_id"]
        for item in chat_bootstrap["session_bootstrap"]["sections"].get("diary", [])
    }

    work_bootstrap = work.memory_session_start(first_message="blueprivate")
    assert private_id in {
        item["item_id"]
        for item in work_bootstrap["session_bootstrap"]["sections"].get("diary", [])
    }


def test_chat_history_rejects_private_diary(entries):
    _, chat, work, public_id, private_id = entries

    with pytest.raises(ScopeForbidden):
        chat.memory_history(item_id=private_id)

    assert [
        item["item_id"] for item in work.memory_history(item_id=private_id)["items"]
    ] == [private_id]
    assert [
        item["item_id"] for item in chat.memory_history(item_id=public_id)["items"]
    ] == [public_id]


def test_chat_diary_read_filters_visibility_before_limit(runtime):
    _, chat, work = runtime
    for index in range(3):
        work.diary_publish(
            project="steelhead",
            date="2026-12-09",
            title=f"private-{index}",
            summary=f"blueprivate{index}",
            visibility="private",
        )
    public = work.diary_publish(
        project="steelhead",
        date="2026-12-09",
        title="public",
        summary="orangepublic",
        visibility="chat",
    )

    items = chat.diary_read(limit=1)["items"]
    assert [item["item_id"] for item in items] == [public["item_id"]]


def test_store_search_and_timeline_apply_diary_visibility(entries):
    store, _, _, public_id, _ = entries

    search_items = store.search(
        "",
        scopes=["diary"],
        limit=50,
        diary_visibility="chat",
    )
    timeline_items = store.timeline(
        scopes=["diary"],
        limit=50,
        diary_visibility="chat",
    )
    assert [item["item_id"] for item in search_items] == [public_id]
    assert [item["item_id"] for item in timeline_items] == [public_id]
