from __future__ import annotations

import json
from pathlib import Path

from steelhead.backup import generate_key
from steelhead.cli import main
from steelhead.db import SCHEMA_VERSION
from steelhead.errors import RemoteBackupFailed


def test_init_creates_layout_and_database(tmp_path, capsys):
    home = tmp_path / "Steelhead"
    code = main(["--home", str(home), "init", "--json"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["schema_version"] == SCHEMA_VERSION
    assert (home / "config.toml").exists()
    assert (home / "data" / "steelhead.sqlite").exists()


def test_doctor_json(tmp_path, capsys):
    home = tmp_path / "Steelhead"
    assert main(["--home", str(home), "init"]) == 0
    capsys.readouterr()
    code = main(["--home", str(home), "doctor", "--json"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["counts"]["memory_events"] == 0


def test_config_is_not_overwritten(tmp_path):
    home = tmp_path / "Steelhead"
    assert main(["--home", str(home), "init"]) == 0
    config = home / "config.toml"
    config.write_text("[server]\ntimezone = \"UTC\"\n", encoding="utf-8")
    assert main(["--home", str(home), "init"]) == 0
    assert "UTC" in config.read_text(encoding="utf-8")


def test_memory_cli_flow(tmp_path, capsys):
    home = tmp_path / "Steelhead"
    assert main(["--home", str(home), "init"]) == 0
    capsys.readouterr()

    assert main([
        "--home", str(home), "remember",
        "--scope", "chat", "--category", "episodic", "--kind", "event",
        "--text", "用户喜欢简洁回答", "--tags", "沟通,偏好", "--json",
    ]) == 0
    created = json.loads(capsys.readouterr().out)
    item_id = created["item_id"]

    assert main(["--home", str(home), "search", "简洁", "--json"]) == 0
    found = json.loads(capsys.readouterr().out)
    assert found["items"][0]["item_id"] == item_id

    assert main([
        "--home", str(home), "update", item_id, "--text", "用户喜欢直接回答", "--json",
    ]) == 0
    updated = json.loads(capsys.readouterr().out)
    assert updated["item_id"] != item_id

    assert main(["--home", str(home), "show", updated["item_id"], "--history", "--json"]) == 0
    history = json.loads(capsys.readouterr().out)
    assert [row["status"] for row in history["items"]] == ["superseded", "active"]

    assert main(["--home", str(home), "rebuild", "--json"]) == 0
    capsys.readouterr()
    assert main(["--home", str(home), "doctor", "--json"]) == 0
    doctor = json.loads(capsys.readouterr().out)
    assert doctor["ok"] is True


def _enable_remote_backup(home: Path) -> None:
    (home / "config.toml").write_text(
        """
[backup]
encrypt = true
key_path = "backup.key"

[backup.remote]
enabled = true
endpoint = "https://oss-cn-hangzhou.aliyuncs.com"
region = "cn-hangzhou"
bucket = "your-memory"
prefix = "bk/"
retain_days = 30
access_key_id_env = "STEELHEAD_TEST_OSS_ACCESS_KEY_ID"
access_key_secret_env = "STEELHEAD_TEST_OSS_ACCESS_KEY_SECRET"
""",
        encoding="utf-8",
    )


def test_backup_check_remote_cli(tmp_path, capsys, monkeypatch):
    home = tmp_path / "Steelhead"
    assert main(["--home", str(home), "init"]) == 0
    capsys.readouterr()
    monkeypatch.setattr(
        "steelhead.cli.check_remote",
        lambda settings: {
            "bucket": "your-memory",
            "region": "cn-hangzhou",
            "prefix": "bk/",
            "objects": 1,
            "storage_class": "IA",
        },
    )
    assert main(["--home", str(home), "backup", "--check-remote", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["remote"]["objects"] == 1


def test_backup_no_upload_skips_remote(tmp_path, capsys, monkeypatch):
    home = tmp_path / "Steelhead"
    assert main(["--home", str(home), "init"]) == 0
    generate_key(home / "backup.key")
    _enable_remote_backup(home)
    capsys.readouterr()
    monkeypatch.setattr(
        "steelhead.cli.upload_backup",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("upload must be skipped")),
    )
    assert main(["--home", str(home), "backup", "--no-upload", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["remote"] is None


def test_backup_auto_upload_returns_remote_metadata(tmp_path, capsys, monkeypatch):
    home = tmp_path / "Steelhead"
    assert main(["--home", str(home), "init"]) == 0
    generate_key(home / "backup.key")
    _enable_remote_backup(home)
    capsys.readouterr()
    monkeypatch.setattr(
        "steelhead.cli.upload_backup",
        lambda settings, path: {
            "bucket": "your-memory",
            "key": f"bk/{Path(path).name}",
            "size": 10,
            "etag": "etag",
            "request_id": "req",
        },
    )
    monkeypatch.setattr("steelhead.cli.prune_remote", lambda settings: {"deleted": [], "errors": []})
    assert main(["--home", str(home), "backup", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["remote"]["bucket"] == "your-memory"
    assert payload["remote"]["key"].startswith("bk/steelhead-")
    assert payload["remote"]["pruned"] == []


def test_backup_upload_failure_keeps_local_path(tmp_path, capsys, monkeypatch):
    home = tmp_path / "Steelhead"
    assert main(["--home", str(home), "init"]) == 0
    generate_key(home / "backup.key")
    _enable_remote_backup(home)
    capsys.readouterr()
    monkeypatch.setattr(
        "steelhead.cli.upload_backup",
        lambda settings, path: (_ for _ in ()).throw(RemoteBackupFailed("simulated OSS failure")),
    )
    assert main(["--home", str(home), "backup", "--json"]) == 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["error"]["code"] == "REMOTE_BACKUP_FAILED"
    assert "local_backup" in payload["error"]["details"]
