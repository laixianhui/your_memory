from __future__ import annotations

import json
from pathlib import Path
from datetime import datetime, timezone

import pytest

from steelhead.backup import create_backup, generate_key, restore_backup
from steelhead.cli import build_parser, main
from steelhead.config import load_settings
from steelhead.diary import parse_diary_text
from steelhead.errors import ValidationFailure
from steelhead.fts import build_match_query, query_tokens, terms_for
from steelhead.store import Store

FIXED = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)


def test_index_terms_preserve_term_frequency():
    terms = terms_for("Rust Rust Rust 简洁")
    assert terms.split().count("Rust") == 3


def test_query_tokens_remove_stopwords_and_deduplicate():
    tokens = query_tokens("我以前是不是说过类似的话 Rust Rust")
    assert "我" not in tokens
    assert "以前" not in tokens
    assert tokens.count("Rust") == 1
    query = build_match_query("我以前是不是说过类似的话")
    assert query is not None
    assert '"我"' not in query
    assert '"以前"' not in query


def test_custom_dict_path_and_hash(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.toml").write_text(
        '[server]\ntimezone = "Asia/Shanghai"\n[fts]\ndict_path = "dict.txt"\n',
        encoding="utf-8",
    )
    (home / "dict.txt").write_text("超导记忆 100 n\n", encoding="utf-8")
    settings = load_settings(home)
    assert settings.fts_dict_path == home / "dict.txt"
    store = Store(settings.paths.database, clock=lambda: FIXED, fts_dict_path=settings.fts_dict_path)
    try:
        digest = store.conn.execute("SELECT value FROM meta WHERE key='fts_dict_hash'").fetchone()[0]
        assert len(digest) == 64
        assert "超导记忆" in terms_for("超导记忆")
    finally:
        store.close()


def test_session_and_backup_defaults_inherit(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.toml").write_text(
        """
[session]
budget_tokens = 3333
recent_episodic_days = 21
[session.chat]
budget_tokens = 1111
[backup]
daily = false
""",
        encoding="utf-8",
    )
    settings = load_settings(home)
    assert settings.session.chat_budget_tokens == 1111
    assert settings.session.work_budget_tokens == 3333
    assert settings.session.chat_recent_episodic_days == 21
    assert settings.session.work_recent_episodic_days == 21
    assert settings.backup_daily is False


def test_restore_removes_stale_wal_and_shm(tmp_path):
    home = tmp_path / "home"
    settings = load_settings(home)
    store = Store(settings.paths.database, clock=lambda: FIXED)
    try:
        store.create(scope="chat", category="episodic", kind="event", text="备份恢复测试", source={"client": "test"})
        key = generate_key(tmp_path / "backup.key")
        backup_file = create_backup(store, tmp_path / "snapshot.sqlite.enc", key_path=key)
        target = tmp_path / "restored.sqlite"
        target.write_bytes(b"old")
        Path(f"{target}-wal").write_bytes(b"stale wal")
        Path(f"{target}-shm").write_bytes(b"stale shm")
        restore_backup(backup_file, target, key_path=key, yes=True)
        assert not Path(f"{target}-wal").exists()
        assert not Path(f"{target}-shm").exists()
        restored = Store(target, clock=lambda: FIXED)
        try:
            assert restored.stats()["memory_items"] == 1
        finally:
            restored.close()
    finally:
        store.close()


def test_diary_bom_frontmatter_and_sections():
    text = "\ufeff---\ntitle: ---\nproject: steelhead\ndate: 2026-12-08\n---\n# 标题\n\n## 今天完成\n今天完成了迁移。\n\n## 关键决策\n1. 使用 WAL\n2. 保留事件链\n\n## 下一步\n继续补测试。\n"
    entry = parse_diary_text(text)
    assert entry.title == "---"
    assert entry.date == "2026-12-08"
    assert "迁移" in entry.summary
    assert entry.decisions == ["使用 WAL", "保留事件链"]
    assert entry.next_steps == ["继续补测试。"]


def test_diary_rejects_invalid_date():
    with pytest.raises(ValidationFailure):
        parse_diary_text("---\nproject: p\ndate: 2026-99-99\n---\n# t\n\n## 今天完成\n内容\n")


def test_cli_purge_includes_backup_warning(tmp_path, capsys):
    home = tmp_path / "home"
    assert main(["--home", str(home), "init", "--json"]) == 0
    capsys.readouterr()
    assert main([
        "--home", str(home), "remember",
        "--scope", "chat", "--category", "episodic", "--kind", "event",
        "--text", "purge warning", "--json",
    ]) == 0
    item = json.loads(capsys.readouterr().out)["item_id"]
    assert main(["--home", str(home), "forget", item, "--json"]) == 0
    capsys.readouterr()
    assert main(["--home", str(home), "purge", item, "--yes", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert "backup_warning" in payload
    assert "Git" in payload["backup_warning"]


def test_maintenance_profile_argument():
    parser = build_parser()
    assert parser.parse_args(["maintenance", "--profile", "work", "scan"]).profile == "work"
    assert parser.parse_args(["maintenance", "scan", "--profile", "work"]).profile == "work"
