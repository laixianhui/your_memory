"""Aliyun OSS remote backup support.

The module keeps the backup file encrypted. OSS only receives the existing
Fernet-encrypted snapshot; the backup key never leaves the local Steelhead home.
"""

from __future__ import annotations

import hashlib
import os
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from .config import Settings
from .errors import RemoteBackupConfig, RemoteBackupFailed

_BACKUP_NAME_RE = re.compile(r"^steelhead-(\d{4}-\d{2}-\d{2}-\d{6})\.sqlite\.enc$")


def _load_oss2():
    try:
        import oss2
    except ImportError as exc:  # pragma: no cover - exercised in a minimal env
        raise RemoteBackupConfig(
            "oss2 is not installed; install the project with OSS support"
        ) from exc
    return oss2


def normalize_prefix(prefix: str | None) -> str:
    value = (prefix or "bk/").strip().lstrip("/")
    if not value:
        value = "bk/"
    if any(part == ".." for part in value.split("/")):
        raise RemoteBackupConfig("backup.remote.prefix must not contain '..'")
    if not value.endswith("/"):
        value += "/"
    return value


def _build_bucket(settings: Settings):
    endpoint = settings.backup_remote_endpoint.strip()
    bucket_name = settings.backup_remote_bucket.strip()
    if not endpoint:
        raise RemoteBackupConfig("backup.remote.endpoint is not configured")
    if not bucket_name:
        raise RemoteBackupConfig("backup.remote.bucket is not configured")
    access_key_id = os.environ.get(settings.backup_remote_access_key_id_env)
    access_key_secret = os.environ.get(settings.backup_remote_access_key_secret_env)
    if not access_key_id:
        raise RemoteBackupConfig(
            f"missing environment variable {settings.backup_remote_access_key_id_env}"
        )
    if not access_key_secret:
        raise RemoteBackupConfig(
            f"missing environment variable {settings.backup_remote_access_key_secret_env}"
        )
    oss2 = _load_oss2()
    auth = oss2.Auth(access_key_id, access_key_secret)
    return oss2.Bucket(auth, endpoint, bucket_name, connect_timeout=10)


def _wrap_oss_error(action: str, exc: Exception) -> RemoteBackupFailed:
    details: dict[str, Any] = {
        "action": action,
        "error_type": type(exc).__name__,
    }
    for key in ("status", "code", "request_id"):
        value = getattr(exc, key, None)
        if value is not None:
            details[key] = value
    code = details.get("code") or details["error_type"]
    return RemoteBackupFailed(f"OSS {action} failed: {code}", details=details)


def _resolve_bucket(settings: Settings, bucket):
    return bucket if bucket is not None else _build_bucket(settings)


def check_remote(settings: Settings, *, bucket=None) -> dict[str, Any]:
    """Read-only OSS connectivity check.

    Passing a bucket is intended for tests and for callers that already own a
    client. It skips environment-variable validation.
    """

    client = _resolve_bucket(settings, bucket)
    prefix = normalize_prefix(settings.backup_remote_prefix)
    region = settings.backup_remote_region
    storage_class = None
    try:
        info = client.get_bucket_info()
        location = str(getattr(info, "location", "") or "")
        if location:
            region = location.removeprefix("oss-")
        storage_class = getattr(info, "storage_class", None)
    except Exception as exc:
        code = getattr(exc, "code", "")
        if code not in {"AccessDenied", "Forbidden"}:
            raise _wrap_oss_error("get_bucket_info", exc) from exc
    try:
        listing = client.list_objects(prefix=prefix, max_keys=1)
    except Exception as exc:
        raise _wrap_oss_error("list_objects", exc) from exc
    return {
        "bucket": settings.backup_remote_bucket,
        "region": region,
        "prefix": prefix,
        "objects": len(getattr(listing, "object_list", [])),
        "storage_class": storage_class,
    }


def upload_backup(settings: Settings, backup_path: str | Path, *, bucket=None) -> dict[str, Any]:
    """Upload an encrypted backup and verify the uploaded object size."""

    path = Path(backup_path)
    if not path.is_file():
        raise RemoteBackupFailed(f"backup file not found: {path}", details={"path": str(path)})
    if not path.name.endswith(".sqlite.enc"):
        raise RemoteBackupFailed(
            "remote backup requires an encrypted .sqlite.enc file",
            details={"file": path.name},
        )

    client = _resolve_bucket(settings, bucket)
    prefix = normalize_prefix(settings.backup_remote_prefix)
    key = f"{prefix}{path.name}"
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    sha256 = digest.hexdigest()
    try:
        result = client.put_object_from_file(
            key,
            str(path),
            headers={"x-oss-meta-sha256": sha256},
        )
    except Exception as exc:
        raise _wrap_oss_error("put_object", exc) from exc
    try:
        head = client.head_object(key)
    except Exception as exc:
        raise _wrap_oss_error("head_object", exc) from exc

    size = path.stat().st_size
    uploaded_size = int(getattr(head, "content_length", -1))
    if uploaded_size != size:
        raise RemoteBackupFailed(
            "OSS object size does not match the local backup",
            details={"key": key, "expected_size": size, "uploaded_size": uploaded_size},
        )
    return {
        "bucket": settings.backup_remote_bucket,
        "key": key,
        "size": size,
        "sha256": sha256,
        "etag": getattr(head, "etag", None),
        "request_id": getattr(result, "request_id", None),
    }


def prune_remote(
    settings: Settings,
    *,
    bucket=None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Delete old, recognized backup objects under the configured prefix.

    Only files named steelhead-YYYY-MM-DD-HHMMSS.sqlite.enc are considered.
    The zero-byte `bk/` placeholder and unknown objects are always preserved.
    """

    retain_days = int(settings.backup_remote_retain_days)
    if retain_days <= 0:
        return {"deleted": [], "errors": []}

    client = _resolve_bucket(settings, bucket)
    prefix = normalize_prefix(settings.backup_remote_prefix)
    tz = ZoneInfo(settings.timezone)
    current = now or datetime.now(tz=tz)
    if current.tzinfo is None:
        current = current.replace(tzinfo=tz)
    cutoff = current.astimezone(tz) - timedelta(days=retain_days)
    deleted: list[str] = []
    errors: list[dict[str, str]] = []
    marker = ""

    while True:
        try:
            result = client.list_objects(prefix=prefix, marker=marker, max_keys=1000)
        except Exception as exc:
            raise _wrap_oss_error("list_objects", exc) from exc

        for obj in getattr(result, "object_list", []):
            key = str(getattr(obj, "key", ""))
            name = key[len(prefix):] if key.startswith(prefix) else ""
            match = _BACKUP_NAME_RE.match(name)
            if match is None:
                continue
            try:
                stamp = datetime.strptime(match.group(1), "%Y-%m-%d-%H%M%S").replace(tzinfo=tz)
            except ValueError:
                continue
            if stamp >= cutoff:
                continue
            try:
                client.delete_object(key)
                deleted.append(key)
            except Exception as exc:
                details = _wrap_oss_error("delete_object", exc)
                errors.append({"key": key, "error": str(details)})

        if not bool(getattr(result, "is_truncated", False)):
            break
        marker = str(getattr(result, "next_marker", "") or "")
        if not marker:
            break

    return {"deleted": deleted, "errors": errors}
