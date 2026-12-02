"""The Weekly Schedule: Hive's seven-day schedule, read in one place."""

import math
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from common import local_day

WEEKDAYS = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)
MINUTES_IN_DAY = 1440


@dataclass(frozen=True)
class ScheduleSlot:
    """A span held at one target (naive UTC)."""

    starts_at: datetime
    ends_at: datetime
    target: float


def _is_number(value: object) -> bool:
    return (
        isinstance(value, int | float)
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _is_slot(raw: object) -> bool:
    if not isinstance(raw, dict):
        return False
    start, value = raw.get("start"), raw.get("value")
    return (
        isinstance(start, int)
        and not isinstance(start, bool)
        and isinstance(value, dict)
        and _is_number(value.get("target"))
    )


class WeeklySchedule:
    """Hive's week as slots by day name; `readable` is False when the payload
    is not all seven day names, each with slots."""

    def __init__(self, payload: Any) -> None:
        self._readable = isinstance(payload, dict) and all(
            isinstance(payload.get(day), list)
            and bool(payload[day])
            and all(_is_slot(slot) for slot in payload[day])
            for day in WEEKDAYS
        )
        self._entries = (
            {
                day: sorted(
                    (s["start"], float(s["value"]["target"])) for s in payload[day]
                )
                for day in WEEKDAYS
            }
            if self._readable
            else {}
        )

    @property
    def readable(self) -> bool:
        return self._readable

    def target_at(self, local_moment: datetime) -> float:
        """The target in force at the local moment (readable weeks only): the
        entry with the greatest start at or before its minutes after midnight;
        before the day's first entry, the previous day's last entry holds."""
        minutes = local_moment.hour * 60 + local_moment.minute
        weekday = local_moment.weekday()
        started = [
            target
            for start, target in self._entries[WEEKDAYS[weekday]]
            if start <= minutes
        ]
        return started[-1] if started else self._entries[WEEKDAYS[weekday - 1]][-1][1]

    def day_slots(self, day: date) -> list[ScheduleSlot]:
        """The local day's slots as stored instants (readable weeks only): from
        midnight the target in force, then each entry whose target differs from
        the last change; each runs to the next change, the last to the next
        midnight. A slot with no length (inside a clock change's skipped hour)
        is dropped and the one before it ends where the next begins."""
        midnight = datetime(day.year, day.month, day.day)
        changes = [(0, self.target_at(midnight))]
        for start, target in self._entries[WEEKDAYS[day.weekday()]]:
            if start > 0 and target != changes[-1][1]:
                changes.append((start, target))
        ends = [start for start, _ in changes[1:]] + [MINUTES_IN_DAY]
        spans = [
            (
                *local_day.naive_utc_span_of(
                    midnight + timedelta(minutes=begin),
                    midnight + timedelta(minutes=end),
                ),
                target,
            )
            for (begin, target), end in zip(changes, ends)
        ]
        kept = [span for span in spans if span[1] > span[0]]
        return [
            ScheduleSlot(
                starts,
                min(ends_at, kept[i + 1][0]) if i + 1 < len(kept) else ends_at,
                target,
            )
            for i, (starts, ends_at, target) in enumerate(kept)
        ]
