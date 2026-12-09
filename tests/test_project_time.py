from __future__ import annotations

import asyncio
import json
from datetime import datetime, timezone

import pytest

from steelhead.config import load_settings
from steelhead.mcp_server import build_server
from steelhead.service import MemoryService
from steelhead.store import Store

FIXED = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)


@pytest.fixture()
def runtime(tmp_path):
    settings = load_settings(tmp_path / "home")
    store = Store(tmp_path / "home" / "data" / "steelhead.sqlite", clock=lambda: FIXED)
    service = MemoryService(store, settings, "work")
    try:
        yield settings, store, service
    finally:
        store.close()


def remember(service, text, *, project, occurred_at=None, kind="state"):
    return service.memory_remember(
        scope="work",
        category="project",
        kind=kind,
        text=text,
        project=project,
        occurred_at=occurred_at,
        source={"client": "test"},
    )


def test_project_filter_is_applied_before_limit(runtime):
    settings, store, service = runtime
    target = remember(service, "部署完成 A", project="A")
    for index in range(5):
        remember(service, f"部署完成 B {index}", project="B")
    result = service.memory_recall(query="部署", scope="work", project="A", limit=1)
    assert result["mode"] == "keyword"
    assert result["time_keyword_detected"] is False
    assert [item["item_id"] for item in result["items"]] == [target["item_id"]]


def test_timeline_filters_project_and_date(runtime):
    settings, store, service = runtime
    yesterday_a = remember(service, "昨天部署 A", project="A", occurred_at="昨天")
    today_a = remember(service, "今天设计 A", project="A", occurred_at="今天")
    remember(service, "昨天部署 B", project="B", occurred_at="昨天")
    result = service.memory_timeline(
        from_time="昨天",
        to_time="昨天",
        scope="work",
        project="A",
    )
    ids = [item["item_id"] for item in result["items"]]
    assert yesterday_a["item_id"] in ids
    assert today_a["item_id"] not in ids
    assert all(item["project"] == "A" for item in result["items"])


def test_recall_time_keyword_triggers_filtered_flow(runtime):
    settings, store, service = runtime
    yesterday_a = remember(service, "昨天部署 A", project="A", occurred_at="昨天")
    remember(service, "今天部署 A", project="A", occurred_at="今天")
    remember(service, "昨天部署 B", project="B", occurred_at="昨天")

    result = service.memory_recall(
        query="昨天 部署",
        scope="work",
        project="A",
    )
    assert result["time_keyword_detected"] is True
    assert result["time_expression"] == "昨天"
    assert result["mode"] == "keyword"
    assert [item["item_id"] for item in result["items"]] == [yesterday_a["item_id"]]


def test_time_keyword_without_remaining_keyword_uses_timeline(runtime):
    settings, store, service = runtime
    last_week = remember(service, "上周周报", project="A", occurred_at="上周")
    remember(service, "今天状态", project="A", occurred_at="今天")
    result = service.memory_recall(query="上周", scope="work", project="A")
    assert result["time_keyword_detected"] is True
    assert result["mode"] == "timeline"
    assert [item["item_id"] for item in result["items"]] == [last_week["item_id"]]


def test_remember_and_update_project_field(runtime):
    settings, store, service = runtime
    first = remember(service, "项目字段", project="A")
    assert store.get_item(first["item_id"])["project"] == "A"
    second = service.memory_update(
        item_id=first["item_id"],
        patch={"text": "项目字段新版本"},
        project="B",
    )
    assert store.get_item(second["item_id"])["project"] == "B"
    assert store.get_item(first["item_id"])["project"] == "A"
    result = service.memory_recall(query="新版本", scope="work", project="B")
    assert [item["item_id"] for item in result["items"]] == [second["item_id"]]


def test_mcp_tools_accept_project(runtime):
    settings, store, service = runtime
    server = build_server(service)
    created = asyncio.run(
        server.call_tool(
            "memory_remember",
            {
                "scope": "work",
                "category": "project",
                "kind": "state",
                "text": "MCP 项目过滤",
                "project": "A",
            },
        )
    )
    assert created.is_error is False
    item_id = json.loads(created.content[0].text)["item_id"]
    timeline = asyncio.run(
        server.call_tool(
            "memory_timeline",
            {"scope": "work", "project": "A", "limit": 10},
        )
    )
    assert timeline.is_error is False
    items = json.loads(timeline.content[0].text)["items"]
    assert [item["item_id"] for item in items] == [item_id]
