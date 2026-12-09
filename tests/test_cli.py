from __future__ import annotations

import json
from pathlib import Path

from steelhead.cli import main
from steelhead.db import SCHEMA_VERSION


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
