from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

DEFAULT_TIMEZONE = "Europe/London"
HALF_HOUR = timedelta(minutes=30)
ONE_HOUR = timedelta(hours=1)

# Module-level state: read at call time via get_local_timezone(), never bound
# at import, so set_local_timezone() takes effect for every caller.
_active_zone = ZoneInfo(DEFAULT_TIMEZONE)


def validate_timezone(name: str) -> ZoneInfo:
    # An unknown name raises ZoneInfoNotFoundError, which is a KeyError.
    try:
        return ZoneInfo(name)
    except (ValueError, OSError, KeyError) as exc:
        raise ValueError(f"Unknown timezone {name!r}") from exc


def set_local_timezone(name: str) -> None:
    # The configured zone is process-wide state, set once at app startup.
    global _active_zone  # pylint: disable=global-statement
    _active_zone = validate_timezone(name)


def get_local_timezone() -> ZoneInfo:
    return _active_zone


def to_local_date(instant: datetime) -> date:
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=UTC)
    return instant.astimezone(_active_zone).date()


def to_local_hour(instant: datetime) -> int:
    """The local hour of day (0 to 23) of an instant; a naive one is UTC."""
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=UTC)
    return instant.astimezone(_active_zone).hour


def start_of_local_day(local_date: date) -> datetime:
    return datetime(
        local_date.year, local_date.month, local_date.day, tzinfo=_active_zone
    ).astimezone(UTC)


def naive_utc_start_of_local_day(local_date: date) -> datetime:
    """Midnight starting the local day, as naive UTC (the stored form)."""
    return start_of_local_day(local_date).replace(tzinfo=None)


def local_wall_time_of(instant: datetime) -> datetime:
    """An instant as naive local wall-clock time; a naive one is UTC."""
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=UTC)
    return instant.astimezone(_active_zone).replace(tzinfo=None)


def minutes_past_local_midnight(instant: datetime, round_up: bool = False) -> int:
    """Whole minutes since local midnight of an instant (a naive one is UTC),
    rounded down, or up when round_up and seconds are left over."""
    local = local_wall_time_of(instant)
    minutes = local.hour * 60 + local.minute
    if round_up and (local.second or local.microsecond):
        minutes += 1
    return minutes


def naive_utc_of(local: datetime) -> datetime:
    """A naive local wall-clock time as naive UTC."""
    return local.replace(tzinfo=_active_zone).astimezone(UTC).replace(tzinfo=None)


def expected_half_hour_count(local_date: date) -> int:
    start_of_day = start_of_local_day(local_date)
    start_of_next_day = start_of_local_day(local_date + timedelta(days=1))
    duration = start_of_next_day - start_of_day
    return duration // HALF_HOUR


def hour_end_stamps(local_date: date) -> list[datetime]:
    # A weather_observation stamp H holds the hour ending at H (ADR-0029), so a
    # local day's stamps run from its 01:00 to the next 00:00 inclusive: 23, 24
    # or 25 on a clock-change day.
    stamp = start_of_local_day(local_date) + ONE_HOUR
    last = start_of_local_day(local_date + timedelta(days=1))
    stamps = []
    while stamp <= last:
        stamps.append(stamp)
        stamp += ONE_HOUR
    return stamps


def naive_utc_span_of(
    local_start: datetime, local_end: datetime
) -> tuple[datetime, datetime]:
    """A naive local span as naive UTC, the end never before the start: a start
    inside a clock change's skipped hour maps later than the end can."""
    starts = naive_utc_of(local_start)
    return starts, max(starts, naive_utc_of(local_end))
