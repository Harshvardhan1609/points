"""Timezone conversion and date-range utilities (UTC storage, local display)."""

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from config import DEFAULT_TIMEZONE


def _get_zone(tz_name: str = DEFAULT_TIMEZONE) -> ZoneInfo:
    return ZoneInfo(tz_name)


def _coerce_local_date(
    target_date: date | datetime | None,
    tz_name: str = DEFAULT_TIMEZONE,
) -> date:
    if target_date is None:
        return to_local(utc_now(), tz_name=tz_name).date()
    if isinstance(target_date, datetime):
        if target_date.tzinfo is not None:
            return to_local(target_date, tz_name=tz_name).date()
        return target_date.date()
    return target_date


def utc_now() -> datetime:
    """Return the current timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


def to_local(dt: datetime, tz_name: str = DEFAULT_TIMEZONE) -> datetime:
    """Convert a UTC (or naive-UTC) datetime to the configured local timezone."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(_get_zone(tz_name))


def local_day_bounds(
    target_date: date | datetime | None = None,
    tz_name: str = DEFAULT_TIMEZONE,
) -> tuple[datetime, datetime]:
    """Return [start_utc, end_utc) for the given local calendar day."""
    local_date = _coerce_local_date(target_date, tz_name=tz_name)
    tz = _get_zone(tz_name)
    start_local = datetime.combine(local_date, time.min, tzinfo=tz)
    end_local = start_local + timedelta(days=1)
    return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)


def week_bounds(
    target_date: date | datetime | None = None,
    tz_name: str = DEFAULT_TIMEZONE,
) -> tuple[datetime, datetime]:
    """Return [start_utc, end_utc) for the Monday-Sunday local week containing target_date."""
    local_date = _coerce_local_date(target_date, tz_name=tz_name)
    monday = local_date - timedelta(days=local_date.weekday())
    tz = _get_zone(tz_name)
    start_local = datetime.combine(monday, time.min, tzinfo=tz)
    end_local = start_local + timedelta(days=7)
    return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)


def month_bounds(
    target_date: date | datetime | None = None,
    tz_name: str = DEFAULT_TIMEZONE,
) -> tuple[datetime, datetime]:
    """Return [start_utc, end_utc) for the local calendar month containing target_date."""
    local_date = _coerce_local_date(target_date, tz_name=tz_name)
    first_of_month = local_date.replace(day=1)
    if first_of_month.month == 12:
        first_of_next = first_of_month.replace(year=first_of_month.year + 1, month=1)
    else:
        first_of_next = first_of_month.replace(month=first_of_month.month + 1)

    tz = _get_zone(tz_name)
    start_local = datetime.combine(first_of_month, time.min, tzinfo=tz)
    end_local = datetime.combine(first_of_next, time.min, tzinfo=tz)
    return start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)
