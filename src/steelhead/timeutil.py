"""Time parsing and millisecond normalization.

The database compares UTC millisecond integers only. RFC3339 strings are kept
for display and audit.
"""

from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

UTC = timezone.utc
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


def _week_bounds(day: date, tz: ZoneInfo) -> tuple[int, int]:
    monday = day - timedelta(days=day.weekday())
    start = datetime(monday.year, monday.month, monday.day, tzinfo=tz)
    end = start + timedelta(days=7) - timedelta(milliseconds=1)
    return to_ms(start), to_ms(end)


def _month_bounds(year: int, month: int, tz: ZoneInfo) -> tuple[int, int]:
    start = datetime(year, month, 1, tzinfo=tz)
    last_day = calendar.monthrange(year, month)[1]
    end = datetime(year, month, last_day, 23, 59, 59, 999000, tzinfo=tz)
    return to_ms(start), to_ms(end)


def _year_bounds(year: int, tz: ZoneInfo) -> tuple[int, int]:
    start = datetime(year, 1, 1, tzinfo=tz)
    end = datetime(year, 12, 31, 23, 59, 59, 999000, tzinfo=tz)
    return to_ms(start), to_ms(end)


def _shift_month(year: int, month: int, delta: int) -> tuple[int, int]:
    total = year * 12 + (month - 1) + delta
    return divmod(total, 12)[0], divmod(total, 12)[1] + 1


def resolve_time_expression(
    expression: str | None,
    *,
    now: datetime,
    tz: ZoneInfo,
) -> ResolvedTime | None:
    """Resolve absolute and relative expressions without guessing unknown text."""

    if expression is None:
        return None
    raw = expression.strip()
    if not raw:
        return None

    local_now = now.astimezone(tz)
    today = local_now.date()

    exact_days = {
        "今天": 0,
        "today": 0,
        "昨天": 1,
        "yesterday": 1,
        "前天": 2,
        "day before yesterday": 2,
    }
    if raw in exact_days:
        start, end = _day_bounds(today - timedelta(days=exact_days[raw]), tz)
        return ResolvedTime(raw, start, end, "day", raw)

    if raw in {"本周", "这周", "this week"}:
        start, end = _week_bounds(today, tz)
        return ResolvedTime(raw, start, end, "week", raw)
    if raw in {"上周", "last week"}:
        start, end = _week_bounds(today - timedelta(days=7), tz)
        return ResolvedTime(raw, start, end, "week", raw)
    if raw in {"本月", "这个月", "this month"}:
        start, end = _month_bounds(today.year, today.month, tz)
        return ResolvedTime(raw, start, end, "month", raw)
    if raw in {"上个月", "上月", "last month"}:
        year, month = _shift_month(today.year, today.month, -1)
        start, end = _month_bounds(year, month, tz)
        return ResolvedTime(raw, start, end, "month", raw)
    if raw in {"今年", "this year"}:
        start, end = _year_bounds(today.year, tz)
        return ResolvedTime(raw, start, end, "year", raw)
    if raw in {"去年", "last year"}:
        start, end = _year_bounds(today.year - 1, tz)
        return ResolvedTime(raw, start, end, "year", raw)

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
        year, month = _shift_month(today.year, today.month, -months)
        start, end = _month_bounds(year, month, tz)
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


def derive_time_fields(
    *,
    occurred_at: str | None,
    valid_from: str | None,
    valid_to: str | None,
    time_precision: str,
    time_phrase: str | None,
    recorded_dt: datetime,
    tz: ZoneInfo,
) -> dict[str, object]:
    resolved = resolve_time_expression(occurred_at, now=recorded_dt, tz=tz)
    if resolved is None:
        occurred_ms = None
        occurred_end_ms = None
        precision = time_precision or "unknown"
        phrase = time_phrase
        occurred_raw = None
    else:
        occurred_ms = resolved.occurred_ms
        occurred_end_ms = resolved.occurred_end_ms
        precision = time_precision if time_precision != "unknown" else resolved.precision
        phrase = time_phrase or resolved.phrase
        occurred_raw = occurred_at

    vf_raw, vf_ms = normalize_validity(valid_from, tz)
    vt_raw, vt_ms = normalize_validity(valid_to, tz)
    recorded_ms = to_ms(recorded_dt)
    return {
        "occurred_at": occurred_raw,
        "occurred_ms": occurred_ms,
        "occurred_end_ms": occurred_end_ms,
        "valid_from": vf_raw,
        "valid_from_ms": vf_ms,
        "valid_to": vt_raw,
        "valid_to_ms": vt_ms,
        "recorded_at": format_rfc3339(recorded_dt),
        "recorded_ms": recorded_ms,
        "sort_ms": sort_ms_for(occurred_ms, recorded_ms, precision),
        "time_precision": precision,
        "time_phrase": phrase,
    }


_TIME_HINT = re.compile(
    r"(?P<expr>"
    r"\d{4}-\d{2}-\d{2}"
    r"|上个月|这个月|本月|上周|本周|这周|今天|昨天|前天|今年|去年"
    r"|today|yesterday|this week|last week|this month|last month|this year|last year"
    r"|\d+\s*(?:天|周|个月)前"
    r")",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class TimeHint:
    expression: str
    resolved: ResolvedTime
    cleaned_query: str


def find_time_expression(text: str | None, *, now: datetime, tz: ZoneInfo) -> TimeHint | None:
    """Extract the first supported time phrase from a natural-language query."""

    if not text:
        return None
    match = _TIME_HINT.search(text)
    if match is None:
        return None
    expression = match.group("expr")
    resolved = resolve_time_expression(expression, now=now, tz=tz)
    if resolved is None or resolved.occurred_ms is None:
        return None
    cleaned = (text[: match.start()] + " " + text[match.end() :]).strip(" \t\r\n，,。.?!？")
    return TimeHint(expression=expression, resolved=resolved, cleaned_query=cleaned)
