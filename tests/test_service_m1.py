from __future__ import annotations

import asyncio
import os
from datetime import datetime, timezone

import pytest
from starlette.testclient import TestClient

from steelhead.config import load_settings
from steelhead.errors import ScopeForbidden
from steelhead.mcp_server import build_server, create_http_app
from steelhead.service import MemoryService
from steelhead.store import Store

FIXED = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)


@pytest.fixture()
def runtime(tmp_path):
    settings = load_settings(tmp_path / "home")
    store = Store(tmp_path / "home" / "data" / "steelhead.sqlite", clock=lambda: FIXED)
    chat = MemoryService(store, settings, "chat")
    work = MemoryService(store, settings, "work")
    try:
        yield settings, store, chat, work
    finally:
        store.close()


def core_card(store: Store):
    result = store.create(
        scope="core",
        category="personality",
        kind="reflection",
        text="用户偏好简洁、直接、尊重边界的协作方式。",
        canonical_key="personality.card",
        source={"client": "test"},
        user_confirmed=True,
        confirmation_message_id="msg-1",
        pinned=True,
    )
    store.review(result.item_id, approve=True)
    return result.item_id


def test_bootstrap_loads_personality_first(runtime):
    settings, store, chat, work = runtime
    card_id = core_card(store)
    result = chat.memory_session_start(first_message="你好")
    bootstrap = result["session_bootstrap"]
    assert list(bootstrap["sections"])[0] == "personality"
    assert bootstrap["personality_first"] is True
    assert bootstrap["personality_card_missing"] is False
    assert bootstrap["sections"]["personality"][0]["item_id"] == card_id
    assert bootstrap["usage"]["time"].startswith("Use memory_timeline")
    assert bootstrap["allowed_scopes"]["read"] == ["chat", "core", "diary"]
    assert bootstrap["allowed_scopes"]["write"] == ["chat", "core"]


def test_bootstrap_flags_missing_personality(runtime):
    settings, store, chat, work = runtime
    result = chat.memory_session_start()
    assert result["session_bootstrap"]["personality_card_missing"] is True
    assert result["session_bootstrap"]["sections"]["personality"] == []


def test_profile_scope_isolation(runtime):
    settings, store, chat, work = runtime
    with pytest.raises(ScopeForbidden):
        chat.memory_remember(scope="work", category="project", kind="state", text="工作秘密")
    work.memory_remember(scope="work", category="project", kind="state", text="工作项目状态")
    with pytest.raises(ScopeForbidden):
        chat.memory_recall(query="项目", scope="work")
    with pytest.raises(ScopeForbidden):
        work.memory_recall(query="关系", scope="chat")


def test_auto_session_bootstrap(runtime):
    settings, store, chat, work = runtime
    result = chat.memory_remember(scope="chat", category="episodic", kind="event", text="用户今天很累")
    assert result["session_id"]
    assert "session_bootstrap" in result
    assert result["session_bootstrap"]["profile"] == "chat"


def test_gist_masks_recall(runtime):
    settings, store, chat, work = runtime
    created = chat.memory_remember(scope="chat", category="episodic", kind="event", text="canary原始内容")
    store.gistify(created["item_id"], "用户最近比较疲惫")
    result = chat.memory_recall(query="疲惫", scope="chat")
    assert result["items"]
    assert result["items"][0]["text"] is None
    assert "canary" not in (result["items"][0]["content"] or "")


def test_diary_visibility(runtime):
    settings, store, chat, work = runtime
    pub = work.diary_publish(project="steelhead", date="2026-12-08", title="进展", summary="完成了存储内核", visibility="chat")
    private = work.diary_publish(project="steelhead", date="2026-12-08", title="私密", summary="私有细节", visibility="private")
    chat_items = chat.diary_read(query="", project="steelhead")["items"]
    assert {item["item_id"] for item in chat_items} == {pub["item_id"]}
    work_items = work.diary_read(query="", project="steelhead")["items"]
    assert {item["item_id"] for item in work_items} == {pub["item_id"], private["item_id"]}
    assert chat_items[0]["trust_level"] == "external_reference"


def test_mcp_tool_lists_are_profile_scoped(runtime):
    settings, store, chat, work = runtime
    chat_tools = asyncio.run(build_server(chat).list_tools())
    maint_tools = asyncio.run(build_server(chat, maintenance=True).list_tools())
    chat_names = {tool.name for tool in chat_tools}
    maint_names = {tool.name for tool in maint_tools}
    assert "memory_remember" in chat_names
    assert "maintenance_next_task" not in chat_names
    assert "maintenance_next_task" in maint_names
    assert "memory_restore" not in chat_names
    assert "memory_purge" not in chat_names


def test_http_token_route_mismatch(runtime, monkeypatch):
    settings, store, chat, work = runtime
    monkeypatch.setenv("STEELHEAD_CHAT_TOKEN", "chat-token")
    monkeypatch.setenv("STEELHEAD_WORK_TOKEN", "work-token")
    monkeypatch.setenv("STEELHEAD_CHAT_MAINT_TOKEN", "maint-token")
    app = create_http_app(settings)
    with TestClient(app, base_url="http://127.0.0.1:8787") as client:
        response = client.post("/mcp/work", headers={"Authorization": "Bearer chat-token"}, json={})
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "PROFILE_MISMATCH"
        response = client.post("/mcp/work", headers={"Authorization": "Bearer nope"}, json={})
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "INVALID_TOKEN"


def test_mcp_call_tool_returns_memory_payload(runtime):
    settings, store, chat, work = runtime
    server = build_server(chat)
    result = asyncio.run(server.call_tool("memory_session_start", {}))
    assert result.is_error is False
    text = result.content[0].text
    assert "session_id" in text
    assert "personality_card_missing" in text
    assert "Operating rules" in server.instructions
    assert "usage" in text


def test_http_mcp_initialize_with_correct_token(runtime, monkeypatch):
    settings, store, chat, work = runtime
    monkeypatch.setenv("STEELHEAD_CHAT_TOKEN", "chat-token")
    monkeypatch.setenv("STEELHEAD_WORK_TOKEN", "work-token")
    monkeypatch.setenv("STEELHEAD_CHAT_MAINT_TOKEN", "maint-token")
    app = create_http_app(settings)
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "pytest", "version": "0.1"},
        },
    }
    with TestClient(app, base_url="http://127.0.0.1:8787") as client:
        for route_path, token in (
            ("/mcp", "chat-token"),
            ("/mcp/work", "work-token"),
            ("/mcp/maintenance/chat", "maint-token"),
        ):
            response = client.post(
                route_path,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/json, text/event-stream",
                    "Content-Type": "application/json",
                },
                json=body,
            )
            assert response.status_code == 200, response.text
            assert "steelhead" in response.text.lower()
