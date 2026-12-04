"""The Weekly Schedule: Hive's seven-day schedule, read and written in one place.

Reading: `WeeklySchedule` answers the target in force at a local moment and a
local day's slots as stored instants (naive UTC). A slot inside a clock
change's skipped hour has no length and is dropped.

Writing: `with_plan` replaces today and tomorrow with the Comfort Plan's slots.
A slot running past midnight closes at 23:59 and its tail opens the next day;
no other entry is invented at midnight. A day with no plan slot of its own, or
a slot that does not start on the day, keeps Hive's entries. `validate` refuses
a week Hive must not be sent, and `fingerprint` tells one week from another.
"""

import copy
import hashlib
import json
import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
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
# Why a day kept Hive's entries.
REASON_NO_SLOT = "no plan slot"
REASON_OUTSIDE_DAY = "its plan slot does not start on the day"


@dataclass(frozen=True)
class ScheduleSlot:
    """A span held at one target (naive UTC)."""

    starts_at: datetime
    ends_at: datetime
    target: float


@dataclass(frozen=True, order=True)
class PlanSlot:
    """A Comfort Plan slot opening on a local day (naive UTC span)."""

    opening_day: date
    starts_at: datetime
    ends_at: datetime
    target: float


class WeekRuleError(ValueError):
    """A week breaks a write rule; its message names a weekday and the rule only,
    never input values."""


def _entry(start: int, target: float) -> dict[str, Any]:
    """A Hive schedule entry."""
    return {"start": start, "value": {"target": float(target)}}


def _starts_on(day: date, starts_at: datetime) -> bool:
    """Whether the instant falls on the local day."""
    return local_day.local_wall_time_of(starts_at).date() == day


def _ends_after_next_midnight(day: date, ends_at: datetime) -> bool:
    """Whether the instant is later than the local midnight ending the day."""
    return local_day.local_wall_time_of(ends_at) > datetime.combine(
        day + timedelta(days=1), time(0)
    )


def _is_well_formed_entry(entry: object) -> bool:
    """An entry is a dict with a start and a value dict holding a target."""
    return (
        isinstance(entry, dict)
        and "start" in entry
        and isinstance(entry.get("value"), dict)
        and "target" in entry["value"]
    )


def _is_number(value: object) -> bool:
    """A finite int or float, not a bool."""
    return (
        isinstance(value, int | float)
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _is_slot(raw: object) -> bool:
    """A dict with an integer start and a value dict holding a numeric target."""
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
        self._payload = copy.deepcopy(payload)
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

    def to_payload(self) -> dict[str, Any]:
        """A copy of the week as Hive's payload."""
        return copy.deepcopy(self._payload)

    def with_plan(
        self,
        plan_slots: Sequence[PlanSlot],
        today: date,
        away_temperature: float,
    ) -> tuple["WeeklySchedule", list[tuple[str, str]]]:
        """A copy of Hive's week with today and tomorrow replaced by their plan
        slots, and the (weekday, reason) of those that kept Hive's entries: a day
        with no plan slot of its own, or any slot that does not start on the day,
        keeps them. A replaced day holds its slots' starts and closes, a slot
        running past midnight closing at 23:59 and opening the next day with its
        tail (the target at 00:00 until its close); no other entry is invented
        at midnight."""
        week = self.to_payload()
        kept: list[tuple[str, str]] = []
        for day in (today, today + timedelta(days=1)):
            slots = sorted(s for s in plan_slots if s.opening_day == day)
            # The tail of yesterday's slot that ran past midnight opens the day.
            tails = sorted(
                s
                for s in plan_slots
                if s.opening_day == day - timedelta(days=1)
                and _starts_on(s.opening_day, s.starts_at)
                and _ends_after_next_midnight(s.opening_day, s.ends_at)
            )
            # A day with only yesterday's tail keeps Hive's entries: writing the
            # tail alone would hold the Away Temperature for the rest of that day.
            if not slots:
                kept.append((WEEKDAYS[day.weekday()], REASON_NO_SLOT))
                continue
            if not all(_starts_on(day, s.starts_at) for s in slots):
                kept.append((WEEKDAYS[day.weekday()], REASON_OUTSIDE_DAY))
                continue
            entries: list[dict[str, Any]] = []
            for tail in tails:
                entries.append(_entry(0, tail.target))
                entries.append(
                    _entry(
                        local_day.minutes_past_local_midnight(tail.ends_at, True),
                        away_temperature,
                    )
                )
            for slot in slots:
                entries.append(
                    _entry(
                        local_day.minutes_past_local_midnight(slot.starts_at),
                        slot.target,
                    )
                )
                # A start must be 0-1439, so a slot ending at or past the next
                # midnight closes at 23:59 (its tail opens the next day).
                ends_today = local_day.local_wall_time_of(slot.ends_at).date() == day
                close = (
                    min(
                        local_day.minutes_past_local_midnight(slot.ends_at, True),
                        MINUTES_IN_DAY - 1,
                    )
                    if ends_today
                    else MINUTES_IN_DAY - 1
                )
                entries.append(_entry(close, away_temperature))
            week[WEEKDAYS[day.weekday()]] = entries
        return WeeklySchedule(week), kept

    @property
    def readable(self) -> bool:
        """Whether the week can be read: all seven day names, each with slots."""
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
        is never returned: it is dropped before the ends are clamped to the
        next kept start, and again after, since clamping can create one. Equal
        neighbours are not merged."""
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
        clamped = [
            ScheduleSlot(
                starts,
                min(ends_at, kept[i + 1][0]) if i + 1 < len(kept) else ends_at,
                target,
            )
            for i, (starts, ends_at, target) in enumerate(kept)
        ]
        return [slot for slot in clamped if slot.ends_at > slot.starts_at]

    def validate(self) -> None:
        """Refuse a week Hive must not be sent: it must hold exactly the seven
        weekdays, each a list of entries at distinct whole minutes of the day,
        with targets in half degrees. A malformed week raises WeekRuleError
        too, never KeyError or TypeError. The messages name a weekday and a rule
        only."""
        week = self._payload
        if set(week) != set(WEEKDAYS):
            raise WeekRuleError(
                "the week must hold exactly the seven lowercase weekdays"
            )
        for day, entries in week.items():
            if not isinstance(entries, list):
                raise WeekRuleError(f"{day} is not a list of entries")
            if not entries:
                raise WeekRuleError(f"{day} has no entries")
            if not all(_is_well_formed_entry(entry) for entry in entries):
                raise WeekRuleError(f"{day} has an entry without a start and a target")
            starts = [entry["start"] for entry in entries]
            if any(
                isinstance(start, bool)
                or not isinstance(start, int)
                or not 0 <= start < MINUTES_IN_DAY
                for start in starts
            ):
                raise WeekRuleError(
                    f"{day} has a start that is not a minute of the day"
                )
            if len(set(starts)) != len(starts):
                raise WeekRuleError(
                    f"{day} has two entries starting at the same minute"
                )
            for entry in entries:
                target = entry["value"]["target"]
                if isinstance(target, bool) or not isinstance(target, int | float):
                    raise WeekRuleError(f"{day} has a target that is not a number")
                if (target * 2) % 1 != 0:
                    raise WeekRuleError(
                        f"{day} has a target that is not in half degrees"
                    )

    def fingerprint(self) -> str:
        """A stable SHA-256 hex digest of a week, to tell one from another: entries
        sorted by start and targets as floats, so equal weeks match however Hive
        orders or types them. Only `start` and `value.target` count: that is the
        whole of each entry Hive returns (spike #807), so any other field would be
        ignored. A malformed week (as Hive could return) is hashed as it is, so it
        never matches a well-formed one and never raises."""
        week = self._payload
        try:
            normalised: Any = {
                day: [
                    {
                        "start": entry["start"],
                        "value": {"target": float(entry["value"]["target"])},
                    }
                    for entry in sorted(entries, key=lambda entry: entry["start"])
                ]
                for day, entries in week.items()
            }
        except (AttributeError, KeyError, TypeError, ValueError):
            normalised = week
        return hashlib.sha256(
            json.dumps(normalised, sort_keys=True, default=str).encode()
        ).hexdigest()
