"""Time parsing and millisecond normalization.

The database only compares UTC millisecond integers. RFC3339 strings are kept
for display and audit.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

UTC = timezone.utc
_MS_PER_DAY = 86_400_000
_DATE_ONLY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_REL_DAY = re.compile(r"^(\d+)\s*天前$")
_REL_WEEK = re.compile(r"^(\d+)\s*周前$")
_REL_MONTH = re.compile(r"^(\d+)\s*个月前$")


def parse_rfc3339(value: str | datetime, default_tz: ZoneInfo) -> datetime:
    if isinstance(value, datetime):
        dt = value
    else:
        text = value.strip()
        if not text:
            raise ValueError("empty datetime")
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=default_tz)
    return dt.astimezone(UTC)


def format_rfc3339(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def to_ms(value: datetime) -> int:
    if value.tzinfo is None:
        raise ValueError("naive datetime has no timezone")
    return int(round(value.astimezone(UTC).timestamp() * 1000))


def from_ms(value: int) -> datetime:
    return datetime.fromtimestamp(value / 1000, tz=UTC)


def format_ms(value: int) -> str:
    return format_rfc3339(from_ms(value))


@dataclass(frozen=True)
class ResolvedTime:
    raw: str
    occurred_ms: int | None
    occurred_end_ms: int | None
    precision: str
    phrase: str | None


def _day_bounds(day: date, tz: ZoneInfo) -> tuple[int, int]:
    start = datetime(day.year, day.month, day.day, tzinfo=tz)
    end = start + timedelta(days=1) - timedelta(milliseconds=1)
    return to_ms(start), to_ms(end)


def _month_bounds(year: int, month: int, tz: ZoneInfo) -> tuple[int, int]:
    start = datetime(year, month, 1, tzinfo=tz)
    last_day = calendar.monthrange(year, month)[1]
    end = datetime(year, month, last_day, 23, 59, 59, 999000, tzinfo=tz)
    return to_ms(start), to_ms(end)


def resolve_time_expression(
    expression: str | None,
    *,
    now: datetime,
    tz: ZoneInfo,
) -> ResolvedTime | None:
    """Resolve common absolute and relative expressions.

    Unknown expressions return precision=unknown and no guessed timestamp.
    """

    if expression is None:
        return None
    raw = expression.strip()
    if not raw:
        return None

    local_now = now.astimezone(tz)
    today = local_now.date()

    if raw in {"今天", "today"}:
        start, end = _day_bounds(today, tz)
        return ResolvedTime(raw, start, end, "day", raw)
    if raw in {"昨天", "yesterday"}:
        start, end = _day_bounds(today - timedelta(days=1), tz)
        return ResolvedTime(raw, start, end, "day", raw)
    if raw in {"前天", "day before yesterday"}:
        start, end = _day_bounds(today - timedelta(days=2), tz)
        return ResolvedTime(raw, start, end, "day", raw)

    match = _REL_DAY.match(raw)
    if match:
        days = int(match.group(1))
        start, end = _day_bounds(today - timedelta(days=days), tz)
        return ResolvedTime(raw, start, end, "day", raw)

    match = _REL_WEEK.match(raw)
    if match:
        weeks = int(match.group(1))
        start, end = _day_bounds(today - timedelta(days=weeks * 7), tz)
        return ResolvedTime(raw, start, end, "day", raw)

    match = _REL_MONTH.match(raw)
    if match:
        months = int(match.group(1))
        total = today.year * 12 + (today.month - 1) - months
        year, month = divmod(total, 12)
        start, end = _month_bounds(year, month + 1, tz)
        return ResolvedTime(raw, start, end, "month", raw)

    if _DATE_ONLY.match(raw):
        try:
            day = date.fromisoformat(raw)
        except ValueError:
            return ResolvedTime(raw, None, None, "unknown", raw)
        start, end = _day_bounds(day, tz)
        return ResolvedTime(raw, start, end, "day", raw)

    try:
        dt = parse_rfc3339(raw, tz)
    except ValueError:
        return ResolvedTime(raw, None, None, "unknown", raw)

    if "T" not in raw and " " not in raw:
        precision = "day"
    elif ":" in raw and raw.count(":") == 1:
        precision = "minute"
    else:
        precision = "second"
    ms = to_ms(dt)
    return ResolvedTime(raw, ms, ms, precision, raw)


def normalize_validity(value: str | None, default_tz: ZoneInfo) -> tuple[str | None, int | None]:
    if not value:
        return None, None
    try:
        dt = parse_rfc3339(value, default_tz)
    except ValueError:
        return value, None
    return value, to_ms(dt)


def sort_ms_for(occurred_ms: int | None, recorded_ms: int, precision: str) -> int:
    return occurred_ms if occurred_ms is not None and precision != "unknown" else recorded_ms
