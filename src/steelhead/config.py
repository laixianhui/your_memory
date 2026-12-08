"""Configuration and filesystem layout."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass
from pathlib import Path

DEFAULT_CONFIG_TOML = """# Steelhead configuration (Milestone 0)
[server]
timezone = "Asia/Shanghai"

[storage]
busy_timeout_ms = 5000
path = "data/steelhead.sqlite"

[fts]
enabled = true

[session]
budget_tokens = 2500
personality_max_tokens = 600
core_review_delay_hours = 24
"""


@dataclass(frozen=True)
class Paths:
    home: Path
    config: Path
    data: Path
    database: Path
    snapshots: Path
    backups: Path
    exports: Path
    logs: Path


@dataclass(frozen=True)
class Settings:
    paths: Paths
    timezone: str = "Asia/Shanghai"
    busy_timeout_ms: int = 5000
    fts_enabled: bool = True
    core_review_delay_hours: int = 24


def resolve_home(home: str | Path | None = None) -> Path:
    if home is not None:
        return Path(home).expanduser().resolve()
    env = os.environ.get("STEELHEAD_HOME")
    if env:
        return Path(env).expanduser().resolve()
    return (Path.home() / "Steelhead").resolve()


def read_toml(path: Path) -> dict:
    if not path.exists():
        return {}
    with path.open("rb") as handle:
        return tomllib.load(handle)


def ensure_layout(home: str | Path | None = None, *, write_default_config: bool = True) -> Paths:
    root = resolve_home(home)
    data = root / "data"
    snapshots = root / "snapshots"
    backups = root / "backups"
    exports = root / "exports"
    logs = root / "logs"
    for directory in (root, data, snapshots, backups, exports, logs):
        directory.mkdir(parents=True, exist_ok=True)
    config_path = root / "config.toml"
    if write_default_config and not config_path.exists():
        config_path.write_text(DEFAULT_CONFIG_TOML, encoding="utf-8")
    return Paths(
        home=root,
        config=config_path,
        data=data,
        database=data / "steelhead.sqlite",
        snapshots=snapshots,
        backups=backups,
        exports=exports,
        logs=logs,
    )


def load_settings(home: str | Path | None = None, *, db_override: str | Path | None = None) -> Settings:
    paths = ensure_layout(home)
    config = read_toml(paths.config)
    server = config.get("server", {})
    storage = config.get("storage", {})
    fts = config.get("fts", {})
    session = config.get("session", {})

    if db_override is not None:
        database = Path(db_override).expanduser().resolve()
    else:
        configured_path = storage.get("path", "data/steelhead.sqlite")
        database = Path(configured_path)
        if not database.is_absolute():
            database = paths.home / database

    resolved_paths = Paths(
        home=paths.home,
        config=paths.config,
        data=database.parent,
        database=database,
        snapshots=paths.snapshots,
        backups=paths.backups,
        exports=paths.exports,
        logs=paths.logs,
    )
    return Settings(
        paths=resolved_paths,
        timezone=str(server.get("timezone", "Asia/Shanghai")),
        busy_timeout_ms=int(storage.get("busy_timeout_ms", 5000)),
        fts_enabled=bool(fts.get("enabled", True)),
        core_review_delay_hours=int(session.get("core_review_delay_hours", 24)),
    )
