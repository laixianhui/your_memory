from __future__ import annotations

import hashlib
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from steelhead.config import load_settings
from steelhead.errors import RemoteBackupConfig, RemoteBackupFailed
from steelhead.oss_backup import check_remote, normalize_prefix, prune_remote, upload_backup


class FakeInfo:
    location = "oss-cn-hangzhou"
    storage_class = "IA"


class FakePutResult:
    status = 200
    request_id = "request-put"


class FakeHead:
    def __init__(self, size: int):
        self.content_length = size
        self.etag = "etag-head"


class FakeList:
    def __init__(self, objects):
        self.object_list = objects
        self.is_truncated = False
        self.next_marker = ""


class FakeObject:
    def __init__(self, key: str, size: int = 1):
        self.key = key
        self.size = size
        self.last_modified = 0


class FakeBucket:
    def __init__(self):
        self.objects: dict[str, int] = {}
        self.headers: dict | None = None

    def get_bucket_info(self):
        return FakeInfo()

    def list_objects(self, prefix: str = "", marker: str = "", max_keys: int = 1000):
        objects = [FakeObject(key, size) for key, size in self.objects.items() if key.startswith(prefix)]
        return FakeList(objects)

    def put_object_from_file(self, key, filename, headers=None):
        if getattr(self, "fail_put", False):
            raise RuntimeError("simulated upload failure")
        self.objects[key] = Path(filename).stat().st_size
        self.headers = headers
        return FakePutResult()

    def head_object(self, key):
        if key not in self.objects:
            raise RuntimeError("missing object")
        return FakeHead(self.objects[key])

    def delete_object(self, key):
        self.objects.pop(key, None)


def make_settings(tmp_path: Path, *, enabled: bool = True, retain_days: int = 30):
    home = tmp_path / "home"
    home.mkdir()
    (home / "config.toml").write_text(
        f"""
[backup]
encrypt = true
retain = 14

[backup.remote]
enabled = {"true" if enabled else "false"}
endpoint = "https://oss-cn-hangzhou.aliyuncs.com"
region = "cn-hangzhou"
bucket = "your-memory"
prefix = "bk/"
retain_days = {retain_days}
access_key_id_env = "STEELHEAD_TEST_OSS_ACCESS_KEY_ID"
access_key_secret_env = "STEELHEAD_TEST_OSS_ACCESS_KEY_SECRET"
""",
        encoding="utf-8",
    )
    return load_settings(home)


def test_normalize_prefix():
    assert normalize_prefix("bk") == "bk/"
    assert normalize_prefix("/bk/") == "bk/"
    assert normalize_prefix("") == "bk/"
    with pytest.raises(RemoteBackupConfig):
        normalize_prefix("bk/../other")


def test_check_remote_uses_read_only_bucket_info_and_listing(tmp_path):
    settings = make_settings(tmp_path)
    bucket = FakeBucket()
    bucket.objects["bk/"] = 0
    result = check_remote(settings, bucket=bucket)
    assert result["bucket"] == "your-memory"
    assert result["region"] == "cn-hangzhou"
    assert result["prefix"] == "bk/"
    assert result["objects"] == 1
    assert result["storage_class"] == "IA"


def test_check_remote_requires_credentials(tmp_path, monkeypatch):
    settings = make_settings(tmp_path)
    monkeypatch.delenv("STEELHEAD_TEST_OSS_ACCESS_KEY_ID", raising=False)
    monkeypatch.delenv("STEELHEAD_TEST_OSS_ACCESS_KEY_SECRET", raising=False)
    with pytest.raises(RemoteBackupConfig):
        check_remote(settings)


def test_upload_backup_uses_bk_prefix_and_verifies_size(tmp_path):
    settings = make_settings(tmp_path)
    backup = tmp_path / "steelhead-2026-12-10-030000.sqlite.enc"
    payload = b"encrypted backup"
    backup.write_bytes(payload)
    bucket = FakeBucket()

    result = upload_backup(settings, backup, bucket=bucket)

    assert result["key"] == "bk/steelhead-2026-12-10-030000.sqlite.enc"
    assert result["size"] == len(payload)
    assert bucket.objects[result["key"]] == len(payload)
    assert bucket.headers["x-oss-meta-sha256"] == hashlib.sha256(payload).hexdigest()


def test_upload_backup_rejects_plain_sqlite(tmp_path):
    settings = make_settings(tmp_path)
    backup = tmp_path / "steelhead-2026-12-10-030000.sqlite"
    backup.write_bytes(b"plain")
    with pytest.raises(RemoteBackupFailed):
        upload_backup(settings, backup, bucket=FakeBucket())


def test_upload_backup_wraps_oss_failure(tmp_path):
    settings = make_settings(tmp_path)
    backup = tmp_path / "steelhead-2026-12-10-030000.sqlite.enc"
    backup.write_bytes(b"encrypted")
    bucket = FakeBucket()
    bucket.fail_put = True
    with pytest.raises(RemoteBackupFailed) as exc:
        upload_backup(settings, backup, bucket=bucket)
    assert exc.value.details["error_type"] == "RuntimeError"


def test_prune_remote_only_deletes_old_matching_objects(tmp_path):
    settings = make_settings(tmp_path, retain_days=30)
    bucket = FakeBucket()
    bucket.objects.update(
        {
            "bk/": 0,
            "bk/steelhead-2020-01-01-000000.sqlite.enc": 10,
            "bk/steelhead-2026-12-09-000000.sqlite.enc": 10,
            "bk/notes.txt": 10,
        }
    )
    now = datetime(2026, 12, 10, 12, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    result = prune_remote(settings, bucket=bucket, now=now)
    assert result["deleted"] == ["bk/steelhead-2020-01-01-000000.sqlite.enc"]
    assert result["errors"] == []
    assert "bk/" in bucket.objects
    assert "bk/steelhead-2026-12-09-000000.sqlite.enc" in bucket.objects
    assert "bk/notes.txt" in bucket.objects


def test_prune_remote_disabled_by_zero_days(tmp_path):
    settings = make_settings(tmp_path, retain_days=0)
    bucket = FakeBucket()
    bucket.objects["bk/steelhead-2020-01-01-000000.sqlite.enc"] = 10
    assert prune_remote(settings, bucket=bucket) == {"deleted": [], "errors": []}
