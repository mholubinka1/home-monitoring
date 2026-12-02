"""The Weekly Schedule: Hive's seven-day schedule read and written in one place,
with its midnight and clock-change rules. Times are a made-up slot, never the
household's real schedule."""

from datetime import date, datetime
from typing import Any

import pytest

from common.weekly_schedule import WEEKDAYS, ScheduleSlot, WeeklySchedule


def _hive_week(**entries_by_day: list[tuple[int, float]]) -> dict[str, Any]:
    """Hive's payload shape; days not given have one 7 C entry from midnight."""
    return {
        day: [
            {"start": start, "value": {"target": target}}
            for start, target in entries_by_day.get(day, [(0, 7.0)])
        ]
        for day in WEEKDAYS
    }


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        {"monday": "no slots"},
        {day: [] for day in WEEKDAYS},
        {**_hive_week(), "friday": [{"start": "0", "value": {"target": 7.0}}]},
        {**_hive_week(), "friday": [{"start": 0, "value": {"target": "warm"}}]},
        {**_hive_week(), "friday": [{"start": 0, "value": 7.0}]},
        {key: value for key, value in _hive_week().items() if key != "sunday"},
    ],
    ids=[
        "none",
        "list",
        "day without slots",
        "empty days",
        "text start",
        "text target",
        "value not a mapping",
        "a day missing",
    ],
)
def test_a_week_that_is_not_day_names_with_slots_reads_as_unreadable(
    payload: object,
) -> None:
    assert WeeklySchedule(payload).readable is False


def test_a_week_of_day_names_with_slots_is_readable() -> None:
    assert WeeklySchedule(_hive_week()).readable is True


def test_the_target_is_the_entry_in_force_at_the_local_moment() -> None:
    week = WeeklySchedule(_hive_week(tuesday=[(0, 16.0), (340, 19.0)]))

    # Tuesday 2026-11-17: 05:40 is minute 340
    assert week.target_at(datetime(2026, 11, 17, 5, 39)) == 16.0
    assert week.target_at(datetime(2026, 11, 17, 5, 40)) == 19.0


def test_before_a_days_first_entry_the_previous_days_last_target_holds() -> None:
    week = WeeklySchedule(
        _hive_week(monday=[(0, 16.0), (1260, 7.0)], tuesday=[(340, 19.0)])
    )

    # Tuesday 05:00, before its first entry: Monday's last target still holds
    assert week.target_at(datetime(2026, 11, 17, 5, 0)) == 7.0


def test_a_days_slots_come_back_as_stored_instants_around_the_entry() -> None:
    # Tuesday 2026-07-21 is in summer time: the local clock is an hour ahead.
    week = WeeklySchedule(_hive_week(tuesday=[(0, 7.0), (340, 19.0), (385, 7.0)]))

    assert week.day_slots(date(2026, 7, 21)) == [
        ScheduleSlot(datetime(2026, 7, 20, 23, 0), datetime(2026, 7, 21, 4, 40), 7.0),
        ScheduleSlot(datetime(2026, 7, 21, 4, 40), datetime(2026, 7, 21, 5, 25), 19.0),
        ScheduleSlot(datetime(2026, 7, 21, 5, 25), datetime(2026, 7, 21, 23, 0), 7.0),
    ]


def test_on_the_spring_change_a_slot_inside_the_skipped_hour_is_dropped() -> None:
    # Sunday 2026-03-29: 01:00-02:00 local never happens. The 19 C entry at
    # 01:30 lies wholly inside it, so it is dropped, and the slot before it
    # ends where the next begins (02:00 BST, 01:00 UTC).
    week = WeeklySchedule(
        _hive_week(sunday=[(0, 7.0), (60, 12.0), (90, 19.0), (120, 16.0)])
    )

    assert week.day_slots(date(2026, 3, 29)) == [
        ScheduleSlot(datetime(2026, 3, 29, 0, 0), datetime(2026, 3, 29, 1, 0), 7.0),
        ScheduleSlot(datetime(2026, 3, 29, 1, 0), datetime(2026, 3, 29, 1, 0), 12.0),
        ScheduleSlot(datetime(2026, 3, 29, 1, 0), datetime(2026, 3, 29, 23, 0), 16.0),
    ]


def test_on_the_autumn_change_the_last_slot_ends_25_hours_after_the_day_starts() -> (
    None
):
    # Sunday 2026-10-25 starts at 00:00 BST (23:00 UTC the day before) and ends
    # at 00:00 GMT the next day.
    week = WeeklySchedule(_hive_week(sunday=[(0, 7.0), (1200, 19.0)]))

    assert week.day_slots(date(2026, 10, 25)) == [
        ScheduleSlot(datetime(2026, 10, 24, 23, 0), datetime(2026, 10, 25, 20, 0), 7.0),
        ScheduleSlot(datetime(2026, 10, 25, 20, 0), datetime(2026, 10, 26, 0, 0), 19.0),
    ]
