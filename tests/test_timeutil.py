from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from steelhead.timeutil import (
    format_rfc3339,
    parse_rfc3339,
    resolve_time_expression,
    sort_ms_for,
    to_ms,
)


def test_parse_zulu_timestamp():
    tz = ZoneInfo("Asia/Shanghai")
    dt = parse_rfc3339("2026-12-08T10:00:00Z", tz)
    assert dt == datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)
    assert format_rfc3339(dt) == "2026-12-08T10:00:00.000Z"


def test_naive_timestamp_uses_default_timezone():
    tz = ZoneInfo("Asia/Shanghai")
    dt = parse_rfc3339("2026-12-08 10:00:00", tz)
    assert to_ms(dt) == to_ms(datetime(2026, 12, 8, 2, 0, tzinfo=timezone.utc))


def test_relative_day_is_stored_as_interval():
    tz = ZoneInfo("Asia/Shanghai")
    now = datetime(2026, 12, 8, 12, 0, tzinfo=tz)
    resolved = resolve_time_expression("昨天", now=now, tz=tz)
    assert resolved is not None
    assert resolved.precision == "day"
    assert resolved.occurred_ms is not None
    assert resolved.occurred_end_ms is not None
    assert resolved.occurred_end_ms - resolved.occurred_ms == 86_400_000 - 1


def test_unknown_time_does_not_guess():
    tz = ZoneInfo("Asia/Shanghai")
    now = datetime(2026, 12, 8, 12, 0, tzinfo=tz)
    resolved = resolve_time_expression("某个时候", now=now, tz=tz)
    assert resolved is not None
    assert resolved.precision == "unknown"
    assert resolved.occurred_ms is None


def test_sort_ms_falls_back_to_recorded_time():
    assert sort_ms_for(None, 123, "unknown") == 123
    assert sort_ms_for(456, 123, "day") == 456
