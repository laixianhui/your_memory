"""Configuration and filesystem layout."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_CONFIG_TOML = """# Steelhead configuration
[server]
mode = "stdio"
bind = "127.0.0.1"
allowed_hosts = ["127.0.0.1", "localhost"]
port = 8787
timezone = "Asia/Shanghai"

[stdio]
profile = "chat"

[storage]
busy_timeout_ms = 5000
path = "data/steelhead.sqlite"
fts_enabled = true

[session]
idle_timeout_minutes = 120
budget_tokens = 2500
personality_max_tokens = 600
max_items = 15
recent_episodic_days = 7
core_review_delay_hours = 24

[session.chat]
budget_tokens = 2500
recent_episodic_days = 7

[session.work]
budget_tokens = 2700
recent_episodic_days = 14

[ranking]
fts = 0.55
recency = 0.20
importance = 0.15
retention = 0.10
recency_half_life_days = 30

[fts]
dict_path = "dict.txt"
max_query_terms = 16

[backup]
dir = "backups"
daily = true
encrypt = true
key_path = "backup.key"
retain = 14

[backup.remote]
enabled = false
endpoint = ""
region = "cn-hangzhou"
bucket = ""
prefix = "bk/"
retain_days = 30
access_key_id_env = "STEELHEAD_OSS_ACCESS_KEY_ID"
access_key_secret_env = "STEELHEAD_OSS_ACCESS_KEY_SECRET"

[embeddings]
enabled = false
provider = "fastembed"
model = "BAAI/bge-m3"
dim = 1024

[redaction]
custom_terms = []
value_patterns = ["sk-", "ghp_", "xox[bp]-", "AKIA", "JWT", "PEM"]

[consolidation]
schedule = "daily"

[admin]
enabled = false
base_path = "/admin"
token_env = "STEELHEAD_ADMIN_TOKEN"
session_ttl_minutes = 720
cookie_secure = false
page_size = 25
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
class RouteConfig:
    name: str
    path: str
    profile: str
    token_env: str
    maintenance: bool = False


@dataclass(frozen=True)
class SessionSettings:
    idle_timeout_minutes: int = 120
    budget_tokens: int = 2500
    personality_max_tokens: int = 600
    max_items: int = 15
    recent_episodic_days: int = 7
    core_review_delay_hours: int = 24
    chat_budget_tokens: int = 2500
    work_budget_tokens: int = 2700
    chat_recent_episodic_days: int = 7
    work_recent_episodic_days: int = 14


@dataclass(frozen=True)
class Settings:
    paths: Paths
    mode: str = "stdio"
    bind: str = "127.0.0.1"
    allowed_hosts: tuple[str, ...] = ("127.0.0.1", "localhost")
    port: int = 8787
    timezone: str = "Asia/Shanghai"
    busy_timeout_ms: int = 5000
    fts_enabled: bool = True
    stdio_profile: str = "chat"
    routes: tuple[RouteConfig, ...] = ()
    session: SessionSettings = field(default_factory=SessionSettings)
    ranking: dict[str, float] = field(default_factory=dict)
    fts_max_query_terms: int = 16
    fts_dict_path: Path | None = None
    backup_dir: Path | None = None
    backup_daily: bool = True
    backup_encrypt: bool = True
    backup_key_path: Path | None = None
    backup_retain: int = 14
    backup_remote_enabled: bool = False
    backup_remote_endpoint: str = ""
    backup_remote_region: str = "cn-hangzhou"
    backup_remote_bucket: str = ""
    backup_remote_prefix: str = "bk/"
    backup_remote_retain_days: int = 30
    backup_remote_access_key_id_env: str = "STEELHEAD_OSS_ACCESS_KEY_ID"
    backup_remote_access_key_secret_env: str = "STEELHEAD_OSS_ACCESS_KEY_SECRET"
    embeddings_enabled: bool = False
    embedding_provider: str = "fastembed"
    embedding_model: str = "BAAI/bge-m3"
    embedding_dim: int = 1024
    redaction_custom_terms: tuple[str, ...] = ()
    redaction_value_patterns: tuple[str, ...] = ()
    consolidation_schedule: str = "daily"
    admin_enabled: bool = False
    admin_base_path: str = "/admin"
    admin_token_env: str = "STEELHEAD_ADMIN_TOKEN"
    admin_session_ttl_minutes: int = 720
    admin_cookie_secure: bool = False
    admin_page_size: int = 25

    @property
    def core_review_delay_hours(self) -> int:
        return self.session.core_review_delay_hours

    @property
    def idle_timeout_minutes(self) -> int:
        return self.session.idle_timeout_minutes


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
    if os.name != "nt":
        try:
            os.chmod(root, 0o700)
        except OSError:
            pass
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


def _default_routes(config: dict) -> tuple[RouteConfig, ...]:
    routes_config = config.get("http", {}).get("routes", {})
    if routes_config:
        routes = []
        for name, value in routes_config.items():
            routes.append(
                RouteConfig(
                    name=str(name),
                    path=str(value.get("path", f"/mcp/{name}")),
                    profile=str(value.get("profile", "chat")),
                    token_env=str(value.get("token_env", "")),
                    maintenance=bool(value.get("maintenance", False)),
                )
            )
        return tuple(routes)
    return (
        RouteConfig("chat", "/mcp", "chat", "STEELHEAD_CHAT_TOKEN", False),
        RouteConfig("work", "/mcp/work", "work", "STEELHEAD_WORK_TOKEN", False),
        RouteConfig("maintenance_chat", "/mcp/maintenance/chat", "chat", "STEELHEAD_CHAT_MAINT_TOKEN", True),
    )


def load_settings(home: str | Path | None = None, *, db_override: str | Path | None = None) -> Settings:
    paths = ensure_layout(home)
    config = read_toml(paths.config)
    server = config.get("server", {})
    stdio = config.get("stdio", {})
    storage = config.get("storage", {})
    session_cfg = config.get("session", {})
    session_chat = session_cfg.get("chat", {})
    session_work = session_cfg.get("work", {})
    ranking = config.get("ranking", {})
    fts = config.get("fts", {})
    backup_cfg = config.get("backup", {})
    backup_remote_cfg = backup_cfg.get("remote", {})
    embeddings = config.get("embeddings", {})
    redaction = config.get("redaction", {})
    consolidation = config.get("consolidation", {})
    admin = config.get("admin", {})

    if db_override is not None:
        database = Path(db_override).expanduser().resolve()
    else:
        configured_path = storage.get("path", "data/steelhead.sqlite")
        database = Path(configured_path)
        if not database.is_absolute():
            database = paths.home / database

    backup_dir_value = backup_cfg.get("dir", "backups")
    backup_dir = Path(backup_dir_value)
    if not backup_dir.is_absolute():
        backup_dir = paths.home / backup_dir
    key_path_value = backup_cfg.get("key_path", "backup.key")
    backup_key_path = Path(key_path_value)
    if not backup_key_path.is_absolute():
        backup_key_path = paths.home / backup_key_path
    dict_path_value = fts.get("dict_path", "dict.txt")
    fts_dict_path = Path(dict_path_value)
    if not fts_dict_path.is_absolute():
        fts_dict_path = paths.home / fts_dict_path

    resolved_paths = Paths(
        home=paths.home,
        config=paths.config,
        data=database.parent,
        database=database,
        snapshots=paths.snapshots,
        backups=backup_dir,
        exports=paths.exports,
        logs=paths.logs,
    )
    session_budget = int(session_cfg.get("budget_tokens", 2500))
    session_recent = int(session_cfg.get("recent_episodic_days", 7))
    session = SessionSettings(
        idle_timeout_minutes=int(session_cfg.get("idle_timeout_minutes", 120)),
        budget_tokens=session_budget,
        personality_max_tokens=int(session_cfg.get("personality_max_tokens", 600)),
        max_items=int(session_cfg.get("max_items", 15)),
        recent_episodic_days=session_recent,
        core_review_delay_hours=int(session_cfg.get("core_review_delay_hours", 24)),
        chat_budget_tokens=int(session_chat.get("budget_tokens", session_budget)),
        work_budget_tokens=int(session_work.get("budget_tokens", session_budget)),
        chat_recent_episodic_days=int(session_chat.get("recent_episodic_days", session_recent)),
        work_recent_episodic_days=int(session_work.get("recent_episodic_days", session_recent)),
    )
    return Settings(
        paths=resolved_paths,
        mode=str(server.get("mode", "stdio")),
        bind=str(server.get("bind", "127.0.0.1")),
        allowed_hosts=tuple(server.get("allowed_hosts", ["127.0.0.1", "localhost"])),
        port=int(server.get("port", 8787)),
        timezone=str(server.get("timezone", "Asia/Shanghai")),
        busy_timeout_ms=int(storage.get("busy_timeout_ms", 5000)),
        fts_enabled=bool(storage.get("fts_enabled", True)),
        stdio_profile=str(stdio.get("profile", "chat")),
        routes=_default_routes(config),
        session=session,
        ranking={k: float(v) for k, v in ranking.items()},
        fts_max_query_terms=int(fts.get("max_query_terms", 16)),
        fts_dict_path=fts_dict_path,
        backup_dir=backup_dir,
        backup_daily=bool(backup_cfg.get("daily", True)),
        backup_encrypt=bool(backup_cfg.get("encrypt", True)),
        backup_key_path=backup_key_path,
        backup_retain=int(backup_cfg.get("retain", 14)),
        backup_remote_enabled=bool(backup_remote_cfg.get("enabled", False)),
        backup_remote_endpoint=str(backup_remote_cfg.get("endpoint", "")),
        backup_remote_region=str(backup_remote_cfg.get("region", "cn-hangzhou")),
        backup_remote_bucket=str(backup_remote_cfg.get("bucket", "")),
        backup_remote_prefix=str(backup_remote_cfg.get("prefix", "bk/")),
        backup_remote_retain_days=int(backup_remote_cfg.get("retain_days", 30)),
        backup_remote_access_key_id_env=str(
            backup_remote_cfg.get("access_key_id_env", "STEELHEAD_OSS_ACCESS_KEY_ID")
        ),
        backup_remote_access_key_secret_env=str(
            backup_remote_cfg.get("access_key_secret_env", "STEELHEAD_OSS_ACCESS_KEY_SECRET")
        ),
        embeddings_enabled=bool(embeddings.get("enabled", False)),
        embedding_provider=str(embeddings.get("provider", "fastembed")),
        embedding_model=str(embeddings.get("model", "BAAI/bge-m3")),
        embedding_dim=int(embeddings.get("dim", 1024)),
        redaction_custom_terms=tuple(redaction.get("custom_terms", [])),
        redaction_value_patterns=tuple(redaction.get("value_patterns", ["sk-", "ghp_", "xox[bp]-", "AKIA", "JWT", "PEM"])),
        consolidation_schedule=str(consolidation.get("schedule", "daily")),
        admin_enabled=bool(admin.get("enabled", False)),
        admin_base_path=str(admin.get("base_path", "/admin")),
        admin_token_env=str(admin.get("token_env", "STEELHEAD_ADMIN_TOKEN")),
        admin_session_ttl_minutes=int(admin.get("session_ttl_minutes", 720)),
        admin_cookie_secure=bool(admin.get("cookie_secure", False)),
        admin_page_size=int(admin.get("page_size", 25)),
    )
