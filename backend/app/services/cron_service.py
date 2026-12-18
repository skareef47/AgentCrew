"""Cron expressions for agent schedules ("every morning at 9", "weekdays 8:30").

A schedule stores its own expression (5 fields: minute hour day month weekday),
its timezone and optionally an hour window, so nothing about the timing is
hardcoded in the code: the runner evaluates whatever the user saved.

Supported syntax per field: ``*``, numbers, ranges ``1-5``, steps ``*/15`` or
``9-17/2``, lists ``1,15,30``, and month/weekday names (``jan``, ``mon``;
weekday 0 and 7 are both Sunday). The classic Vixie quirk is kept: when both
day-of-month and day-of-week are restricted, a day matches if EITHER does.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

try:  # Windows has no system tz database; the tzdata package provides one.
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover - only on a Python without zoneinfo
    ZoneInfo = None  # type: ignore[assignment]

_FIELDS = (
    ("minute", 0, 59, {}),
    ("hour", 0, 23, {}),
    ("day", 1, 31, {}),
    ("month", 1, 12, {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
                      "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12}),
    ("weekday", 0, 7, {"sun": 0, "mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6}),
)
MAX_EXPRESSION_LENGTH = 100


class CronError(ValueError):
    """The expression is malformed. The message always names the bad field."""


@dataclass(frozen=True)
class CronSpec:
    expression: str
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    weekdays: frozenset[int]
    day_restricted: bool
    weekday_restricted: bool

    def matches_day(self, local: datetime) -> bool:
        # datetime.weekday(): Monday=0 ... Sunday=6; cron: Sunday=0.
        cron_weekday = (local.weekday() + 1) % 7
        if local.month not in self.months:
            return False
        in_day = local.day in self.days
        in_weekday = cron_weekday in self.weekdays
        if self.day_restricted and self.weekday_restricted:
            return in_day or in_weekday
        return in_day and in_weekday

    def matches(self, local: datetime) -> bool:
        return (
            local.minute in self.minutes
            and local.hour in self.hours
            and self.matches_day(local)
        )


def _parse_value(raw: str, low: int, high: int, names: dict[str, int], field: str) -> int:
    token = raw.strip().lower()
    if token in names:
        return names[token]
    if not token.isdigit():
        raise CronError(f"{field}: '{raw}' is not a number")
    value = int(token)
    if value < low or value > high:
        raise CronError(f"{field}: {value} is outside {low}-{high}")
    return value


def _parse_field(text: str, low: int, high: int, names: dict[str, int], field: str) -> set[int]:
    values: set[int] = set()
    for part in text.split(","):
        if not part:
            raise CronError(f"{field}: empty list item")
        step = 1
        if "/" in part:
            part, step_raw = part.split("/", 1)
            if not step_raw.isdigit() or int(step_raw) < 1:
                raise CronError(f"{field}: step must be a positive number")
            step = int(step_raw)
        if part == "*":
            start, end = low, high
        elif "-" in part:
            a, b = part.split("-", 1)
            start = _parse_value(a, low, high, names, field)
            end = _parse_value(b, low, high, names, field)
            if start > end:
                raise CronError(f"{field}: range {part} is reversed")
        else:
            start = _parse_value(part, low, high, names, field)
            end = high if step > 1 else start
        values.update(range(start, end + 1, step))
    if field == "weekday":
        # 7 is Sunday in some dialects; keep both spellings working.
        if 7 in values:
            values.discard(7)
            values.add(0)
    return values


def parse_cron(expression: str) -> CronSpec:
    """Parse a 5-field expression, raising CronError with a readable reason."""
    text = (expression or "").strip()
    if not text:
        raise CronError("expression is empty")
    if len(text) > MAX_EXPRESSION_LENGTH:
        raise CronError("expression is too long")
    parts = re.split(r"\s+", text)
    if len(parts) != 5:
        raise CronError("expected 5 fields: minute hour day month weekday")
    fields = []
    for part, (field, low, high, names) in zip(parts, _FIELDS):
        fields.append(_parse_field(part, low, high, names, field))
    minutes, hours, days, months, weekdays = fields
    return CronSpec(
        expression=" ".join(parts),
        minutes=frozenset(minutes),
        hours=frozenset(hours),
        days=frozenset(days),
        months=frozenset(months),
        weekdays=frozenset(weekdays),
        day_restricted=parts[2] != "*",
        weekday_restricted=parts[4] != "*",
    )


def resolve_timezone(name: str | None) -> timezone:
    """The named IANA zone, or UTC when empty/unknown (never a silent local guess)."""
    if not name or ZoneInfo is None:
        return timezone.utc  # type: ignore[return-value]
    try:
        return ZoneInfo(name)  # type: ignore[return-value]
    except Exception:
        return timezone.utc  # type: ignore[return-value]


def describe_cron(expression: str) -> str:
    """A short human phrase for the common shapes; '' when it is not one."""
    try:
        spec = parse_cron(expression)
    except CronError:
        return ""
    m, h, d, mo, w = spec.minutes, spec.hours, spec.days, spec.months, spec.weekdays
    if len(m) == 1 and len(h) == 1 and d == frozenset(range(1, 32)) and mo == frozenset(range(1, 13)):
        minute, hour = next(iter(m)), next(iter(h))
        clock = f"{hour:02d}:{minute:02d}"
        if w == frozenset({1, 2, 3, 4, 5}):
            return f"weekdays at {clock}"
        if w == frozenset(range(7)):
            return f"every day at {clock}"
        if len(w) == 1:
            names = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]
            return f"every {names[next(iter(w))]} at {clock}"
    if len(m) == 1 and h == frozenset(range(24)) and d == frozenset(range(1, 32)):
        return f"every hour at :{next(iter(m)):02d}"
    if m == frozenset({0}) and h == frozenset({0}) and d == frozenset(range(1, 32)) and w == frozenset(range(7)):
        if mo == frozenset(range(1, 13)):
            return "every day at midnight"
    return ""


def next_fire_at(
    expression: str,
    tz_name: str | None,
    *,
    after: datetime,
    window_start_hour: int | None = None,
    window_end_hour: int | None = None,
    horizon_days: int = 8,
) -> datetime | None:
    """The next UTC instant the expression fires, or None within the horizon.

    Times that fall in a repeated hour (DST fall-back) fire once; times that
    do not exist (spring-forward gap) are skipped, exactly like a cron daemon.
    """
    spec = parse_cron(expression)
    if after.tzinfo is None:
        after = after.replace(tzinfo=timezone.utc)
    tz = resolve_timezone(tz_name)
    start = after.astimezone(tz).replace(second=0, microsecond=0) + timedelta(minutes=1)
    day = start.replace(hour=0, minute=0)
    for _ in range(horizon_days + 1):
        if spec.matches_day(day):
            for hour in sorted(spec.hours):
                if window_start_hour is not None and hour < window_start_hour:
                    continue
                if window_end_hour is not None and hour >= window_end_hour:
                    continue
                for minute in sorted(spec.minutes):
                    naive = day.replace(hour=hour, minute=minute).replace(tzinfo=None)
                    aware = naive.replace(tzinfo=tz)
                    # A wall time inside a DST gap does not exist; skip it the
                    # way a cron daemon does. Ambiguous times (fold) fire once.
                    if aware.astimezone(timezone.utc).astimezone(tz).replace(tzinfo=None) != naive:
                        continue
                    if aware.astimezone(timezone.utc) >= after:
                        return aware.astimezone(timezone.utc)
        day += timedelta(days=1)
    return None
