"""The Comfort Window of a Local Day: the day it opens on owns all of it, even the
part after midnight (ADR-0041). No database."""

from datetime import date, datetime, time, timedelta

import pytest

from octopus_app.common.config import ComfortWindows, WindowTimes
from octopus_app.data import comfort_window

FRIDAY = date(2026, 11, 20)


def every_day(start: time, end: time) -> ComfortWindows:
    times = WindowTimes(start=start, end=end)
    return ComfortWindows(
        monday=times,
        tuesday=times,
        wednesday=times,
        thursday=times,
        friday=times,
        saturday=times,
        sunday=times,
    )


def test_fridays_default_window_runs_to_half_past_midnight_and_belongs_to_friday() -> (
    None
):
    window = comfort_window.of(ComfortWindows(), FRIDAY)

    assert window.day == FRIDAY
    assert window.opens == datetime(2026, 11, 20, 7, 30)
    assert window.closes == datetime(2026, 11, 21, 0, 30)


@pytest.mark.parametrize(
    ("day", "opens", "closes"),
    [
        # Monday to Thursday, before a weekday: 07:30 to 23:00
        (
            date(2026, 11, 16),
            datetime(2026, 11, 16, 7, 30),
            datetime(2026, 11, 16, 23, 0),
        ),
        (
            date(2026, 11, 17),
            datetime(2026, 11, 17, 7, 30),
            datetime(2026, 11, 17, 23, 0),
        ),
        (
            date(2026, 11, 18),
            datetime(2026, 11, 18, 7, 30),
            datetime(2026, 11, 18, 23, 0),
        ),
        (
            date(2026, 11, 19),
            datetime(2026, 11, 19, 7, 30),
            datetime(2026, 11, 19, 23, 0),
        ),
        # Friday, before a weekend day: 07:30 to 00:30 on Saturday
        (
            date(2026, 11, 20),
            datetime(2026, 11, 20, 7, 30),
            datetime(2026, 11, 21, 0, 30),
        ),
        # Saturday, before a weekend day: 08:30 to 00:30 on Sunday
        (
            date(2026, 11, 21),
            datetime(2026, 11, 21, 8, 30),
            datetime(2026, 11, 22, 0, 30),
        ),
        # Sunday, before a weekday: 08:30 to 23:00
        (
            date(2026, 11, 22),
            datetime(2026, 11, 22, 8, 30),
            datetime(2026, 11, 22, 23, 0),
        ),
    ],
)
def test_the_default_windows_end_by_the_next_days_kind(
    day: date, opens: datetime, closes: datetime
) -> None:
    window = comfort_window.of(ComfortWindows(), day)

    assert (window.opens, window.closes) == (opens, closes)


def test_a_window_ending_at_0000_closes_at_the_midnight_ending_its_day() -> None:
    window = comfort_window.of(every_day(time(5, 40), time(0, 0)), FRIDAY)

    assert window.closes == datetime(2026, 11, 21, 0, 0)


def test_a_window_whose_start_equals_its_end_lasts_24_hours() -> None:
    window = comfort_window.of(every_day(time(5, 40), time(5, 40)), FRIDAY)

    assert window.closes - window.opens == timedelta(hours=24)


def test_a_window_closing_after_midnight_into_the_spring_change_is_stored_in_gmt() -> (
    None
):
    # Saturday 28 March's window closes at 00:30 on Sunday 29 March, before the
    # clocks go forward at 01:00, so it is still GMT.
    window = comfort_window.of(every_day(time(5, 40), time(0, 30)), date(2026, 3, 28))

    assert window.stored_span == (
        datetime(2026, 3, 28, 5, 40),
        datetime(2026, 3, 29, 0, 30),
    )


def test_a_summer_window_is_stored_an_hour_behind_its_local_times() -> None:
    window = comfort_window.of(every_day(time(5, 40), time(6, 26)), date(2026, 7, 1))

    assert window.stored_span == (
        datetime(2026, 7, 1, 4, 40),
        datetime(2026, 7, 1, 5, 26),
    )


def test_a_day_whose_window_closes_before_midnight_is_settled_from_the_next_day() -> (
    None
):
    window = comfort_window.of(every_day(time(5, 40), time(6, 26)), FRIDAY)

    assert window.settled_from == datetime(2026, 11, 21, 0, 0)


def test_a_day_whose_window_closes_after_midnight_is_settled_from_its_close() -> None:
    window = comfort_window.of(every_day(time(5, 40), time(0, 30)), date(2026, 7, 3))

    # 00:30 BST on Saturday is 23:30 UTC on Friday, after the local midnight
    # starting Saturday (23:00 UTC).
    assert window.settled_from == datetime(2026, 7, 3, 23, 30)


def test_the_spring_change_day_is_settled_23_hours_after_it_starts() -> None:
    window = comfort_window.of(every_day(time(5, 40), time(6, 26)), date(2026, 3, 29))

    # The day starts at 00:00 GMT; by 05:40 the clocks have gone forward to BST.
    assert window.stored_span == (
        datetime(2026, 3, 29, 4, 40),
        datetime(2026, 3, 29, 5, 26),
    )
    assert window.settled_from == datetime(2026, 3, 29, 23, 0)


def test_the_autumn_change_day_is_settled_25_hours_after_it_starts() -> None:
    window = comfort_window.of(every_day(time(5, 40), time(6, 26)), date(2026, 10, 25))

    assert window.stored_span == (
        datetime(2026, 10, 25, 5, 40),
        datetime(2026, 10, 25, 6, 26),
    )
    assert window.settled_from == datetime(2026, 10, 26, 0, 0)


def test_a_close_in_the_autumn_changes_repeated_hour_is_its_first_occurrence() -> None:
    # Saturday 24 October's window closes at 01:30 on Sunday, an hour that happens
    # twice; the first, still BST, is taken.
    window = comfort_window.of(every_day(time(5, 40), time(1, 30)), date(2026, 10, 24))

    assert window.stored_span == (
        datetime(2026, 10, 24, 4, 40),
        datetime(2026, 10, 25, 0, 30),
    )
    assert window.settled_from == datetime(2026, 10, 25, 0, 30)


def test_fridays_window_is_still_open_at_0015_on_saturday_but_not_at_0045() -> None:
    sunday = date(2026, 11, 22)

    at_0015 = comfort_window.open_from(
        ComfortWindows(), datetime(2026, 11, 21, 0, 15), sunday
    )
    at_0045 = comfort_window.open_from(
        ComfortWindows(), datetime(2026, 11, 21, 0, 45), sunday
    )

    assert [window.day for window in at_0015] == [
        FRIDAY,
        date(2026, 11, 21),
        sunday,
    ]
    assert at_0015[0] == comfort_window.of(ComfortWindows(), FRIDAY)
    assert [window.day for window in at_0045] == [date(2026, 11, 21), sunday]
