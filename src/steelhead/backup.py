"""Encrypted SQLite backup helpers."""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken

from .errors import DatabaseIntegrity, ValidationFailure
from .store import Store


def generate_key(path: str | Path, *, force: bool = False) -> Path:
    key_path = Path(path)
    key_path.parent.mkdir(parents=True, exist_ok=True)
    if key_path.exists() and not force:
        raise ValidationFailure(f"backup key already exists: {key_path}; use --force to overwrite")
    key_path.write_bytes(Fernet.generate_key())
    try:
        os.chmod(key_path, 0o600)
    except OSError:
        pass
    return key_path


def load_key(path: str | Path) -> bytes:
    key_path = Path(path)
    if not key_path.exists():
        raise ValidationFailure(f"backup key not found: {key_path}; run steelhead backup-keygen")
    key = key_path.read_bytes().strip()
    try:
        Fernet(key)
    except Exception as exc:
        raise ValidationFailure(f"invalid Fernet backup key: {key_path}") from exc
    return key


def encrypt_file(source: str | Path, destination: str | Path, key_path: str | Path) -> Path:
    src = Path(source)
    dest = Path(destination)
    dest.parent.mkdir(parents=True, exist_ok=True)
    token = Fernet(load_key(key_path)).encrypt(src.read_bytes())
    dest.write_bytes(token)
    return dest


def decrypt_file(source: str | Path, destination: str | Path, key_path: str | Path) -> Path:
    src = Path(source)
    dest = Path(destination)
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        data = Fernet(load_key(key_path)).decrypt(src.read_bytes())
    except InvalidToken as exc:
        raise DatabaseIntegrity(f"cannot decrypt backup with the configured key: {src}") from exc
    dest.write_bytes(data)
    return dest


def create_backup(store: Store, destination: str | Path, *, key_path: str | Path | None = None) -> Path:
    """Create an online SQLite snapshot, optionally encrypting the result."""

    dest = Path(destination)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if key_path is None:
        return store.backup(dest)
    with tempfile.TemporaryDirectory(prefix="steelhead-backup-") as tmp:
        plain = Path(tmp) / "snapshot.sqlite"
        store.backup(plain)
        return encrypt_file(plain, dest, key_path)


def restore_backup(source: str | Path, destination: str | Path, *, key_path: str | Path | None = None, yes: bool = False) -> Path:
    """Restore a backup after validating it. The server must be stopped."""

    if not yes:
        raise ValidationFailure("backup restore is destructive; pass --yes after stopping the MCP server")
    src = Path(source)
    dest = Path(destination)
    if not src.exists():
        raise ValidationFailure(f"backup not found: {src}")
    with tempfile.TemporaryDirectory(prefix="steelhead-restore-") as tmp:
        plain = Path(tmp) / "restore.sqlite"
        if key_path is not None:
            decrypt_file(src, plain, key_path)
        else:
            shutil.copy2(src, plain)
        candidate = Store(plain, auto_migrate=True)
        try:
            report = candidate.doctor()
            if not report.get("ok"):
                raise DatabaseIntegrity(f"restored backup failed doctor: {report.get('issues')}")
        finally:
            candidate.close()
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(plain, dest)
    return dest


def prune_backups(directory: str | Path, keep: int) -> list[Path]:
    root = Path(directory)
    if keep <= 0 or not root.exists():
        return []
    files = sorted(root.glob("steelhead-*.sqlite*"), key=lambda p: p.stat().st_mtime, reverse=True)
    removed = files[keep:]
    for path in removed:
        path.unlink(missing_ok=True)
    return removed
