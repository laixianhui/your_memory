from __future__ import annotations

import json
from pathlib import Path

from steelhead.cli import main


def test_init_creates_layout_and_database(tmp_path, capsys):
    home = tmp_path / "Steelhead"
    code = main(["--home", str(home), "init", "--json"])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["schema_version"] == 1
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
