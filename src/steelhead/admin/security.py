"""Admin console authentication, session, CSRF and host checks."""

from __future__ import annotations

import hashlib
import hmac
import secrets
from typing import Any

from ..errors import SteelheadError

SESSION_KEY = "admin"
CSRF_KEY = "csrf"
FLASH_KEY = "flash"

ERROR_STATUS: dict[str, int] = {
    "VALIDATION_ERROR": 422,
    "INVALID_STATE": 409,
    "DUPLICATE_KEY": 409,
    "STALE_WRITE": 409,
    "POLICY_PROTECTED": 409,
    "NOT_FOUND": 404,
    "INVALID_TARGET": 404,
    "SCOPE_FORBIDDEN": 403,
    "PROFILE_MISMATCH": 403,
    "DATABASE_INTEGRITY": 500,
}


def session_secret(token: str) -> str:
    """Derive the cookie signing key from the admin token."""

    return hashlib.sha256(f"steelhead-admin:{token}".encode("utf-8")).hexdigest()


def token_matches(supplied: str | None, expected: str) -> bool:
    if not supplied:
        return False
    return hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8"))


def new_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def csrf_matches(session: dict[str, Any], supplied: str | None) -> bool:
    expected = session.get(CSRF_KEY)
    if not expected or not supplied:
        return False
    return hmac.compare_digest(str(supplied), str(expected))


def status_for(error: SteelheadError) -> int:
    return ERROR_STATUS.get(error.code, 500)


def _strip_port(host: str) -> str:
    if host.startswith("["):
        end = host.find("]")
        return host[: end + 1] if end != -1 else host
    if host.count(":") == 1:
        return host.split(":", 1)[0]
    return host


def _normalize(host: str) -> str:
    value = host.strip().lower()
    if value.startswith("[") and value.endswith("]"):
        return value[1:-1]
    return value


def host_allowed(host_header: str | None, allowed_hosts: tuple[str, ...]) -> bool:
    """Reject requests whose Host header is not explicitly configured."""

    if not host_header:
        return False
    allowed = {_normalize(host) for host in allowed_hosts if host.strip()}
    if not allowed:
        return False
    return _normalize(_strip_port(host_header.strip().lower())) in allowed


def push_flash(session: dict[str, Any], level: str, message: str) -> None:
    flashes = list(session.get(FLASH_KEY) or [])
    flashes.append({"level": level, "message": message})
    session[FLASH_KEY] = flashes


def pop_flashes(session: dict[str, Any]) -> list[dict[str, str]]:
    flashes = list(session.get(FLASH_KEY) or [])
    session.pop(FLASH_KEY, None)
    return flashes
