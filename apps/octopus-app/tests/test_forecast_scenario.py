"""Forecast Scenarios: from one Forecast Inputs snapshot, each scenario's live
line, Day-Ahead Forecast and slots, or why it is skipped. No database.

London is on GMT in November, so local time is UTC."""

from dataclasses import replace
from datetime import date, datetime, time, timedelta
from itertools import pairwise
from typing import Any

import pytest

from common.weekly_schedule import WeeklySchedule
from octopus_app.common.config import ComfortWindows, WindowTimes
from octopus_app.data import forecast_scenario, room_forecast
from octopus_app.data.forecast_inputs import ForecastInputs, UnitRates
from octopus_app.data.forecast_scenario import ScenarioForecast, Skipped
from octopus_app.data.model import RoomForecastIntervalRecord, RoomForecastSlotRecord
from octopus_app.data.thermal import ThermalNumbers

from .room_forecast_fixtures import (
    PINNED_WINDOWS,
    SLOT_END,
    SLOT_START,
    tuesday_slot_schedule,
    weekly_schedule,
    weekly_windows,
)

# A Tuesday, 14:05: the reading; rows run from 14:00 to the end of tomorrow.
NOW = datetime(2026, 11, 17, 14, 10)
READING = datetime(2026, 11, 17, 14, 5)
FIRST_HOUR = datetime(2026, 11, 17, 14)
TOMORROW = (datetime(2026, 11, 18), datetime(2026, 11, 19))


def _hours(first: datetime, end: datetime) -> list[datetime]:
    hours = []
    while first < end:
        hours.append(first)
        first += timedelta(hours=1)
    return hours


def snapshot(  # pylint: disable=too-many-arguments
    schedule: dict[str, Any] | None = None,
    end: datetime = TOMORROW[1],
    *,
    room: float = 18.0,
    reading: datetime = READING,
    now: datetime = NOW,
    unit_rate_p: float | None = None,
    **fields: Any,
) -> ForecastInputs:
    """As the job tests' fixtures have it: a room of `room` at the reading (18 C
    at 14:05) under the usable model (fitted hourly, no delay), steady 10 C
    outdoors with no sun from the reading's hour until `end`, the default 12 kW
    boiler, the given gas rate (none by default), the given Hive schedule (7 C
    all week by default), no hold and no comfort temperature; `fields` overrides
    any other field."""
    hours = _hours(reading.replace(minute=0), end)
    inputs = ForecastInputs(
        model=room_forecast.RoomModel(ThermalNumbers(0.02, 1.3, 0.3, 0.4, 0.08)),
        start=room_forecast.Start(room, reading),
        hours=hours,
        weather=[room_forecast.ForecastHour(hour, 10.0, 10.0, 0.0) for hour in hours],
        boiler_kw=12.0,
        now=now,
        day_ahead_day=TOMORROW,
        unit_rates=UnitRates(lambda _hour: unit_rate_p),
        computed_at=now,
        schedule=WeeklySchedule(schedule or weekly_schedule()),
        stored_plan_slots={},
        hold=None,
        comfort_target=None,
    )
    return replace(inputs, **fields)


def _forecast(result: ScenarioForecast | Skipped) -> ScenarioForecast:
    assert isinstance(result, ScenarioForecast), result
    return result


def _on_tomorrow(rows: list[RoomForecastIntervalRecord]) -> list[Any]:
    """Each of tomorrow's rows without its kind, to compare a live line with a
    day-ahead one."""
    return [
        (row.starts_at, row.room_temp, row.on_minutes, row.cost_gbp)
        for row in rows
        if TOMORROW[0] <= row.starts_at < TOMORROW[1]
    ]


def test_with_no_hold_the_live_and_day_ahead_lines_follow_the_schedule_as_programmed() -> (
    None
):
    # Given a schedule at 19 C on Tuesdays and Wednesdays, 7 C otherwise
    inputs = snapshot(weekly_schedule({"tuesday": 19.0, "wednesday": 19.0}))

    result = _forecast(forecast_scenario.current(inputs))

    # Then the live line runs in 10-minute rows from 14:00 to the end of
    # tomorrow, heating to hold 19 C
    assert result.live[0].starts_at == FIRST_HOUR
    assert result.live[-1].ends_at == TOMORROW[1]
    assert all(row.kind == "live" and row.scenario == "current" for row in result.live)
    assert result.live[-1].room_temp > 18.5
    assert sum(row.on_minutes for row in result.live) > 0
    # And tomorrow's Day-Ahead Forecast is the same line
    assert result.day_ahead is not None
    assert all(row.kind == "day_ahead" for row in result.day_ahead)
    assert _on_tomorrow(result.day_ahead) == _on_tomorrow(result.live)
    assert len(result.day_ahead) == 24 * 6
    # And the slots are today's and tomorrow's schedule slots
    assert [(slot.day, slot.position, slot.target) for slot in result.slots] == [
        (date(2026, 11, 17), 0, 19.0),
        (date(2026, 11, 18), 0, 19.0),
    ]


def test_a_hold_shapes_the_live_line_but_the_day_ahead_line_follows_the_schedule() -> (
    None
):
    # Given the thermostat holding 16 C (MANUAL, the Away Override) against a
    # schedule at 19 C
    inputs = snapshot(weekly_schedule({"tuesday": 19.0, "wednesday": 19.0}), hold=16.0)

    result = _forecast(forecast_scenario.current(inputs))

    # Then the live line settles at 16 C and the Day-Ahead Forecast at 19 C
    assert 15.5 < result.live[-1].room_temp < 16.5
    assert result.day_ahead is not None
    assert 18.5 < result.day_ahead[-1].room_temp < 19.5


def test_an_unreadable_schedule_skips_the_current_scenario_with_a_warning() -> None:
    inputs = snapshot(schedule={"monday": "not a schedule"})

    assert forecast_scenario.current(inputs) == Skipped(
        "the weekly schedule is missing or unreadable", warning=True
    )


def test_weather_ending_before_the_day_ahead_day_ends_leaves_no_day_ahead_rows() -> (
    None
):
    # Given weather only until 18:00 tomorrow
    inputs = snapshot(end=datetime(2026, 11, 18, 18))

    result = _forecast(forecast_scenario.current(inputs))

    # Then the live line stops there and tomorrow has no Day-Ahead Forecast
    assert result.live[-1].ends_at == datetime(2026, 11, 18, 18)
    assert result.day_ahead is None


def test_the_plan_lines_follow_the_comfort_plan_reaching_the_target_at_the_window() -> (
    None
):
    # Given a room of 14 C, a comfort temperature of 19.5 C and the window
    # opening at 06:30 on weekdays
    inputs = snapshot(room=14.0, comfort_target=19.5)

    result = _forecast(forecast_scenario.plan(inputs, PINNED_WINDOWS))

    # Then the live line heats to hold 19.5 C from tomorrow's 06:30
    assert all(row.kind == "live" and row.scenario == "plan" for row in result.live)
    at_opening = next(
        row for row in result.live if row.starts_at == datetime(2026, 11, 18, 6, 30)
    )
    assert at_opening.room_temp >= 19.4
    # And tomorrow's Day-Ahead Forecast is the same line
    assert result.day_ahead is not None
    assert all(
        row.kind == "day_ahead" and row.scenario == "plan" for row in result.day_ahead
    )
    assert _on_tomorrow(result.day_ahead) == _on_tomorrow(result.live)


def test_no_comfort_temperature_skips_the_plan_without_a_warning() -> None:
    assert forecast_scenario.plan(snapshot(), PINNED_WINDOWS) == Skipped(
        "no comfort temperature"
    )


def _stored_plan_slot(day: date, starts_at: datetime, ends_at: datetime) -> Any:
    return RoomForecastSlotRecord(day, "plan", 0, starts_at, ends_at, 18.0, READING)


def _slots_of(result: ScenarioForecast, day: date) -> list[Any]:
    return [
        (slot.starts_at, slot.ends_at, slot.target)
        for slot in result.slots
        if slot.day == day
    ]


def test_a_plan_start_that_has_passed_keeps_its_stored_start_while_the_end_and_target_update() -> (
    None
):
    # Given today's stored plan slot started at 05:50, before now (14:10)
    today = date(2026, 11, 17)
    stored = _stored_plan_slot(
        today, datetime(2026, 11, 17, 5, 50), datetime(2026, 11, 17, 22)
    )
    inputs = snapshot(room=14.0, comfort_target=19.5, stored_plan_slots={today: stored})

    result = _forecast(forecast_scenario.plan(inputs, PINNED_WINDOWS))

    # Then today's slot keeps 05:50 and takes the new end and target
    assert _slots_of(result, today) == [
        (datetime(2026, 11, 17, 5, 50), datetime(2026, 11, 18), 19.5)
    ]


def test_a_plan_slot_is_carried_over_unchanged_after_its_window_has_closed() -> None:
    # Given today's window ran 06:30 to 22:00 and its stored slot 05:50 to 22:00
    today = date(2026, 11, 17)
    windows = weekly_windows(
        WindowTimes(start=time(6, 30), end=time(22, 0)),
        WindowTimes(start=time(6, 30), end=time(22, 0)),
    )
    stored = _stored_plan_slot(
        today, datetime(2026, 11, 17, 5, 50), datetime(2026, 11, 17, 22)
    )
    # When the plan runs at 22:30, after the window has closed
    inputs = snapshot(
        end=datetime(2026, 11, 20),
        room=14.0,
        reading=datetime(2026, 11, 17, 22, 25),
        now=datetime(2026, 11, 17, 22, 30),
        comfort_target=19.5,
        stored_plan_slots={today: stored},
    )

    result = _forecast(forecast_scenario.plan(inputs, windows))

    # Then today's stored slot is still there, as it was
    assert [slot for slot in result.slots if slot.day == today] == [stored]


# Ported from the job's DB tests: the rules now live in the scenarios.

TUESDAY_19 = {"tuesday": 19.0}


def test_a_slot_target_above_the_room_is_held_with_the_least_heating() -> None:
    # Given Tuesday's slot targets 19 C and the room is at 18 C
    inputs = snapshot(weekly_schedule(TUESDAY_19))

    rows = _forecast(forecast_scenario.current(inputs)).live

    # Then the heating stops once the room is at 19 C, at 14:50. The heat alone
    # would need about (19 - 18 + 0.07) / 1.3 of an hour, 49 minutes; it stores
    # 45.4, because heat that has arrived keeps warming the room (the model's
    # carried 0.3 C an hour of heating, for the hour after it)
    assert sum(row.on_minutes for row in rows[:5]) == pytest.approx(45.4, abs=0.5)
    assert rows[5].starts_at == datetime(2026, 11, 17, 14, 50)
    assert rows[5].room_temp == pytest.approx(19.0, abs=0.01)
    assert rows[5].on_minutes == 0


def test_heating_kwh_and_cost_follow_the_boiler_kw_and_the_gas_rate() -> None:
    # Given a 6 kW boiler and gas at 6 p per kWh
    inputs = snapshot(weekly_schedule(TUESDAY_19), boiler_kw=6.0, unit_rate_p=6.0)

    first = _forecast(forecast_scenario.current(inputs)).live[0]

    # Then the first row's 6 minutes (14:04 to 14:10) is 6/60 * 6 = 0.6 kWh,
    # costing 0.6 * 6 / 100 = 0.036 pounds
    assert first.on_minutes == 6.0
    assert first.heating_kwh == pytest.approx(0.6)
    assert first.cost_gbp == pytest.approx(0.036)


def test_cost_is_empty_without_a_gas_rate() -> None:
    # Given no gas rate and the default 12 kW boiler
    inputs = snapshot(weekly_schedule(TUESDAY_19))

    first = _forecast(forecast_scenario.current(inputs)).live[0]

    # Then the energy is estimated, 6 minutes at 12 kW, and there is no cost
    assert first.heating_kwh == pytest.approx(1.2)
    assert first.cost_gbp is None


def test_a_model_fitted_hourly_forecasts_the_same_room_each_hour_as_hourly() -> None:
    # Given a model fitted on hourly steps, a 7 C schedule and 18 C at 14:00
    inputs = snapshot(reading=datetime(2026, 11, 17, 14))

    rows = _forecast(forecast_scenario.current(inputs)).live

    # Then the room at each whole hour is what the hourly forecast gave, each
    # hour changing it by 0.02 * (10 - room) + 0.08, to a few thousandths of a
    # degree: 30 steps follow the room's curve a little more closely than one
    by_start = {row.starts_at: row.room_temp for row in rows}
    room = 18.0
    for hour in range(15, 20):
        room += 0.02 * (10 - room) + 0.08
        assert by_start[datetime(2026, 11, 17, hour)] == pytest.approx(room, abs=5e-3)


def test_a_hold_of_no_heating_heats_no_row() -> None:
    # Given Hive's mode is OFF (no heating held), though the schedule asks for 19 C
    inputs = snapshot(weekly_schedule(TUESDAY_19), hold=room_forecast.NO_TARGET)

    rows = _forecast(forecast_scenario.current(inputs)).live

    # Then no row heats, and the room cools to 17.992 C at 14:10
    assert {row.on_minutes for row in rows} == {0}
    assert rows[1].room_temp == pytest.approx(17.992, abs=1e-4)


def test_a_hand_set_target_is_held_over_a_schedule_that_asks_for_less() -> None:
    # Given MANUAL at 21 C set by hand, though the schedule asks for only 7 C
    rows = _forecast(forecast_scenario.current(snapshot(hold=21.0))).live

    # Then the live line heats towards 21 C at once, and is still holding it at
    # the end of tomorrow, when the 7 C schedule would have let it cool
    assert rows[0].on_minutes > 0
    assert rows[-1].room_temp == pytest.approx(21.0, abs=0.1)


def test_the_plan_heats_flat_out_in_todays_window_and_preheats_least_tomorrow() -> None:
    # Given a comfort temperature of 19.5 C and the room at 18 C
    inputs = snapshot(comfort_target=19.5)

    rows = _forecast(forecast_scenario.plan(inputs, PINNED_WINDOWS)).live

    # Then the plan covers the same rows as the current line
    current = _forecast(forecast_scenario.current(inputs)).live
    assert [row.starts_at for row in rows] == [row.starts_at for row in current]
    # and heats from 18 C flat out from the 14:04 step, already in today's window,
    # up to 19.5 C: the first row's 6 minutes and then every 10-minute row full
    assert rows[0].on_minutes == 6.0
    assert [row.on_minutes for row in rows[1:5]] == [10.0] * 4
    by_start = {row.starts_at: row for row in rows}
    day = datetime(2026, 11, 18)
    # tomorrow the room cools overnight while held at 19.5 C to midnight, to
    # 18.89 C at 06:00. It needs 19.5 C at 06:30, so the pre-heat starts at 06:00:
    # flat out for two rows and 9 minutes of the third, ending at 19.5 C at 06:30
    assert by_start[day.replace(hour=5, minute=50)].on_minutes == 0
    assert by_start[day.replace(hour=6)].room_temp == pytest.approx(18.89, abs=1e-2)
    assert [
        by_start[day.replace(hour=6, minute=minute)].on_minutes
        for minute in (0, 10, 20)
    ] == [10.0, 10.0, 9.0]
    assert by_start[day.replace(hour=6, minute=30)].room_temp == pytest.approx(
        19.5, abs=1e-3
    )
    assert by_start[day.replace(hour=6, minute=30)].on_minutes == 0


def test_the_weekend_plan_starts_at_0744() -> None:
    # Given it is Friday afternoon, so tomorrow is a Saturday, and 19 C comfort
    friday = datetime(2026, 11, 20, 14, 10)
    inputs = snapshot(
        end=datetime(2026, 11, 22),
        reading=friday - timedelta(minutes=5),
        now=friday,
        comfort_target=19.0,
        day_ahead_day=(datetime(2026, 11, 21), datetime(2026, 11, 22)),
    )

    rows = _forecast(forecast_scenario.plan(inputs, PINNED_WINDOWS)).live

    # Then the room is at 19 C at 07:50, the first row after the 07:44 opening,
    # and the pre-heat has not started before 06:30
    by_start = {row.starts_at: row for row in rows}
    assert by_start[datetime(2026, 11, 21, 7, 50)].room_temp == pytest.approx(
        19.0, abs=0.01
    )
    assert all(
        row.on_minutes == 0
        for start, row in by_start.items()
        if datetime(2026, 11, 21) <= start < datetime(2026, 11, 21, 6, 30)
    )


def test_a_configured_comfort_window_moves_the_plan() -> None:
    # Given a configured Wednesday (tomorrow) window starting at 09:00
    windows = ComfortWindows.model_validate(
        {"wednesday": {"start": "09:00", "end": "00:00"}}
    )

    result = forecast_scenario.plan(snapshot(comfort_target=19.0), windows)

    # Then tomorrow's room is 19 C at 09:00, the pre-heat ending in the hour before
    by_start = {row.starts_at: row for row in _forecast(result).live}
    assert by_start[datetime(2026, 11, 18, 9)].room_temp == pytest.approx(
        19.0, abs=1e-3
    )


def test_plan_rows_carry_kwh_and_cost_like_the_current_rows() -> None:
    inputs = snapshot(comfort_target=19.0, boiler_kw=6.0, unit_rate_p=6.0)

    first = _forecast(forecast_scenario.plan(inputs, PINNED_WINDOWS)).live[0]

    # Then the first plan row, 6 minutes, is 0.6 kWh and 0.036 pounds
    assert first.on_minutes == 6.0
    assert first.heating_kwh == pytest.approx(0.6)
    assert first.cost_gbp == pytest.approx(0.036)


def test_a_hold_of_no_heating_does_not_stop_the_plan() -> None:
    inputs = snapshot(comfort_target=19.0, hold=room_forecast.NO_TARGET)

    result = forecast_scenario.plan(inputs, PINNED_WINDOWS)

    assert _forecast(result).live[0].on_minutes == 6.0


# The slots, for the dashboard's schedule table (feature-schedule-table-panel).


def _at(now: datetime, end: datetime, **fields: Any) -> ForecastInputs:
    """A snapshot at `now`, from a reading five minutes earlier until `end`,
    with the day after `now` as the day-ahead day."""
    day_ahead = datetime.combine(now.date() + timedelta(days=1), time())
    return snapshot(
        reading=now - timedelta(minutes=5),
        now=now,
        end=end,
        day_ahead_day=(day_ahead, day_ahead + timedelta(days=1)),
        **fields,
    )


# A Tuesday, ten minutes into the 05:00 hour.
MORNING = datetime(2026, 11, 17, 5, 10)
TUESDAY = date(2026, 11, 17)


def _current_slots(
    schedule: dict[str, Any], day: date = TUESDAY, **fields: Any
) -> list[Any]:
    inputs = _at(
        fields.pop("now", MORNING),
        fields.pop("end", TOMORROW[1]),
        schedule=schedule,
        room=16.0,
        **fields,
    )
    return _slots_of(_forecast(forecast_scenario.current(inputs)), day)


def test_the_days_slots_run_from_each_start_to_the_next_and_the_last_to_midnight() -> (
    None
):
    # Given Tuesday slots at 00:00 (7 C), 05:40 (19 C) and 06:25 (7 C)
    slots = _current_slots(tuesday_slot_schedule())

    # Then today's current slots run 00:00-05:40 at 7, 05:40-06:25 at 19 and
    # 06:25-00:00 at 7
    assert slots == [
        (datetime(2026, 11, 17, 0, 0), datetime(2026, 11, 17, 5, 40), 7.0),
        (datetime(2026, 11, 17, 5, 40), datetime(2026, 11, 17, 6, 25), 19.0),
        (datetime(2026, 11, 17, 6, 25), datetime(2026, 11, 18, 0, 0), 7.0),
    ]


def test_a_first_slot_after_midnight_is_preceded_by_the_previous_days_last_target() -> (
    None
):
    # Given Tuesday's first slot starts at 05:40 and Monday ends at 9 C
    schedule = weekly_schedule()
    schedule["monday"] = [{"start": 0, "value": {"target": 9.0}}]
    schedule["tuesday"] = [
        {"start": SLOT_START, "value": {"target": 19.0}},
        {"start": SLOT_END, "value": {"target": 7.0}},
    ]

    # Then Monday's 9 C runs from 00:00 to 05:40
    assert _current_slots(schedule)[0] == (
        datetime(2026, 11, 17, 0, 0),
        datetime(2026, 11, 17, 5, 40),
        9.0,
    )


def test_consecutive_slots_with_the_same_target_are_one_slot() -> None:
    # Given Tuesday's slots at 00:00 and 05:40 both at 7 C
    schedule = weekly_schedule()
    schedule["tuesday"] = [
        {"start": 0, "value": {"target": 7.0}},
        {"start": SLOT_START, "value": {"target": 7.0}},
    ]

    # Then today is one slot from 00:00 to 00:00
    assert _current_slots(schedule) == [
        (datetime(2026, 11, 17, 0, 0), datetime(2026, 11, 18, 0, 0), 7.0)
    ]


def test_the_slots_are_kept_and_nothing_costs_when_no_heating_is_held() -> None:
    # Given Hive's mode is OFF (no heating held) and gas at 6 p per kWh
    inputs = _at(
        MORNING,
        TOMORROW[1],
        schedule=tuesday_slot_schedule(),
        room=16.0,
        hold=room_forecast.NO_TARGET,
        unit_rate_p=6.0,
    )

    result = _forecast(forecast_scenario.current(inputs))

    # Then today's three slots are still there, and no row costs anything
    assert len(_slots_of(result, TUESDAY)) == 3
    assert all(row.cost_gbp == 0 for row in result.live)


# 29 March 2026, a Sunday when London moves to BST at 01:00 UTC.
SPRING_FORWARD = datetime(2026, 3, 29, 5, 10)


def test_the_slot_times_are_the_correct_instants_on_a_clock_change_day() -> None:
    # Given Sunday slots at 00:00 (7 C), 05:40 (19 C) and 06:25 (7 C), local time
    schedule = weekly_schedule()
    schedule["sunday"] = [
        {"start": 0, "value": {"target": 7.0}},
        {"start": SLOT_START, "value": {"target": 19.0}},
        {"start": SLOT_END, "value": {"target": 7.0}},
    ]

    slots = _current_slots(
        schedule, date(2026, 3, 29), now=SPRING_FORWARD, end=datetime(2026, 3, 31)
    )

    # Then 05:40 BST is 04:40 UTC, and the day runs from 00:00 GMT to 23:00 UTC
    assert [(start, end) for start, end, _target in slots] == [
        (datetime(2026, 3, 29, 0, 0), datetime(2026, 3, 29, 4, 40)),
        (datetime(2026, 3, 29, 4, 40), datetime(2026, 3, 29, 5, 25)),
        (datetime(2026, 3, 29, 5, 25), datetime(2026, 3, 29, 23, 0)),
    ]


def test_a_slot_boundary_in_the_spring_forward_gap_never_ends_before_it_starts() -> (
    None
):
    # Given a Sunday slot from 01:45 to 02:15, when local 01:00-02:00 does not exist
    schedule = weekly_schedule()
    schedule["sunday"] = [
        {"start": 0, "value": {"target": 7.0}},
        {"start": 105, "value": {"target": 19.0}},
        {"start": 135, "value": {"target": 7.0}},
    ]
    inputs = _at(SPRING_FORWARD, datetime(2026, 3, 31), schedule=schedule, room=16.0)

    sunday = [
        slot
        for slot in _forecast(forecast_scenario.current(inputs)).slots
        if slot.day == date(2026, 3, 29)
    ]

    # Then no slot ends before it starts or has no length, the positions run
    # from 0, and the slots do not overlap
    assert sunday
    assert all(slot.ends_at > slot.starts_at for slot in sunday)
    assert [slot.position for slot in sunday] == list(range(len(sunday)))
    assert all(a.ends_at <= b.starts_at for a, b in pairwise(sunday))


def test_the_plan_slot_ends_at_the_correct_instant_on_a_clock_change_day() -> None:
    # Given a cold room and a comfort temperature on the spring-forward day
    inputs = _at(SPRING_FORWARD, datetime(2026, 3, 31), room=14.0, comfort_target=19.5)

    result = _forecast(forecast_scenario.plan(inputs, PINNED_WINDOWS))

    # Then the window closes at midnight BST, which is 23:00 UTC
    assert [end for _start, end, _target in _slots_of(result, date(2026, 3, 29))] == [
        datetime(2026, 3, 29, 23, 0)
    ]


def test_the_plan_slot_runs_from_its_pre_heat_start_to_midnight_at_the_target() -> None:
    # Given a comfort temperature of 19.5 C, a cold room and the window opening
    # at 06:30 on weekdays
    inputs = snapshot(room=14.0, comfort_target=19.5)

    result = _forecast(forecast_scenario.plan(inputs, PINNED_WINDOWS))

    # Then tomorrow's slot starts before 06:30 (the pre-heat), ends at midnight
    # and holds 19.5 C
    [(starts_at, ends_at, target)] = _slots_of(result, date(2026, 11, 18))
    assert datetime(2026, 11, 18) < starts_at < datetime(2026, 11, 18, 6, 30)
    assert ends_at == datetime(2026, 11, 19)
    assert target == 19.5


def test_a_plan_start_that_is_exactly_now_is_kept() -> None:
    # Given today's stored plan slot starts at the minute the plan runs
    today = date(2026, 11, 17)
    stored = _stored_plan_slot(today, NOW, datetime(2026, 11, 17, 22))
    inputs = snapshot(room=14.0, comfort_target=19.5, stored_plan_slots={today: stored})

    result = _forecast(forecast_scenario.plan(inputs, PINNED_WINDOWS))

    # Then the start is still that minute
    assert [start for start, _end, _target in _slots_of(result, today)] == [NOW]


def test_a_plan_start_still_ahead_is_replaced_by_the_new_one() -> None:
    # Given tomorrow's stored plan slot starts at 05:00, after now
    tomorrow = date(2026, 11, 18)
    stored = _stored_plan_slot(
        tomorrow, datetime(2026, 11, 18, 5), datetime(2026, 11, 18, 22)
    )
    inputs = snapshot(
        room=14.0, comfort_target=19.5, stored_plan_slots={tomorrow: stored}
    )

    result = _forecast(forecast_scenario.plan(inputs, PINNED_WINDOWS))

    # Then the start is the newly calculated one
    [(starts_at, _end, _target)] = _slots_of(result, tomorrow)
    assert starts_at != datetime(2026, 11, 18, 5)


FRIDAY = datetime(2026, 11, 20, 14, 10)


def test_each_plan_slot_belongs_to_the_day_its_window_opens() -> None:
    # Given Friday's window runs 06:00 to 03:00 (Saturday) and Saturday's 01:00 to
    # 22:00, so both close on Saturday
    windows = weekly_windows(
        WindowTimes(start=time(6, 0), end=time(3, 0)),
        WindowTimes(start=time(1, 0), end=time(22, 0)),
    )
    inputs = _at(FRIDAY, datetime(2026, 11, 22), room=14.0, comfort_target=19.0)

    slots = _forecast(forecast_scenario.plan(inputs, windows)).slots

    # Then there is one plan slot per opening day, Friday's ending Saturday 03:00
    assert [(slot.day.day, slot.position, slot.ends_at) for slot in slots] == [
        (20, 0, datetime(2026, 11, 21, 3, 0)),
        (21, 0, datetime(2026, 11, 21, 22, 0)),
    ]


def test_two_windows_closing_at_the_same_instant_each_get_a_plan_slot() -> None:
    # Given Friday's window runs 22:00 to 06:00 (Saturday) and Saturday's 00:00 to
    # 06:00, so both close Saturday 06:00
    windows = weekly_windows(
        WindowTimes(start=time(22, 0), end=time(6, 0)),
        WindowTimes(start=time(0, 0), end=time(6, 0)),
    )
    inputs = _at(
        datetime(2026, 11, 20, 20, 10),
        datetime(2026, 11, 22),
        room=14.0,
        comfort_target=19.0,
    )

    slots = _forecast(forecast_scenario.plan(inputs, windows)).slots

    # Then there is one plan slot for each opening day
    assert [(slot.day.day, slot.position, slot.ends_at) for slot in slots] == [
        (20, 0, datetime(2026, 11, 21, 6, 0)),
        (21, 0, datetime(2026, 11, 21, 6, 0)),
    ]


def _plan_slot_ends(now: datetime, **fields: Any) -> dict[int, datetime]:
    """The plan slots' ends (naive UTC) under the default windows, by the day of
    the month each slot's window opened on, for an 18 C room and 17 C comfort."""
    inputs = _at(
        now,
        datetime.combine(now.date() + timedelta(days=2), time()),
        comfort_target=17.0,
        **fields,
    )
    result = _forecast(forecast_scenario.plan(inputs, ComfortWindows()))
    return {slot.day.day: slot.ends_at for slot in result.slots}


def test_fridays_plan_slot_runs_to_0030_on_saturday_with_the_default_windows() -> None:
    ends = _plan_slot_ends(FRIDAY)

    # Then Friday's slot ends at 00:30 on Saturday, and Saturday's at 00:30 on Sunday
    assert ends[20] == datetime(2026, 11, 21, 0, 30)
    assert ends[21] == datetime(2026, 11, 22, 0, 30)


def test_sundays_plan_slot_ends_at_2300_with_the_default_windows() -> None:
    # Sunday's slot ends at 23:00, before a weekday
    assert _plan_slot_ends(datetime(2026, 11, 22, 14, 10))[22] == datetime(
        2026, 11, 22, 23, 0
    )


def test_yesterdays_plan_slot_stays_for_the_whole_of_today() -> None:
    # Given Friday's stored plan slot ran to 00:30 on Saturday, and it is now
    # Saturday afternoon, long after that window closed
    friday = date(2026, 11, 20)
    stored = _stored_plan_slot(
        friday, datetime(2026, 11, 20, 6, 50), datetime(2026, 11, 21, 0, 30)
    )

    ends = _plan_slot_ends(
        datetime(2026, 11, 21, 14, 10), stored_plan_slots={friday: stored}
    )

    # Then Friday's slot is still there, so hive-app can still write its tail
    assert ends[20] == datetime(2026, 11, 21, 0, 30)


def test_an_open_window_keeps_its_opening_days_value_after_a_step_down() -> None:
    # Given Friday's comfort temperature of 17.0 and Saturday's of 16.5 (a step
    # down), and it is 00:10 on Saturday with Friday's window open until 00:30
    inputs = _at(
        datetime(2026, 11, 21, 0, 10),
        datetime(2026, 11, 23),
        room=16.7,
        comfort_target=lambda day: 17.0 if day == date(2026, 11, 20) else 16.5,
    )

    result = _forecast(forecast_scenario.plan(inputs, ComfortWindows()))

    # Then Friday's still-open slot holds 17.0 and Saturday's holds 16.5
    targets = {slot.day.day: slot.target for slot in result.slots}
    assert targets[20] == 17.0
    assert targets[21] == 16.5
    # and the plan heats the 16.7 C room in Friday's tail, as it would not at 16.5
    assert result.live[0].on_minutes > 0


# The current line in 2-minute steps, stored a row every 10 minutes (ADR-0035,
# ADR-0036).


def _early(schedule: dict[str, Any] | None = None, **fields: Any) -> ForecastInputs:
    """A snapshot at 05:10 on Tuesday, from a reading of 16 C at 05:05 under the
    made-up slot unless another schedule is given."""
    fields.setdefault("room", 16.0)
    return _at(
        MORNING, TOMORROW[1], schedule=schedule or tuesday_slot_schedule(), **fields
    )


def _heated(rows: list[RoomForecastIntervalRecord]) -> dict[datetime, float]:
    return {row.starts_at: row.on_minutes for row in rows if row.on_minutes}


def test_a_slot_ending_on_an_odd_minute_heats_every_step_up_to_the_one_it_ends_in() -> (
    None
):
    # Given the slot at 19 C from 05:40 to 06:25 and a room at 16 C
    rows = _forecast(forecast_scenario.current(_early())).live

    # Then the 05:40 to 06:10 rows each heat for 10 minutes, the 06:20 row for 4
    # (the 7 C slot that starts at 06:25 takes effect from the 06:24 step), and
    # no other row at all
    day = datetime(2026, 11, 17)
    assert _heated(rows) == {
        day.replace(hour=5, minute=40): 10.0,
        day.replace(hour=5, minute=50): 10.0,
        day.replace(hour=6, minute=0): 10.0,
        day.replace(hour=6, minute=10): 10.0,
        day.replace(hour=6, minute=20): 4.0,
    }


def test_every_row_is_ten_minutes_long_and_starts_on_a_ten_minute_mark() -> None:
    rows = _forecast(forecast_scenario.current(_early())).live

    assert rows[0].starts_at == datetime(2026, 11, 17, 5, 0)
    assert all(row.ends_at - row.starts_at == timedelta(minutes=10) for row in rows)
    assert all(row.starts_at.minute % 10 == 0 for row in rows)
    # one row after another to the end of tomorrow, with no gap
    assert all(later.starts_at == earlier.ends_at for earlier, later in pairwise(rows))
    assert rows[-1].ends_at == TOMORROW[1]


def test_each_rows_kwh_and_cost_follow_its_minutes() -> None:
    # Given a 6 kW boiler and gas at 6 p per kWh
    rows = _forecast(
        forecast_scenario.current(_early(boiler_kw=6.0, unit_rate_p=6.0))
    ).live

    # Then 10 minutes is 10/60 * 6 = 1 kWh costing 1 * 6 / 100 = 0.06 pounds, and
    # 4 minutes is 0.4 kWh costing 0.024 pounds
    by_start = {row.starts_at: row for row in rows}
    full = by_start[datetime(2026, 11, 17, 5, 40)]
    last = by_start[datetime(2026, 11, 17, 6, 20)]
    assert (full.heating_kwh, full.cost_gbp) == pytest.approx((1.0, 0.06))
    assert (last.heating_kwh, last.cost_gbp) == pytest.approx((0.4, 0.024))


def test_a_room_that_reaches_the_target_part_way_through_a_slot_stops_heating() -> None:
    # Given a room at 18.8 C, close to the slot's 19 C
    rows = _forecast(forecast_scenario.current(_early(room=18.8))).live

    # Then the room, drifting 0.02 * (10 - 18.8) + 0.08 = -0.096 C an hour, is
    # about 18.744 C at 05:40 and needs (19 - 18.744 + 0.02) / 1.3 of an hour,
    # about 13 minutes, not the slot's 44: the first row heats flat out, the next
    # finishes the climb, and the room is at 19 C at 06:00
    by_start = {row.starts_at: row for row in rows}
    day = datetime(2026, 11, 17)
    assert by_start[day.replace(hour=5, minute=40)].on_minutes == 10.0
    assert by_start[day.replace(hour=5, minute=50)].on_minutes == pytest.approx(
        3.0, abs=1.0
    )
    assert by_start[day.replace(hour=6)].room_temp == pytest.approx(19.0, abs=1e-2)
    # and holding 19 C to 06:24 needs a little heating, well under the 10 minutes
    # a row could take
    assert 0 < by_start[day.replace(hour=6, minute=10)].on_minutes < 2.0


def _tuesday(*slots: tuple[int, float]) -> dict[str, Any]:
    """A 7 C week with Tuesday's slots at the given (minute of the day, target)."""
    schedule = weekly_schedule()
    schedule["tuesday"] = [
        {"start": start, "value": {"target": target}} for start, target in slots
    ]
    return schedule


def test_two_slot_changes_inside_an_hour_each_heat_for_at_most_their_own_length() -> (
    None
):
    # Given 19 C only from 05:20 to 05:50, and a cold room at 16 C
    schedule = _tuesday((0, 7.0), (5 * 60 + 20, 19.0), (5 * 60 + 50, 7.0))

    rows = _forecast(forecast_scenario.current(_early(schedule))).live

    # Then heating is flat out for the slot's 30 minutes and nothing else
    assert _heated(rows) == {
        datetime(2026, 11, 17, 5, 20): 10.0,
        datetime(2026, 11, 17, 5, 30): 10.0,
        datetime(2026, 11, 17, 5, 40): 10.0,
    }


def test_a_slot_starting_on_an_odd_minute_heats_from_the_step_before_it() -> None:
    # Given 19 C from 05:41 to 06:00 and a cold room
    schedule = _tuesday((0, 7.0), (5 * 60 + 41, 19.0), (6 * 60, 7.0))

    rows = _forecast(forecast_scenario.current(_early(schedule))).live

    # Then the 05:40 step is heated, so the 05:40 row holds 10 minutes
    assert _heated(rows)[datetime(2026, 11, 17, 5, 40)] == 10.0


def _model_with_delay(minutes: int) -> room_forecast.RoomModel:
    """The usable model fitted on 10-minute steps with nothing carried, so that
    the room changes only while heat arrives, and the given Warm-Up Delay."""
    return room_forecast.RoomModel(
        ThermalNumbers(0.02, 1.3, 0.0, 0.4, 0.08),
        step_minutes=10,
        delay_minutes=minutes,
    )


def test_with_a_delay_the_room_stays_on_its_unheated_course_until_the_heat_arrives() -> (
    None
):
    # Given a delay of 14 minutes and the slot at 19 C from 05:40 to 06:25
    rows = _forecast(
        forecast_scenario.current(_early(model=_model_with_delay(14)))
    ).live

    # Then gas is counted from 05:40 as before, but the room only cools until the
    # heat arrives at 05:54, so it is cooler at 05:50 than at 05:40 and warmer at
    # 06:00; heat asked for until 06:24 keeps arriving until 06:38, so the room is
    # warmer at 06:40 than at 06:30 and cooler again by 06:50
    heated = _heated(rows)
    assert heated[datetime(2026, 11, 17, 5, 40)] == 10.0
    assert heated[datetime(2026, 11, 17, 6, 20)] == 4.0
    room = {row.starts_at: row.room_temp for row in rows}
    day = datetime(2026, 11, 17)

    def at(hour: int, minute: int) -> float:
        return room[day.replace(hour=hour, minute=minute)]

    assert at(5, 50) < at(5, 40)
    assert at(6, 0) > at(5, 50)
    assert at(6, 40) > at(6, 30)
    assert at(6, 50) < at(6, 40)


def test_with_a_delay_the_plan_switches_on_that_much_earlier_and_is_still_warm_at_the_opening() -> (
    None
):
    # Given a room of 18 C at 05:05, a weekday window opening at 06:30 and 19 C
    # comfort, under a model with no delay and then one with 14 minutes
    def plan_with_delay(minutes: int) -> ScenarioForecast:
        inputs = _early(
            weekly_schedule(),
            room=18.0,
            comfort_target=19.0,
            model=_model_with_delay(minutes),
        )
        return _forecast(forecast_scenario.plan(inputs, PINNED_WINDOWS))

    without_delay, with_delay = plan_with_delay(0), plan_with_delay(14)

    # Then today's plan slot starts 14 minutes earlier, on a 2-minute mark, and the
    # room is at 19 C at the 06:30 opening, as before
    [(start_without, _end, _target)] = _slots_of(without_delay, TUESDAY)
    [(start_with, _end, _target)] = _slots_of(with_delay, TUESDAY)
    assert start_without - start_with == timedelta(minutes=14)
    assert start_with.minute % 2 == 0
    by_start = {row.starts_at: row for row in with_delay.live}
    assert by_start[datetime(2026, 11, 17, 6, 30)].room_temp == pytest.approx(
        19.0, abs=0.01
    )


def test_a_window_opened_two_days_ago_keeps_its_stored_start_just_after_midnight() -> (
    None
):
    # Given Friday's window runs 23:56 to 23:54 on Saturday, nearly a day, its slot
    # is stored from 23:40, and it is 00:05 on Sunday with Saturday's 23:58
    # reading, so the forecast starts in Saturday's 23:00 hour, inside that window
    friday = date(2026, 11, 20)
    windows = ComfortWindows.model_validate(
        {"friday": {"start": "23:56", "end": "23:54"}}
    )
    stored = _stored_plan_slot(
        friday, datetime(2026, 11, 20, 23, 40), datetime(2026, 11, 21, 23, 54)
    )
    inputs = snapshot(
        end=datetime(2026, 11, 24),
        reading=datetime(2026, 11, 21, 23, 58),
        now=datetime(2026, 11, 22, 0, 5),
        comfort_target=17.0,
        day_ahead_day=(datetime(2026, 11, 23), datetime(2026, 11, 24)),
        stored_plan_slots={friday: stored},
    )

    result = _forecast(forecast_scenario.plan(inputs, windows))

    # Then the plan still names Friday's window, two days before today, and keeps
    # its stored 23:40 start, which is why the snapshot holds today-2's slot
    assert _slots_of(result, friday) == [
        (datetime(2026, 11, 20, 23, 40), datetime(2026, 11, 21, 23, 54), 17.0)
    ]
