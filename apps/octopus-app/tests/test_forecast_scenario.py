"""Forecast Scenarios: from one Forecast Inputs snapshot, each scenario's live
line, Day-Ahead Forecast and slots, or why it is skipped. No database.

London is on GMT in November, so local time is UTC."""

from dataclasses import replace
from datetime import date, datetime, timedelta
from typing import Any

from common.weekly_schedule import WeeklySchedule
from octopus_app.data import forecast_scenario, room_forecast
from octopus_app.data.forecast_inputs import ForecastInputs, UnitRates
from octopus_app.data.forecast_scenario import ScenarioForecast, Skipped
from octopus_app.data.model import RoomForecastIntervalRecord
from octopus_app.data.thermal import ThermalNumbers

from .room_forecast_fixtures import weekly_schedule

# A Tuesday, 14:05: the reading; rows run from 14:00 to the end of tomorrow.
NOW = datetime(2026, 11, 17, 14, 10)
READING = datetime(2026, 11, 17, 14, 5)
FIRST_HOUR = datetime(2026, 11, 17, 14)
TOMORROW = (datetime(2026, 11, 18), datetime(2026, 11, 19))
UNIT_RATE_P = 7.5


def _hours(first: datetime, end: datetime) -> list[datetime]:
    hours = []
    while first < end:
        hours.append(first)
        first += timedelta(hours=1)
    return hours


def snapshot(
    schedule: dict[str, Any] | None = None, end: datetime = TOMORROW[1], **fields: Any
) -> ForecastInputs:
    """A room of 18 C at 14:05, steady 10 C outdoors with no sun until `end`,
    the given Hive schedule (7 C all week by default), no hold and no comfort
    temperature; `fields` overrides any other field."""
    hours = _hours(FIRST_HOUR, end)
    inputs = ForecastInputs(
        model=room_forecast.RoomModel(
            ThermalNumbers(0.02, 1.3, 0.3, 0.4, 0.08), step_minutes=2, delay_minutes=8
        ),
        start=room_forecast.Start(18.0, READING),
        hours=hours,
        weather=[room_forecast.ForecastHour(hour, 10.0, 10.0, 0.0) for hour in hours],
        boiler_kw=10.0,
        now=NOW.replace(tzinfo=None),
        day_ahead_day=TOMORROW,
        unit_rates=UnitRates(lambda _hour: UNIT_RATE_P),
        computed_at=NOW,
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
