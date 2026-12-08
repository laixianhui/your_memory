from __future__ import annotations

import pytest

from steelhead.store import Store


@pytest.fixture()
def store(tmp_path):
    instance = Store(tmp_path / "steelhead.sqlite")
    try:
        yield instance
    finally:
        instance.close()
