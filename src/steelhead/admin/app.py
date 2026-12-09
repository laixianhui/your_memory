"""Starlette application for the human-only admin console."""

from __future__ import annotations

import contextlib
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

from jinja2 import Environment, FileSystemLoader, select_autoescape
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.middleware.sessions import SessionMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from ..config import Settings
from ..errors import SteelheadError, ValidationFailure
from ..store import Store
from ..timeutil import UTC, resolve_time_expression, to_ms
from .labels import (
    category_label,
    event_type_label,
    fidelity_label,
    field_label,
    kind_label,
    scope_label,
    sensitivity_label,
    status_label,
    task_status_label,
    task_type_label,
    visibility_label,
)
from .security import (
    CSRF_KEY,
    SESSION_KEY,
    csrf_matches,
    host_allowed,
    new_csrf_token,
    pop_flashes,
    push_flash,
    session_secret,
    status_for,
    token_matches,
)
from .service import AdminService

TEMPLATES_DIR = Path(__file__).with_name("templates")
STATIC_DIR = Path(__file__).with_name("static")

NAV = (
    {"group": "概览", "links": ({"label": "仪表盘", "href": "/"},)},
    {
        "group": "记忆",
        "links": (
            {"label": "全部记忆", "href": "/memories"},
            {"label": "待审批", "href": "/reviews"},
            {"label": "日记投影", "href": "/diary"},
        ),
    },
    {
        "group": "系统",
        "links": (
            {"label": "维护任务", "href": "/maintenance"},
            {"label": "备份", "href": "/backups"},
            {"label": "体检", "href": "/doctor"},
            {"label": "事件审计", "href": "/events"},
        ),
    },
)

PUBLIC_PATHS = ("/login", "/static")


class CsrfFailure(Exception):
    """Raised when a POST form does not carry a valid CSRF token."""


def _environment() -> Environment:
    env = Environment(
        loader=FileSystemLoader(str(TEMPLATES_DIR)),
        autoescape=select_autoescape(["html"]),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    env.filters["short_id"] = lambda value: str(value)[:8] if value else ""
    env.filters["filesize"] = _format_size
    env.filters["localtime"] = lambda value: str(value).replace("T", " ").replace("Z", " UTC") if value else ""
    env.globals.update(
        scope_label=scope_label,
        category_label=category_label,
        kind_label=kind_label,
        status_label=status_label,
        fidelity_label=fidelity_label,
        event_type_label=event_type_label,
        task_status_label=task_status_label,
        task_type_label=task_type_label,
        field_label=field_label,
        sensitivity_label=sensitivity_label,
        visibility_label=visibility_label,
    )
    return env


def _format_size(value: int) -> str:
    size = float(value or 0)
    for unit in ("B", "KB", "MB"):
        if size < 1024:
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


@contextlib.contextmanager
def _service(settings: Settings):
    store = Store(
        settings.paths.database,
        busy_timeout_ms=settings.busy_timeout_ms,
        timezone=settings.timezone,
        fts_enabled=settings.fts_enabled,
        review_delay_hours=settings.session.core_review_delay_hours,
        fts_dict_path=settings.fts_dict_path,
    )
    try:
        yield AdminService(store, settings)
    finally:
        store.close()


class HostGuard:
    """Reject requests whose Host header is not explicitly allowed."""

    def __init__(self, app, allowed_hosts: tuple[str, ...]):
        self.app = app
        self.allowed_hosts = allowed_hosts

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        host = ""
        for key, value in scope.get("headers", []):
            if key.lower() == b"host":
                host = value.decode("latin-1")
                break
        if not host_allowed(host, self.allowed_hosts):
            response = PlainTextResponse("forbidden host", status_code=403)
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


def _sub_path(scope) -> str:
    """Path relative to the mount point, since Starlette keeps the full path in scope."""
    path = scope.get("path", "")
    root = scope.get("root_path", "")
    if root and path.startswith(root):
        path = path[len(root):]
    return path or "/"


class AuthGuard:
    """Require an admin session for everything except login and static files."""

    def __init__(self, app, base_path: str):
        self.app = app
        self.base_path = base_path

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path = _sub_path(scope)
        if any(path == public or path.startswith(public + "/") for public in PUBLIC_PATHS):
            await self.app(scope, receive, send)
            return
        if Request(scope).session.get(SESSION_KEY):
            await self.app(scope, receive, send)
            return
        if scope["method"] == "GET":
            response = RedirectResponse(f"{self.base_path}/login", status_code=303)
        else:
            response = JSONResponse(
                {"error": {"code": "FORBIDDEN", "message": "admin session required"}}, status_code=403
            )
        await response(scope, receive, send)


def create_admin_app(settings: Settings, token: str, *, base_path: str | None = None) -> Starlette:
    base = (base_path if base_path is not None else settings.admin_base_path).rstrip("/")
    env = _environment()

    def render(request: Request, template: str, context: dict[str, Any] | None = None, status_code: int = 200) -> HTMLResponse:
        data: dict[str, Any] = {
            "base": base,
            "nav": NAV,
            "flashes": pop_flashes(request.session),
            "csrf_token": request.session.get(CSRF_KEY, ""),
            "request_path": request.url.path,
            "page_title": "Steelhead 管理台",
        }
        data.update(context or {})
        return HTMLResponse(env.get_template(template).render(**data), status_code=status_code)

    def redirect(path: str) -> RedirectResponse:
        return RedirectResponse(f"{base}{path}", status_code=303)

    def fail(request: Request, error: SteelheadError, back: str | None = None) -> Response:
        if back is not None:
            push_flash(request.session, "error", f"[{error.code}] {error}")
            return redirect(back)
        return render(
            request,
            "error.html",
            {
                "page_title": "出错了",
                "code": error.code,
                "message": str(error),
                "status": status_for(error),
            },
            status_code=status_for(error),
        )

    def forbidden(request: Request, message: str) -> Response:
        return render(
            request,
            "error.html",
            {"page_title": "出错了", "code": "FORBIDDEN", "message": message, "status": 403},
            status_code=403,
        )

    async def work(fn: Callable[[AdminService], Any]) -> Any:
        def runner() -> Any:
            with _service(settings) as service:
                return fn(service)

        return await run_in_threadpool(runner)

    async def checked_form(request: Request) -> Any:
        form = await request.form()
        if not csrf_matches(request.session, str(form.get("csrf_token") or "")):
            raise CsrfFailure()
        return form

    # -- auth -------------------------------------------------------------------

    async def login_page(request: Request) -> Response:
        if request.session.get(SESSION_KEY):
            return redirect("/")
        return render(request, "login.html", {"page_title": "管理员登录"})

    async def login_submit(request: Request) -> Response:
        form = await request.form()
        if not token_matches(str(form.get("token") or ""), token):
            return render(
                request,
                "login.html",
                {"page_title": "管理员登录", "error": "Token 无效，请确认 STEELHEAD_ADMIN_TOKEN。"},
                status_code=401,
            )
        request.session.clear()
        request.session[SESSION_KEY] = True
        request.session[CSRF_KEY] = new_csrf_token()
        return redirect("/")

    async def logout(request: Request) -> Response:
        try:
            await checked_form(request)
        except CsrfFailure:
            return forbidden(request, "CSRF 校验失败，请刷新页面后重试。")
        request.session.clear()
        return redirect("/login")

    # -- read pages -------------------------------------------------------------

    async def dashboard(request: Request) -> Response:
        try:
            data = await work(lambda service: service.dashboard())
        except SteelheadError as exc:
            return fail(request, exc)
        return render(request, "dashboard.html", {"page_title": "概览", **data})

    async def memories(request: Request) -> Response:
        start_ms, end_ms = _range_ms(request, settings)
        params: dict[str, Any] = {
            "query": request.query_params.get("q", ""),
            "scope": _param(request, "scope"),
            "category": _param(request, "category"),
            "status": _param(request, "status"),
            "fidelity": _param(request, "fidelity"),
            "include_archived": request.query_params.get("include_archived") == "1",
            "start_ms": start_ms,
            "end_ms": end_ms,
            "sort": request.query_params.get("sort", "recent"),
            "page": _int_param(request, "page", 1),
            "page_size": _int_param(request, "page_size", settings.admin_page_size),
        }
        try:
            data = await work(lambda service: service.list_memories(**params))
        except SteelheadError as exc:
            return fail(request, exc)
        return render(
            request,
            "memories.html",
            {
                "page_title": "记忆",
                "filters": params,
                "days": request.query_params.get("days", ""),
                "date_from": request.query_params.get("from", ""),
                "date_to": request.query_params.get("to", ""),
                **data,
            },
        )

    async def memory_detail(request: Request) -> Response:
        item_id = request.path_params["item_id"]
        try:
            data = await work(lambda service: service.memory_detail(item_id))
        except SteelheadError as exc:
            return fail(request, exc)
        return render(request, "memory_detail.html", {"page_title": "记忆详情", **data})

    async def reviews(request: Request) -> Response:
        try:
            pending = await work(lambda service: service.pending_reviews())
        except SteelheadError as exc:
            return fail(request, exc)
        return render(request, "reviews.html", {"page_title": "待审批", "pending": pending})

    async def review_detail(request: Request) -> Response:
        item_id = request.path_params["item_id"]
        try:
            data = await work(lambda service: service.review_detail(item_id))
        except SteelheadError as exc:
            return fail(request, exc, back="/reviews")
        return render(request, "review_detail.html", {"page_title": "审批对比", **data})

    async def diary(request: Request) -> Response:
        start_ms, end_ms = _range_ms(request, settings)
        params: dict[str, Any] = {
            "query": request.query_params.get("q", ""),
            "project": _param(request, "project"),
            "start_ms": start_ms,
            "end_ms": end_ms,
            "page": _int_param(request, "page", 1),
            "page_size": _int_param(request, "page_size", settings.admin_page_size),
        }
        try:
            data = await work(lambda service: service.diary_entries(**params))
        except SteelheadError as exc:
            return fail(request, exc)
        return render(
            request,
            "diary.html",
            {
                "page_title": "日记投影",
                "filters": params,
                "days": request.query_params.get("days", ""),
                "date_from": request.query_params.get("from", ""),
                "date_to": request.query_params.get("to", ""),
                **data,
            },
        )

    async def maintenance(request: Request) -> Response:
        status = _param(request, "status")
        try:
            data = await work(lambda service: service.maintenance_tasks(status=status))
        except SteelheadError as exc:
            return fail(request, exc)
        return render(request, "maintenance.html", {"page_title": "维护任务", **data})

    async def backups(request: Request) -> Response:
        try:
            data = await work(lambda service: service.backups())
        except SteelheadError as exc:
            return fail(request, exc)
        return render(request, "backups.html", {"page_title": "备份", **data})

    async def doctor(request: Request) -> Response:
        try:
            data = await work(lambda service: service.doctor())
        except SteelheadError as exc:
            return fail(request, exc)
        return render(request, "doctor.html", {"page_title": "体检", **data})

    async def events(request: Request) -> Response:
        start_ms, end_ms = _range_ms(request, settings)
        params: dict[str, Any] = {
            "event_type": _param(request, "event_type"),
            "scope": _param(request, "scope"),
            "target_id": _param(request, "target_id"),
            "start_ms": start_ms,
            "end_ms": end_ms,
            "page": _int_param(request, "page", 1),
            "page_size": _int_param(request, "page_size", settings.admin_page_size),
        }
        try:
            data = await work(lambda service: service.events(**params))
        except SteelheadError as exc:
            return fail(request, exc)
        return render(
            request,
            "events.html",
            {
                "page_title": "事件审计",
                "filters": params,
                "days": request.query_params.get("days", ""),
                **data,
            },
        )

    # -- write actions ----------------------------------------------------------

    async def post_action(
        request: Request,
        fn: Callable[[AdminService, Any], Any],
        back: str,
        *,
        json_response: bool = False,
    ) -> Response:
        try:
            form = await checked_form(request)
            result = await work(lambda service: fn(service, form))
        except CsrfFailure:
            if json_response:
                return JSONResponse({"error": {"code": "FORBIDDEN", "message": "CSRF 校验失败"}}, status_code=403)
            return forbidden(request, "CSRF 校验失败，请刷新页面后重试。")
        except SteelheadError as exc:
            if json_response:
                return JSONResponse({"error": exc.as_dict()}, status_code=status_for(exc))
            return fail(request, exc, back=back)
        if json_response:
            return JSONResponse(result)
        push_flash(request.session, "success", result.get("message", "操作完成"))
        return redirect(back)

    def memory_back(request: Request) -> str:
        return f"/memories/{request.path_params['item_id']}"

    async def memory_archive(request: Request) -> Response:
        def run(service: AdminService, form: Any) -> dict[str, Any]:
            return service.archive(
                request.path_params["item_id"],
                as_of=str(form.get("as_of") or "").strip() or None,
                force=form.get("force") == "on",
            )

        return await post_action(request, run, memory_back(request))

    async def memory_gistify(request: Request) -> Response:
        def run(service: AdminService, form: Any) -> dict[str, Any]:
            raw = str(form.get("gist_by_item_id") or "").strip()
            mapping: dict[str, str] = {}
            if raw:
                try:
                    parsed = json.loads(raw)
                except json.JSONDecodeError as exc:
                    raise ValidationFailure("每版本摘要映射必须是合法 JSON 对象") from exc
                if not isinstance(parsed, dict):
                    raise ValidationFailure("每版本摘要映射必须是 JSON 对象")
                mapping = {str(key): str(value) for key, value in parsed.items()}
            return service.gistify(
                request.path_params["item_id"],
                gist_text=str(form.get("gist_text") or ""),
                fidelity=str(form.get("fidelity") or "summary"),
                gist_by_item_id=mapping,
                force=form.get("force") == "on",
            )

        return await post_action(request, run, memory_back(request))

    async def memory_restore(request: Request) -> Response:
        def run(service: AdminService, form: Any) -> dict[str, Any]:
            return service.restore(
                request.path_params["item_id"],
                reason=str(form.get("reason") or "").strip() or None,
            )

        return await post_action(request, run, memory_back(request))

    async def memory_forget(request: Request) -> Response:
        def run(service: AdminService, form: Any) -> dict[str, Any]:
            return service.forget(
                request.path_params["item_id"],
                granularity=str(form.get("granularity") or "chain"),
                reason=str(form.get("reason") or "").strip() or None,
            )

        return await post_action(request, run, memory_back(request))

    async def memory_purge(request: Request) -> Response:
        def run(service: AdminService, form: Any) -> dict[str, Any]:
            return service.purge(
                request.path_params["item_id"],
                confirm_text=str(form.get("confirm_text") or ""),
                reason=str(form.get("reason") or "").strip() or None,
            )

        return await post_action(request, run, memory_back(request))

    async def memory_reveal(request: Request) -> Response:
        item_id = request.path_params["item_id"]
        return await post_action(
            request,
            lambda service, form: service.reveal_raw(item_id),
            memory_back(request),
            json_response=True,
        )

    async def review_approve(request: Request) -> Response:
        item_id = request.path_params["item_id"]
        return await post_action(
            request,
            lambda service, form: service.approve(item_id, reason=str(form.get("reason") or "").strip() or None),
            "/reviews",
        )

    async def review_reject(request: Request) -> Response:
        item_id = request.path_params["item_id"]
        return await post_action(
            request,
            lambda service, form: service.reject(item_id, reason=str(form.get("reason") or "")),
            "/reviews",
        )

    async def task_requeue(request: Request) -> Response:
        task_id = request.path_params["task_id"]
        return await post_action(request, lambda service, form: service.requeue_task(task_id), "/maintenance")

    async def backup_create(request: Request) -> Response:
        return await post_action(request, lambda service, form: service.create_backup(), "/backups")

    async def doctor_run(request: Request) -> Response:
        return await post_action(request, lambda service, form: service.run_doctor(), "/doctor")

    routes = [
        Route("/", dashboard),
        Route("/login", login_page, methods=["GET"]),
        Route("/login", login_submit, methods=["POST"]),
        Route("/logout", logout, methods=["POST"]),
        Route("/memories", memories),
        Route("/memories/{item_id}", memory_detail),
        Route("/memories/{item_id}/archive", memory_archive, methods=["POST"]),
        Route("/memories/{item_id}/gistify", memory_gistify, methods=["POST"]),
        Route("/memories/{item_id}/restore", memory_restore, methods=["POST"]),
        Route("/memories/{item_id}/forget", memory_forget, methods=["POST"]),
        Route("/memories/{item_id}/purge", memory_purge, methods=["POST"]),
        Route("/memories/{item_id}/reveal", memory_reveal, methods=["POST"]),
        Route("/reviews", reviews),
        Route("/reviews/{item_id}", review_detail),
        Route("/reviews/{item_id}/approve", review_approve, methods=["POST"]),
        Route("/reviews/{item_id}/reject", review_reject, methods=["POST"]),
        Route("/diary", diary),
        Route("/maintenance", maintenance),
        Route("/maintenance/{task_id}/requeue", task_requeue, methods=["POST"]),
        Route("/backups", backups),
        Route("/backups/create", backup_create, methods=["POST"]),
        Route("/doctor", doctor),
        Route("/doctor/run", doctor_run, methods=["POST"]),
        Route("/events", events),
        Mount("/static", app=StaticFiles(directory=str(STATIC_DIR)), name="static"),
    ]

    middleware = [
        Middleware(HostGuard, allowed_hosts=settings.allowed_hosts),
        Middleware(
            SessionMiddleware,
            secret_key=session_secret(token),
            max_age=settings.admin_session_ttl_minutes * 60,
            same_site="strict",
            https_only=settings.admin_cookie_secure,
            path=base or "/",
        ),
        Middleware(AuthGuard, base_path=base),
    ]

    app = Starlette(routes=routes, middleware=middleware)
    app.state.settings = settings
    app.state.admin_token = token
    return app


def _param(request: Request, name: str) -> str | None:
    value = request.query_params.get(name, "").strip()
    return value or None


def _int_param(request: Request, name: str, default: int) -> int:
    value = request.query_params.get(name, "").strip()
    return int(value) if value.isdigit() else default


def _range_ms(request: Request, settings: Settings) -> tuple[int | None, int | None]:
    tz = ZoneInfo(settings.timezone)
    now = datetime.now(tz=UTC)
    start = _resolve_ms(request.query_params.get("from"), now, tz, end=False)
    end = _resolve_ms(request.query_params.get("to"), now, tz, end=True)
    days = request.query_params.get("days", "").strip()
    if days.isdigit():
        start = to_ms(now - timedelta(days=int(days)))
    return start, end


def _resolve_ms(value: str | None, now: datetime, tz: ZoneInfo, *, end: bool) -> int | None:
    if not value or not value.strip():
        return None
    resolved = resolve_time_expression(value, now=now, tz=tz)
    if resolved is None:
        return None
    if end:
        return resolved.occurred_end_ms or resolved.occurred_ms
    return resolved.occurred_ms
