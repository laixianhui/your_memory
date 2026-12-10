from __future__ import annotations

import re
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest
from starlette.applications import Starlette
from starlette.routing import Mount
from starlette.testclient import TestClient

from steelhead.admin import create_admin_app
from steelhead.admin.service import AdminService
from steelhead.backup import generate_key
from steelhead.config import load_settings
from steelhead.errors import InvalidState, PolicyProtected, ValidationFailure
from steelhead.mcp_server import create_http_app
from steelhead.store import Store

FIXED = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
TOKEN = "admin-token"
RAW = "canary-original-text"


@pytest.fixture()
def admin(tmp_path):
    settings = load_settings(tmp_path / "home")
    store = Store(settings.paths.database, clock=lambda: FIXED)
    service = AdminService(store, settings)
    app = Starlette(routes=[Mount("/admin", app=create_admin_app(settings, TOKEN))])
    with TestClient(app, base_url="http://127.0.0.1:8787") as client:
        client.post("/admin/login", data={"token": TOKEN}, follow_redirects=False)
        yield settings, store, service, client
    store.close()


def create(store: Store, text: str, **kwargs):
    return store.create(
        scope=kwargs.pop("scope", "chat"),
        category=kwargs.pop("category", "episodic"),
        kind=kwargs.pop("kind", "event"),
        text=text,
        source={"client": "test"},
        **kwargs,
    )


def personality_card(store: Store, text: str = "用户偏好简洁直接"):
    result = store.create(
        scope="core",
        category="personality",
        kind="reflection",
        text=text,
        canonical_key="personality.card",
        source={"client": "test"},
        user_confirmed=True,
        confirmation_message_id="msg-1",
    )
    store.review(result.item_id, approve=True)
    return result


def csrf(client: TestClient, path: str = "/admin/memories") -> str:
    match = re.search(r'name="csrf_token" value="([^"]+)"', client.get(path).text)
    assert match, "page does not expose a CSRF token"
    return match.group(1)


def post(client: TestClient, path: str, data: dict | None = None, *, token_path: str = "/admin/memories"):
    return client.post(path, data={"csrf_token": csrf(client, token_path), **(data or {})}, follow_redirects=False)


def test_unauthenticated_request_redirects_to_login(tmp_path):
    settings = load_settings(tmp_path / "home")
    app = Starlette(routes=[Mount("/admin", app=create_admin_app(settings, TOKEN))])
    with TestClient(app, base_url="http://127.0.0.1:8787") as client:
        response = client.get("/admin/", follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"] == "/admin/login"
        assert client.post("/admin/memories/x/forget", data={}).status_code == 403


def test_login_requires_the_exact_token(tmp_path):
    settings = load_settings(tmp_path / "home")
    app = Starlette(routes=[Mount("/admin", app=create_admin_app(settings, TOKEN))])
    with TestClient(app, base_url="http://127.0.0.1:8787") as client:
        assert client.post("/admin/login", data={"token": "nope"}).status_code == 401
        assert client.get("/admin/", follow_redirects=False).status_code == 303
        assert client.post("/admin/login", data={"token": TOKEN}, follow_redirects=False).status_code == 303
        assert client.get("/admin/").status_code == 200


def test_write_without_csrf_is_forbidden(admin):
    _, store, _, client = admin
    item = create(store, RAW)
    response = client.post(f"/admin/memories/{item.item_id}/archive", data={})
    assert response.status_code == 403
    assert store.get_item(item.item_id)["status"] == "active"


def test_forbidden_host_is_rejected(admin):
    _, _, _, client = admin
    response = client.get("/admin/", headers={"host": "evil.example.com"})
    assert response.status_code == 403


def test_read_pages_render(admin):
    _, store, _, client = admin
    item = create(store, RAW)
    card = personality_card(store)
    for path in (
        "/admin/",
        "/admin/memories",
        f"/admin/memories/{item.item_id}",
        "/admin/reviews",
        "/admin/diary",
        "/admin/maintenance",
        "/admin/backups",
        "/admin/doctor",
        "/admin/events",
        "/admin/static/admin.css",
    ):
        assert client.get(path).status_code == 200, path
    assert client.get(f"/admin/memories/{card.item_id}").status_code == 200


def test_memory_list_filters(admin):
    _, store, service, _ = admin
    keep = create(store, "保留的聊天记忆")
    create(store, "工作记忆", scope="work")
    archived = create(store, "归档记忆")
    store.archive(archived.item_id)

    assert service.list_memories(scope="work")["total"] == 1
    assert service.list_memories()["total"] == 2
    assert service.list_memories(include_archived=True)["total"] == 3
    assert service.list_memories(status="archived")["items"][0]["item_id"] == archived.item_id
    assert service.list_memories(query="聊天")["items"][0]["item_id"] == keep.item_id
    assert service.list_memories(fidelity="full")["total"] == 2
    paged = service.list_memories(page_size=1, page=2, include_archived=True)
    assert paged["page"] == 2 and paged["pages"] == 3 and len(paged["items"]) == 1


def test_detail_hides_raw_text_until_revealed(admin):
    _, store, _, client = admin
    item = create(store, RAW)
    store.gistify(item.item_id, "简短摘要", fidelity="summary")

    page = client.get(f"/admin/memories/{item.item_id}")
    assert page.status_code == 200
    assert RAW not in page.text
    assert "简短摘要" in page.text

    revealed = post(client, f"/admin/memories/{item.item_id}/reveal")
    assert revealed.status_code == 200
    assert revealed.json()["text"] == RAW


def test_events_page_masks_gistified_text(admin):
    _, store, _, client = admin
    item = create(store, RAW)
    store.gistify(item.item_id, "简短摘要", fidelity="summary")

    assert RAW not in client.get("/admin/events").text
    assert RAW not in client.get("/admin/").text


def test_review_approve_promotes_candidate(admin):
    _, store, service, client = admin
    card = personality_card(store)
    candidate = store.update(
        card.item_id,
        {"text": "用户偏好简洁直接，并且重视边界"},
        source={"client": "test"},
        user_confirmed=True,
        confirmation_message_id="msg-2",
    )
    assert store.get_item(candidate.item_id)["status"] == "pending"

    assert service.pending_reviews()[0]["candidate"]["item_id"] == candidate.item_id
    response = post(client, f"/admin/reviews/{candidate.item_id}/approve", token_path="/admin/reviews")
    assert response.status_code == 303
    assert store.get_item(candidate.item_id)["status"] == "active"
    assert store.get_item(card.item_id)["status"] == "superseded"


def test_review_reject_requires_reason(admin):
    _, store, service, client = admin
    card = personality_card(store)
    candidate = store.update(
        card.item_id,
        {"text": "候选版本"},
        source={"client": "test"},
        user_confirmed=True,
        confirmation_message_id="msg-2",
    )
    with pytest.raises(ValidationFailure):
        service.reject(candidate.item_id, reason="  ")
    response = post(client, f"/admin/reviews/{candidate.item_id}/reject", {"reason": "暂不需要"}, token_path="/admin/reviews")
    assert response.status_code == 303
    assert store.get_item(candidate.item_id)["status"] == "rejected"
    assert store.get_item(card.item_id)["status"] == "active"


def test_archive_protects_pinned_and_personality(admin):
    _, store, service, client = admin
    pinned = create(store, "重要记忆", pinned=True, importance=0.9)
    card = personality_card(store)
    plain = create(store, "普通记忆")

    with pytest.raises(PolicyProtected):
        service.archive(pinned.item_id)
    with pytest.raises(PolicyProtected):
        service.archive(card.item_id)
    assert service.archive(pinned.item_id, force=True)["ok"] is True

    assert post(client, f"/admin/memories/{plain.item_id}/archive").status_code == 303
    assert store.get_item(plain.item_id)["status"] == "archived"
    with pytest.raises(InvalidState):
        service.archive(plain.item_id)


def test_gistify_and_restore_are_chain_symmetric(admin):
    _, store, service, _ = admin
    first = create(store, RAW)
    second = store.update(first.item_id, {"text": RAW + "-v2"}, source={"client": "test"})
    derived = store.create(
        scope="chat",
        category="episodic",
        kind="reflection",
        text="派生反思",
        source={"client": "test"},
        derived_from=[second.item_id],
    )

    result = service.gistify(second.item_id, gist_text="整链摘要", fidelity="summary")
    assert set(result["affected_item_ids"]) == {first.item_id, second.item_id}
    assert store.get_item(first.item_id)["text"] is None
    assert store.get_item(second.item_id)["fidelity"] == "summary"
    assert store.get_item(derived.item_id)["status"] == "stale"
    assert all(RAW not in (row["content"] or "") for row in store.search("canary", scopes=["chat"]))

    service.restore(second.item_id)
    assert store.get_item(first.item_id)["fidelity"] == "full"
    assert store.get_item(second.item_id)["fidelity"] == "full"
    with pytest.raises(InvalidState):
        service.restore(second.item_id)


def test_gistify_rejects_personality_card_without_force(admin):
    _, store, service, _ = admin
    card = personality_card(store)
    with pytest.raises(PolicyProtected):
        service.gistify(card.item_id, gist_text="摘要")
    assert service.gistify(card.item_id, gist_text="摘要", force=True)["ok"] is True


def test_forget_cascades_and_purge_requires_confirmation(admin):
    _, store, service, client = admin
    first = create(store, RAW)
    second = store.update(first.item_id, {"text": RAW + "-v2"}, source={"client": "test"})
    derived = store.create(
        scope="chat",
        category="episodic",
        kind="reflection",
        text="派生反思",
        source={"client": "test"},
        derived_from=[second.item_id],
    )

    with pytest.raises(InvalidState):
        service.purge(second.item_id, confirm_text="PURGE")

    assert post(client, f"/admin/memories/{second.item_id}/forget", {"granularity": "chain"}).status_code == 303
    assert store.get_item(first.item_id)["status"] == "deleted"
    assert store.get_item(derived.item_id)["status"] in {"deleted", "stale"}

    with pytest.raises(ValidationFailure):
        service.purge(second.item_id, confirm_text="nope")
    assert service.purge(second.item_id, confirm_text="PURGE")["ok"] is True
    assert store.get_item(second.item_id)["text"] is None
    assert RAW not in client.get("/admin/events").text
    assert client.get("/admin/memories?status=purged").status_code == 200


def test_backup_create_and_list(admin):
    settings, store, service, client = admin
    generate_key(settings.backup_key_path)
    create(store, "需要备份的记忆")

    assert service.backups()["count"] == 0
    assert post(client, "/admin/backups/create", token_path="/admin/backups").status_code == 303
    listing = service.backups()
    assert listing["count"] == 1
    assert listing["files"][0]["encrypted"] is True
    assert client.get("/admin/backups").status_code == 200


def test_doctor_page_and_rerun(admin):
    _, _, service, client = admin
    assert service.doctor()["report"] is None
    assert post(client, "/admin/doctor/run", token_path="/admin/doctor").status_code == 303
    cached = service.doctor()
    assert cached["report"]["ok"] is True
    assert cached["ran_at"]
    assert client.get("/admin/doctor").status_code == 200


def test_failed_maintenance_task_can_be_requeued(admin):
    _, store, service, client = admin
    store.enqueue_task("gistify", {"item_id": "x"})
    task = store.claim_task()
    store.submit_task(task["task_id"], error="boom")
    assert service.maintenance_tasks()["counts"]["failed"] == 1

    response = post(client, f"/admin/maintenance/{task['task_id']}/requeue", token_path="/admin/maintenance")
    assert response.status_code == 303
    assert store.get_task(task["task_id"])["status"] == "pending"


def test_events_filter(admin):
    _, store, service, _ = admin
    item = create(store, RAW)
    events = service.events(target_id=item.item_id)
    assert events["total"] == 1
    assert events["items"][0]["event_type"] == "memory.create"
    assert service.events(event_type="memory.forget")["total"] == 0
    assert service.events(scope="work")["total"] == 0


def test_admin_mount_requires_its_own_token(tmp_path, monkeypatch):
    settings = load_settings(tmp_path / "home")
    monkeypatch.setenv("STEELHEAD_CHAT_TOKEN", "chat-token")
    monkeypatch.setenv("STEELHEAD_WORK_TOKEN", "work-token")
    monkeypatch.setenv("STEELHEAD_CHAT_MAINT_TOKEN", "maint-token")
    monkeypatch.delenv("STEELHEAD_ADMIN_TOKEN", raising=False)
    with pytest.raises(ValidationFailure):
        create_http_app(settings, admin=True)

    monkeypatch.setenv("STEELHEAD_ADMIN_TOKEN", "chat-token")
    with pytest.raises(ValidationFailure):
        create_http_app(settings, admin=True)


def test_admin_disabled_by_default(tmp_path, monkeypatch):
    settings = load_settings(tmp_path / "home")
    monkeypatch.setenv("STEELHEAD_CHAT_TOKEN", "chat-token")
    monkeypatch.setenv("STEELHEAD_WORK_TOKEN", "work-token")
    monkeypatch.setenv("STEELHEAD_CHAT_MAINT_TOKEN", "maint-token")
    app = create_http_app(settings)
    paths = [getattr(route, "path", "") for route in app.routes]
    assert not any(str(path).startswith("/admin") for path in paths)


def test_admin_backup_uploads_when_remote_enabled(admin, monkeypatch):
    settings, store, _, _ = admin
    generate_key(settings.backup_key_path)
    remote_settings = replace(settings, backup_remote_enabled=True)
    monkeypatch.setattr(
        "steelhead.admin.service.upload_backup",
        lambda settings, path: {
            "bucket": "your-memory",
            "key": f"bk/{Path(path).name}",
            "size": 10,
            "etag": "etag",
            "request_id": "req",
        },
    )
    monkeypatch.setattr(
        "steelhead.admin.service.prune_remote",
        lambda settings: {"deleted": [], "errors": []},
    )
    result = AdminService(store, remote_settings).create_backup()
    assert result["remote"]["bucket"] == "your-memory"
    assert result["remote"]["key"].startswith("bk/steelhead-")
