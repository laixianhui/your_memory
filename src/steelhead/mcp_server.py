"""MCP stdio and HTTP entry point.

MCP 2.x renamed FastMCP to MCPServer; this module uses the official
mcp.server.mcpserver API.
"""

from __future__ import annotations

import argparse
import contextlib
import hmac
import json
import os
import sys
from pathlib import Path
from typing import Any

import uvicorn
from mcp.server.mcpserver import MCPServer
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route

from . import __version__
from .admin import create_admin_app
from .config import RouteConfig, Settings, load_settings
from .errors import (
    ProfileMismatch,
    SteelheadError,
    ValidationFailure,
)
from .service import MemoryService
from .store import Store
from mcp.server.transport_security import TransportSecuritySettings


def _service(settings: Settings, profile: str, maintenance: bool = False) -> MemoryService:
    store = Store(
        settings.paths.database,
        busy_timeout_ms=settings.busy_timeout_ms,
        timezone=settings.timezone,
        fts_enabled=settings.fts_enabled,
        review_delay_hours=settings.session.core_review_delay_hours,
        fts_dict_path=settings.fts_dict_path,
    )
    return MemoryService(store, settings, profile, maintenance=maintenance)


def _guard(fn):
    try:
        return fn()
    except SteelheadError as exc:
        return {"error": exc.as_dict()}
    except Exception as exc:
        return {"error": {"code": "INTERNAL_ERROR", "message": str(exc)}}


def build_server(service: MemoryService, *, maintenance: bool = False) -> MCPServer:
    server = MCPServer(
        "steelhead",
        version=__version__,
        instructions=(
            "Steelhead is a private single-user memory service. "
            "Chat and work scopes are isolated; profile is fixed by the transport."
        ),
    )

    @server.tool(name="memory_session_start", description="Start a memory session and load the bootstrap package.")
    def memory_session_start(first_message: str | None = None, budget_tokens: int | None = None) -> dict:
        return _guard(lambda: service.memory_session_start(first_message, budget_tokens))

    @server.tool(name="memory_remember", description="Write a memory; project is an optional exact project filter.")
    def memory_remember(
        session_id: str | None = None,
        scope: str = "chat",
        category: str = "episodic",
        kind: str = "event",
        text: str = "",
        occurred_at: str | None = None,
        valid_from: str | None = None,
        time_precision: str = "unknown",
        tags: list[str] | None = None,
        project: str | None = None,
        importance: float = 0.5,
        emotional_salience: float = 0.0,
        pinned: bool = False,
        source: dict[str, Any] | None = None,
        canonical_key: str | None = None,
        user_confirmed: bool = False,
        confirmation_message_id: str | None = None,
    ) -> dict:
        return _guard(
            lambda: service.memory_remember(
                session_id=session_id,
                scope=scope,
                category=category,
                kind=kind,
                text=text,
                occurred_at=occurred_at,
                valid_from=valid_from,
                time_precision=time_precision,
                tags=tags,
                project=project,
                importance=importance,
                emotional_salience=emotional_salience,
                pinned=pinned,
                source=source,
                canonical_key=canonical_key,
                user_confirmed=user_confirmed,
                confirmation_message_id=confirmation_message_id,
            )
        )

    @server.tool(name="memory_recall", description="Recall memories; time keywords auto-activate a time-range filter and project is an exact optional filter.")
    def memory_recall(
        session_id: str | None = None,
        query: str = "",
        scope: str | None = None,
        category: str | None = None,
        project: str | None = None,
        time_range: dict | None = None,
        mode: str = "auto",
        include_archived: bool = False,
        limit: int = 20,
    ) -> dict:
        return _guard(
            lambda: service.memory_recall(
                session_id=session_id,
                query=query,
                scope=scope,
                category=category,
                project=project,
                time_range=time_range,
                mode=mode,
                include_archived=include_archived,
                limit=limit,
            )
        )

    @server.tool(name="memory_timeline", description="Return a chronological timeline, optionally filtered by project.")
    def memory_timeline(
        session_id: str | None = None,
        from_time: str | None = None,
        to_time: str | None = None,
        scope: str | None = None,
        category: str | None = None,
        project: str | None = None,
        include_archived: bool = False,
        limit: int = 50,
    ) -> dict:
        return _guard(
            lambda: service.memory_timeline(
                session_id=session_id,
                from_time=from_time,
                to_time=to_time,
                scope=scope,
                category=category,
                project=project,
                include_archived=include_archived,
                limit=limit,
            )
        )

    @server.tool(name="memory_history", description="Return every version in a memory chain.")
    def memory_history(session_id: str | None = None, item_id: str = "") -> dict:
        return _guard(lambda: service.memory_history(session_id=session_id, item_id=item_id))

    @server.tool(name="memory_update", description="Create a new memory version; project can be changed.")
    def memory_update(
        session_id: str | None = None,
        item_id: str = "",
        expected_version: int | None = None,
        patch: dict | None = None,
        project: str | None = None,
        user_confirmed: bool = False,
        confirmation_message_id: str | None = None,
    ) -> dict:
        return _guard(
            lambda: service.memory_update(
                session_id=session_id,
                item_id=item_id,
                expected_version=expected_version,
                patch=patch or {},
                project=project,
                user_confirmed=user_confirmed,
                confirmation_message_id=confirmation_message_id,
            )
        )

    @server.tool(name="memory_forget", description="Forget a version chain or one version.")
    def memory_forget(
        session_id: str | None = None,
        item_id: str = "",
        granularity: str = "chain",
        reason: str | None = None,
    ) -> dict:
        return _guard(
            lambda: service.memory_forget(
                session_id=session_id,
                item_id=item_id,
                granularity=granularity,
                reason=reason,
            )
        )

    @server.tool(name="memory_profile", description="Return the personality card and profile context.")
    def memory_profile(session_id: str | None = None) -> dict:
        return _guard(lambda: service.memory_profile(session_id=session_id))

    @server.tool(name="memory_session_end", description="Close a session, write summary/open loops and reinforce used memories.")
    def memory_session_end(
        session_id: str | None = None,
        summary: str | None = None,
        open_loops: list[str] | None = None,
        used_ids: list[str] | None = None,
    ) -> dict:
        return _guard(
            lambda: service.memory_session_end(
                session_id=session_id,
                summary=summary,
                open_loops=open_loops,
                used_ids=used_ids,
            )
        )

    @server.tool(name="diary_read", description="Read published work diary entries as external reference data.")
    def diary_read(
        session_id: str | None = None,
        query: str = "",
        project: str | None = None,
        from_time: str | None = None,
        to_time: str | None = None,
        limit: int = 20,
    ) -> dict:
        return _guard(
            lambda: service.diary_read(
                session_id=session_id,
                query=query,
                project=project,
                from_time=from_time,
                to_time=to_time,
                limit=limit,
            )
        )

    @server.tool(name="diary_publish", description="Publish a structured work diary entry into diary scope.")
    def diary_publish(
        session_id: str | None = None,
        project: str = "",
        date: str = "",
        title: str = "",
        summary: str = "",
        decisions: list[str] | None = None,
        blockers: list[str] | None = None,
        next_steps: list[str] | None = None,
        visibility: str = "chat",
    ) -> dict:
        return _guard(
            lambda: service.diary_publish(
                session_id=session_id,
                project=project,
                date=date,
                title=title,
                summary=summary,
                decisions=decisions,
                blockers=blockers,
                next_steps=next_steps,
                visibility=visibility,
            )
        )

    if maintenance:
        @server.tool(name="maintenance_next_task", description="Claim the next maintenance task.")
        def maintenance_next_task(session_id: str | None = None) -> dict:
            return _guard(lambda: service.maintenance_next_task(session_id=session_id))

        @server.tool(name="maintenance_submit", description="Submit a generated maintenance result.")
        def maintenance_submit(session_id: str | None = None, task_id: str = "", result: dict | None = None) -> dict:
            return _guard(
                lambda: service.maintenance_submit(
                    session_id=session_id,
                    task_id=task_id,
                    result=result or {},
                )
            )

    return server


class BearerAuth:
    """ASGI middleware that binds a route to exactly one bearer token."""

    def __init__(self, app, *, token: str, route: RouteConfig, all_tokens: dict[str, RouteConfig]):
        self.app = app
        self.token = token
        self.route = route
        self.all_tokens = all_tokens

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        header = ""
        for key, value in scope.get("headers", []):
            if key.lower() == b"authorization":
                header = value.decode("latin-1")
                break
        if not header.startswith("Bearer ") or not hmac.compare_digest(header[7:], self.token):
            supplied = header[7:] if header.startswith("Bearer ") else ""
            other = self.all_tokens.get(supplied)
            if other is not None and other.name != self.route.name:
                response = JSONResponse(
                    {"error": {"code": "PROFILE_MISMATCH", "message": "token is bound to another route/profile"}},
                    status_code=403,
                    headers={"WWW-Authenticate": "Bearer"},
                )
            else:
                response = JSONResponse(
                    {"error": {"code": "INVALID_TOKEN", "message": "missing or invalid bearer token"}},
                    status_code=401,
                    headers={"WWW-Authenticate": "Bearer"},
                )
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


def _allowed_host_patterns(hosts: tuple[str, ...]) -> list[str]:
    """Return exact Host values plus wildcard-port variants for each hostname."""

    patterns: list[str] = []
    for host in hosts:
        host = host.strip()
        if not host:
            continue
        patterns.append(host)
        if host.startswith("[") and host.endswith("]"):
            patterns.append(f"{host}:*")
        elif ":" not in host:
            patterns.append(f"{host}:*")
        elif host == "::1":
            patterns.extend(("[::1]", "[::1]:*"))
    return list(dict.fromkeys(patterns))


def create_http_app(settings: Settings, *, admin: bool | None = None) -> Starlette:
    route_tokens: dict[str, RouteConfig] = {}
    route_entries: list[tuple[RouteConfig, str]] = []
    for route in settings.routes:
        token = os.environ.get(route.token_env)
        if not token:
            raise ValidationFailure(f"missing environment variable {route.token_env} for route {route.path}")
        previous = route_tokens.get(token)
        if previous is not None and previous.name != route.name:
            raise ValidationFailure("HTTP routes must use distinct bearer tokens")
        route_tokens[token] = route
        route_entries.append((route, token))

    routes: list[Route | Mount] = []
    subapps = []
    for route, token in route_entries:
        service = _service(settings, route.profile, route.maintenance)
        server = build_server(service, maintenance=route.maintenance)
        subapp = server.streamable_http_app(
            streamable_http_path=route.path,
            host=settings.bind,
            transport_security=TransportSecuritySettings(
                enable_dns_rebinding_protection=True,
                allowed_hosts=_allowed_host_patterns(settings.allowed_hosts),
            ),
        )
        subapps.append(subapp)
        endpoint = next(
            candidate.endpoint
            for candidate in subapp.routes
            if isinstance(candidate, Route) and candidate.path == route.path
        )
        routes.append(
            Route(
                route.path,
                endpoint=BearerAuth(endpoint, token=token, route=route, all_tokens=route_tokens),
            )
        )

    enable_admin = settings.admin_enabled if admin is None else admin
    if enable_admin:
        admin_token = os.environ.get(settings.admin_token_env)
        if not admin_token:
            raise ValidationFailure(
                f"missing environment variable {settings.admin_token_env} for the admin console"
            )
        if admin_token in route_tokens:
            raise ValidationFailure("the admin token must differ from every MCP route token")
        routes.append(Mount(settings.admin_base_path, app=create_admin_app(settings, admin_token)))

    @contextlib.asynccontextmanager
    async def lifespan(app):
        async with contextlib.AsyncExitStack() as stack:
            for subapp in subapps:
                await stack.enter_async_context(subapp.router.lifespan_context(subapp))
            yield

    return Starlette(routes=routes, lifespan=lifespan)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="steelhead-mcp", description="Steelhead MCP server")
    parser.add_argument("--profile", choices=["chat", "work"], help="stdio profile")
    parser.add_argument("--maintenance", action="store_true", help="expose maintenance tools")
    parser.add_argument("--home", help="Steelhead home")
    parser.add_argument("--config", help="config.toml path")
    parser.add_argument("--transport", choices=["stdio", "http"], help="override server.mode")
    parser.add_argument("--admin", action="store_true", help="force the admin console on the HTTP transport")
    parser.add_argument("--no-admin", action="store_true", help="force the admin console off")
    parser.add_argument("--host")
    parser.add_argument("--port", type=int)
    args = parser.parse_args(argv)

    home = Path(args.config).parent if args.config else args.home
    settings = load_settings(home)
    transport = args.transport or settings.mode
    if transport == "http":
        admin = None
        if args.admin:
            admin = True
        elif args.no_admin:
            admin = False
        app = create_http_app(settings, admin=admin)
        uvicorn.run(
            app,
            host=args.host or settings.bind,
            port=args.port or settings.port,
            log_level="info",
        )
        return 0

    profile = args.profile or settings.stdio_profile
    service = _service(settings, profile, args.maintenance)
    server = build_server(service, maintenance=args.maintenance or False)
    server.run("stdio")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
