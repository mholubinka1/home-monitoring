"""The Weekly Schedule: Hive's seven-day schedule read and written in one place,
with its midnight and clock-change rules. Times are a made-up slot, never the
household's real schedule."""

from datetime import date, datetime
from typing import Any

import pytest

from common import weekly_schedule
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


TUESDAY = date(2026, 11, 17)  # winter: stored instants equal the local clock
AWAY = 10.0


def test_a_plan_written_into_the_week_reads_back_as_the_same_slot() -> None:
    plan = [
        weekly_schedule.PlanSlot(
            TUESDAY, datetime(2026, 11, 17, 5, 40), datetime(2026, 11, 17, 6, 25), 19.0
        )
    ]

    written, kept = WeeklySchedule(_hive_week()).with_plan(plan, TUESDAY, AWAY)
    read_back = WeeklySchedule(written.to_payload())

    # Before 05:40 Monday's last entry still holds, as Hive does with no 00:00 entry.
    assert read_back.day_slots(TUESDAY) == [
        ScheduleSlot(datetime(2026, 11, 17, 0, 0), datetime(2026, 11, 17, 5, 40), 7.0),
        ScheduleSlot(
            datetime(2026, 11, 17, 5, 40), datetime(2026, 11, 17, 6, 25), 19.0
        ),
        ScheduleSlot(datetime(2026, 11, 17, 6, 25), datetime(2026, 11, 18, 0, 0), AWAY),
    ]
    assert kept == [("wednesday", weekly_schedule.REASON_NO_SLOT)]


def test_a_slot_past_midnight_closes_at_2359_and_its_tail_opens_the_next_day() -> None:
    friday, saturday = date(2026, 11, 20), date(2026, 11, 21)
    plan = [
        weekly_schedule.PlanSlot(
            friday, datetime(2026, 11, 20, 23, 0), datetime(2026, 11, 21, 0, 30), 19.0
        ),
        weekly_schedule.PlanSlot(
            saturday, datetime(2026, 11, 21, 8, 30), datetime(2026, 11, 21, 9, 0), 19.0
        ),
    ]

    written, kept = WeeklySchedule(_hive_week()).with_plan(plan, friday, AWAY)
    payload = written.to_payload()

    assert payload["friday"] == [
        {"start": 1380, "value": {"target": 19.0}},
        {"start": 1439, "value": {"target": AWAY}},
    ]
    assert payload["saturday"] == [
        {"start": 0, "value": {"target": 19.0}},
        {"start": 30, "value": {"target": AWAY}},
        {"start": 510, "value": {"target": 19.0}},
        {"start": 540, "value": {"target": AWAY}},
    ]
    assert not kept
    # Read back, the evening holds across midnight but for the 23:59 minute, when
    # Friday's close (a start must be 0-1439) holds the Away Temperature.
    read_back = WeeklySchedule(payload)
    assert read_back.day_slots(friday)[-2:] == [
        ScheduleSlot(
            datetime(2026, 11, 20, 23, 0), datetime(2026, 11, 20, 23, 59), 19.0
        ),
        ScheduleSlot(
            datetime(2026, 11, 20, 23, 59), datetime(2026, 11, 21, 0, 0), AWAY
        ),
    ]
    assert read_back.day_slots(saturday)[0] == ScheduleSlot(
        datetime(2026, 11, 21, 0, 0), datetime(2026, 11, 21, 0, 30), 19.0
    )


def test_days_the_plan_does_not_replace_go_back_exactly_as_hive_sent_them() -> None:
    hive = _hive_week(thursday=[(0, 7), (340, 19)])  # integer targets, as Hive may send
    plan = [
        weekly_schedule.PlanSlot(
            TUESDAY, datetime(2026, 11, 17, 5, 40), datetime(2026, 11, 17, 6, 25), 19.0
        )
    ]

    written, _ = WeeklySchedule(hive).with_plan(plan, TUESDAY, AWAY)
    payload = written.to_payload()

    for day in WEEKDAYS:
        if day != "tuesday":
            assert payload[day] == hive[day]
            assert [type(e["value"]["target"]) for e in payload[day]] == [
                type(e["value"]["target"]) for e in hive[day]
            ]


def _with_thursday(entries: object) -> dict[str, Any]:
    return {**_hive_week(), "thursday": entries}


@pytest.mark.parametrize(
    ("payload", "message"),
    [
        (
            {k: v for k, v in _hive_week().items() if k != "sunday"},
            "the week must hold exactly the seven lowercase weekdays",
        ),
        (_with_thursday("no entries"), "thursday is not a list of entries"),
        (_with_thursday([]), "thursday has no entries"),
        (
            _with_thursday([{"start": 0, "value": {}}]),
            "thursday has an entry without a start and a target",
        ),
        (
            _with_thursday([{"start": True, "value": {"target": 7.0}}]),
            "thursday has a start that is not a minute of the day",
        ),
        (
            _hive_week(thursday=[(0, 7.0), (1440, 19.0)]),
            "thursday has a start that is not a minute of the day",
        ),
        (
            _hive_week(thursday=[(0, 7.0), (340, 19.0), (340, 7.0)]),
            "thursday has two entries starting at the same minute",
        ),
        (
            _with_thursday([{"start": 0, "value": {"target": "warm"}}]),
            "thursday has a target that is not a number",
        ),
        (
            _hive_week(thursday=[(0, 7.0), (340, 19.3)]),
            "thursday has a target that is not in half degrees",
        ),
    ],
    ids=[
        "a weekday missing",
        "day not a list",
        "day with no entries",
        "entry without a target",
        "start a bool",
        "start past 23:59",
        "same minute twice",
        "target not a number",
        "not half degrees",
    ],
)
def test_a_week_breaking_a_write_rule_is_refused_naming_the_weekday_and_rule(
    payload: dict[str, Any], message: str
) -> None:
    with pytest.raises(weekly_schedule.WeekRuleError, match=message):
        WeeklySchedule(payload).validate()


def test_a_week_hive_may_be_sent_passes_validation() -> None:
    WeeklySchedule(_hive_week(thursday=[(0, 7.0), (340, 19.0), (385, 7.0)])).validate()


def test_entry_order_and_int_or_float_targets_do_not_change_the_fingerprint() -> None:
    ordered = WeeklySchedule(_hive_week(thursday=[(0, 7.0), (340, 19.0)]))
    shuffled = WeeklySchedule(_hive_week(thursday=[(340, 19), (0, 7)]))

    assert ordered.fingerprint() == shuffled.fingerprint()


def test_a_malformed_week_fingerprints_without_raising_and_matches_no_good_week() -> (
    None
):
    malformed = WeeklySchedule({"thursday": [{"start": 0}]})

    assert malformed.fingerprint() != WeeklySchedule(_hive_week()).fingerprint()
