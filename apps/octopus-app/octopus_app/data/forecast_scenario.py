"""Forecast Scenarios: from one Forecast Inputs snapshot, each scenario's live
line, Day-Ahead Forecast and slots, or why it is skipped."""

from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from common import local_day
from octopus_app.common.config import ComfortWindows
from octopus_app.data import heating_intervals, room_forecast
from octopus_app.data.forecast_inputs import ForecastInputs
from octopus_app.data.model import RoomForecastIntervalRecord, RoomForecastSlotRecord

LIVE = "live"
DAY_AHEAD = "day_ahead"
CURRENT = "current"
PLAN = "plan"
ONE_DAY = timedelta(days=1)
STORED_MINUTES = 10  # one row per this many minutes
STORED_SPAN = timedelta(minutes=STORED_MINUTES)


@dataclass(frozen=True)
class ScenarioForecast:
    """A scenario's live line, its Day-Ahead Forecast rows (None when they do not
    cover the whole day) and its slots."""

    live: list[RoomForecastIntervalRecord]
    day_ahead: list[RoomForecastIntervalRecord] | None
    slots: list[RoomForecastSlotRecord]


@dataclass(frozen=True)
class Skipped:
    """Why a scenario has no forecast; warning when that is worth a warning."""

    reason: str
    warning: bool = False


def current(inputs: ForecastInputs) -> ScenarioForecast | Skipped:
    """The room following the Hive schedule as programmed; the live line follows
    a hold instead when the thermostat has one (ADR-0044: the Day-Ahead Forecast
    never does)."""
    schedule = inputs.schedule
    if not schedule.readable:
        # Not read as "no heating": a wrong line is worse than none.
        return Skipped("the weekly schedule is missing or unreadable", warning=True)
    programmed = room_forecast.hold_forecast(
        inputs.model,
        inputs.start,
        inputs.weather,
        lambda local: room_forecast.schedule_target_at_step(schedule, local),
    )
    planned = programmed
    if inputs.hold is not None:
        hold = inputs.hold
        planned = room_forecast.hold_forecast(
            inputs.model, inputs.start, inputs.weather, lambda _: hold
        )
    today = local_day.to_local_date(inputs.now)
    naive_now = inputs.now.replace(tzinfo=None)
    slots = [
        RoomForecastSlotRecord(
            day, CURRENT, position, slot.starts_at, slot.ends_at, slot.target, naive_now
        )
        for day in (today, today + ONE_DAY)
        for position, slot in enumerate(schedule.day_slots(day))
    ]
    programmed_rows = _interval_rows(CURRENT, inputs, programmed)
    live_rows = (
        programmed_rows
        if planned is programmed
        else _interval_rows(CURRENT, inputs, planned)
    )
    return ScenarioForecast(live_rows, _day_ahead_rows(inputs, programmed_rows), slots)


def plan(inputs: ForecastInputs, windows: ComfortWindows) -> ScenarioForecast | Skipped:
    """The room following the Comfort Plan."""
    target = inputs.comfort_target
    if target is None:
        return Skipped("no comfort temperature")
    planned = room_forecast.comfort_plan(
        inputs.model, inputs.start, inputs.weather, target, windows
    )
    rows = _interval_rows(PLAN, inputs, planned)
    return ScenarioForecast(
        rows, _day_ahead_rows(inputs, rows), _plan_slots(inputs, target, windows)
    )


def _plan_slots(
    inputs: ForecastInputs, target: room_forecast.Target, windows: ComfortWindows
) -> list[RoomForecastSlotRecord]:
    """The plan's slot of each local day, its start kept once it has passed."""
    naive_now = inputs.now.replace(tzinfo=None)
    rows: list[RoomForecastSlotRecord] = []
    # Each slot belongs to the day its window opened on.
    for day, slot in room_forecast.plan_slots(
        inputs.model, inputs.start, inputs.weather, target, windows
    ):
        starts_at, ends_at = local_day.naive_utc_span_of(slot.start, slot.end)
        if ends_at <= starts_at:
            continue
        # One plan slot a day, so at most one is stored.
        stored = inputs.stored_plan_slots.get(day)
        if stored is not None and stored.starts_at <= naive_now:
            starts_at = stored.starts_at
        rows.append(
            RoomForecastSlotRecord(
                day, PLAN, 0, starts_at, ends_at, slot.target, naive_now
            )
        )
    # A day's window that has closed is no longer held, so it has no new slot:
    # the stored one stays until the local day rolls over.
    today = local_day.to_local_date(inputs.now)
    computed = {row.day for row in rows}
    for day in (today - ONE_DAY, today, today + ONE_DAY):
        if day not in computed and day in inputs.stored_plan_slots:
            rows.append(inputs.stored_plan_slots[day])
    return rows


def _day_ahead_rows(
    inputs: ForecastInputs, rows: list[RoomForecastIntervalRecord]
) -> list[RoomForecastIntervalRecord] | None:
    """The rows of the day-ahead day as day-ahead rows, or None when they do not
    cover every minute of it (a weather gap)."""
    day_start, day_end = inputs.day_ahead_day
    day_rows = [
        replace(row, kind=DAY_AHEAD)
        for row in rows
        if day_start <= row.starts_at < day_end
    ]
    covered = sum((row.ends_at - row.starts_at for row in day_rows), timedelta())
    return day_rows if covered >= day_end - day_start else None


def _interval_rows(
    scenario: str, inputs: ForecastInputs, planned: list[room_forecast.PlannedStep]
) -> list[RoomForecastIntervalRecord]:
    """One row per 10 minutes: the room at its start (the first row holds the
    reading), the minutes demanded over its steps, and the gas they cost at
    the rate in force at its start."""
    by_start: dict[datetime, list[room_forecast.PlannedStep]] = {}
    for step in planned:
        at = inputs.hours[0] + timedelta(minutes=step.offset_minutes)
        by_start.setdefault(_stored_start_of(at), []).append(step)
    rows: list[RoomForecastIntervalRecord] = []
    for starts_at, steps in by_start.items():
        on_minutes = round(sum(step.demand_minutes for step in steps), 1)
        kwh, cost = heating_intervals.estimated_cost(
            on_minutes,
            0,
            inputs.unit_rates.at(starts_at.replace(minute=0)),
            heating_intervals.BoilerPower(inputs.boiler_kw, inputs.boiler_kw),
        )
        rows.append(
            RoomForecastIntervalRecord(
                kind=LIVE,
                scenario=scenario,
                starts_at=starts_at,
                ends_at=starts_at + STORED_SPAN,
                room_temp=steps[0].room,
                on_minutes=on_minutes,
                heating_kwh=kwh,
                cost_gbp=cost,
                computed_at=inputs.computed_at,
            )
        )
    return rows


def _stored_start_of(moment: datetime) -> datetime:
    """The start of the 10-minute row holding a moment (naive UTC)."""
    return moment.replace(
        minute=moment.minute // STORED_MINUTES * STORED_MINUTES,
        second=0,
        microsecond=0,
    )
