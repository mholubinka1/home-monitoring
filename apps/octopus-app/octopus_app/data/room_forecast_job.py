"""Runs the thermal model forward from the room's newest reading to the end of
tomorrow in 2-minute steps and stores the forecast every 10 minutes (ADR-0035,
ADR-0036)."""

import logging.config
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from logging import Logger, getLogger

from common import local_day
from common.weekly_schedule import WeeklySchedule
from octopus_app.common.config import ComfortWindows
from octopus_app.common.logging import APP_LOGGER_NAME, config
from octopus_app.data import forecast_inputs, heating_intervals, room_forecast
from octopus_app.data.forecast_inputs import ForecastInputs, Unusable
from octopus_app.data.model import (
    RoomForecastIntervalRecord,
    RoomForecastSlotRecord,
)
from octopus_app.data.mysql.client import MariaDBClient

logging.config.dictConfig(config)
logger: Logger = getLogger(APP_LOGGER_NAME)

LIVE = "live"
DAY_AHEAD = "day_ahead"
ONE_DAY = timedelta(days=1)
CURRENT = "current"
PLAN = "plan"
STORED_MINUTES = 10  # one row per this many minutes
STORED_SPAN = timedelta(minutes=STORED_MINUTES)


class DayAheadNotCalculated(RuntimeError):
    """A midnight attempt left scenarios without their Day-Ahead Forecast; the
    earlier (fallback) rows stay."""

    def __init__(self, day: date, scenarios: list[str]) -> None:
        super().__init__(
            f"The day-ahead forecast of {day} was not calculated at midnight for: "
            f"{', '.join(scenarios)}"
        )


class RoomForecastJob:
    def __init__(
        self,
        mariadb: MariaDBClient,
        region_code: str,
        comfort_windows: ComfortWindows | None = None,
    ) -> None:
        self._mariadb = mariadb
        self._region_code = region_code
        self._windows = comfort_windows or ComfortWindows()

    def refresh(self, now: datetime | None = None) -> None:
        """Replaces the live forecasts, current schedule and comfort plan, each on
        its own inputs: in 2-minute steps from the step containing the newest
        reading, to the end of tomorrow's local day, stored every 10 minutes."""
        now = (now or datetime.now(UTC)).astimezone(UTC)
        today = local_day.to_local_date(now)
        end = local_day.naive_utc_start_of_local_day(today + 2 * ONE_DAY)
        tomorrow = (local_day.naive_utc_start_of_local_day(today + ONE_DAY), end)
        inputs = forecast_inputs.as_at(
            self._mariadb, self._region_code, now, end, tomorrow
        )
        if isinstance(inputs, Unusable):
            logger.info(f"Room forecast: {inputs.reason}, nothing stored.")
            return
        self._store_current(inputs)
        self._store_plan(inputs)

    def refresh_day_ahead(self, now: datetime | None = None) -> bool:
        """Calculates the local day's Day-Ahead Forecast as at that day's midnight,
        writing only that day's day-ahead rows. Returns whether it attempted a
        calculation, which it does only from 00:00 to 01:00 local time and only
        while a scenario lacks its midnight rows. An attempt that leaves a scenario
        without them (the log says why) raises DayAheadNotCalculated, so the job
        records a failure and the next tick retries."""
        now = (now or datetime.now(UTC)).astimezone(UTC)
        if local_day.local_wall_time_of(now).hour != 0:
            return False
        today = local_day.to_local_date(now)
        midnight = local_day.naive_utc_start_of_local_day(today)
        end = local_day.naive_utc_start_of_local_day(today + ONE_DAY)
        missing = self._scenarios_without_midnight_rows(midnight, end)
        if not missing:
            return False
        # As at midnight: midnight bounds the reading, and the day itself is the
        # day whose day-ahead rows are stored.
        inputs = forecast_inputs.as_at(
            self._mariadb,
            self._region_code,
            midnight.replace(tzinfo=UTC),
            end,
            (midnight, end),
            computed_at=now.replace(tzinfo=None),
        )
        if isinstance(inputs, Unusable):
            logger.info(f"Room forecast: {inputs.reason}, nothing stored.")
            raise DayAheadNotCalculated(today, missing)
        if CURRENT in missing:
            self._calculate_current_day_ahead(inputs)
        if PLAN in missing:
            self._calculate_plan_day_ahead(inputs)
        still_missing = self._scenarios_without_midnight_rows(midnight, end)
        if still_missing:
            raise DayAheadNotCalculated(today, still_missing)
        return True

    def _calculate_current_day_ahead(self, inputs: ForecastInputs) -> None:
        schedule = inputs.schedule
        if not schedule.readable:
            logger.warning(
                "Room forecast: the weekly schedule is missing or unreadable, "
                "no current day-ahead forecast calculated at midnight."
            )
            return
        planned = _programmed(inputs, schedule)
        self._store_day_ahead(
            CURRENT, inputs, self._interval_rows(CURRENT, inputs, planned)
        )

    def _calculate_plan_day_ahead(self, inputs: ForecastInputs) -> None:
        target = inputs.comfort_target
        if target is None:
            logger.info(
                "Room forecast: no comfort temperature, no plan day-ahead "
                "forecast calculated at midnight."
            )
            return
        planned = self._comfort_planned(inputs, target)
        self._store_day_ahead(PLAN, inputs, self._interval_rows(PLAN, inputs, planned))

    def _comfort_planned(
        self, inputs: ForecastInputs, target: room_forecast.Target
    ) -> list[room_forecast.PlannedStep]:
        """The room following the Comfort Plan."""
        return room_forecast.comfort_plan(
            inputs.model, inputs.start, inputs.weather, target, self._windows
        )

    def _scenarios_without_midnight_rows(
        self, midnight: datetime, end: datetime
    ) -> list[str]:
        """The scenarios with no day-ahead rows for [midnight, end) calculated at
        or after midnight."""
        missing = []
        for scenario in (CURRENT, PLAN):
            done = self._mariadb.read_day_ahead_computed_at(scenario, midnight, end)
            if done is None or done < midnight:
                missing.append(scenario)
        return missing

    def _store_current(self, inputs: ForecastInputs) -> None:
        schedule = inputs.schedule
        held = inputs.hold
        if not schedule.readable:
            # Not read as "no heating": a wrong line is worse than none.
            logger.warning(
                "Room forecast: the weekly schedule is missing or unreadable, "
                "no current-schedule forecast stored."
            )
            # Nor is the earlier line left drawn as today's.
            self._mariadb.replace_room_forecast(LIVE, CURRENT, [])
            self._mariadb.replace_room_forecast_slots(CURRENT, [])
            return
        self._store_slots(schedule, local_day.to_local_date(inputs.now), inputs.now)

        programmed = _programmed(inputs, schedule)
        # A hold shapes the live line only: the Day-Ahead Forecast always follows
        # the schedule as programmed (ADR-0044).
        if held is None:
            self._store(CURRENT, inputs, programmed)
        else:
            hold = held
            held_forecast = room_forecast.hold_forecast(
                inputs.model, inputs.start, inputs.weather, lambda _: hold
            )
            self._store(CURRENT, inputs, held_forecast, programmed)

    def _store_slots(
        self, schedule: WeeklySchedule, today: date, now: datetime
    ) -> None:
        """Today's and tomorrow's current slots, whatever the thermostat's mode."""
        naive_now = now.replace(tzinfo=None)
        rows: list[RoomForecastSlotRecord] = []
        for day in (today, today + ONE_DAY):
            rows.extend(
                RoomForecastSlotRecord(
                    day,
                    CURRENT,
                    position,
                    slot.starts_at,
                    slot.ends_at,
                    slot.target,
                    naive_now,
                )
                for position, slot in enumerate(schedule.day_slots(day))
            )
        self._mariadb.replace_room_forecast_slots(CURRENT, rows)

    def _store_plan(self, inputs: ForecastInputs) -> None:
        target = inputs.comfort_target
        if target is None:
            logger.info("Room forecast: no comfort temperature, no plan stored.")
            self._mariadb.replace_room_forecast(LIVE, PLAN, [])
            self._mariadb.replace_room_forecast_slots(PLAN, [])
            return
        self._store_plan_slots(inputs, target)
        self._store(PLAN, inputs, self._comfort_planned(inputs, target))

    def _store_plan_slots(
        self, inputs: ForecastInputs, target: room_forecast.Target
    ) -> None:
        """The plan's slot of each local day, its start kept once it has passed."""
        naive_now = inputs.now.replace(tzinfo=None)
        rows: list[RoomForecastSlotRecord] = []
        # Each slot belongs to the day its window opened on.
        for day, slot in room_forecast.plan_slots(
            inputs.model, inputs.start, inputs.weather, target, self._windows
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
                    day,
                    PLAN,
                    0,
                    starts_at,
                    ends_at,
                    slot.target,
                    naive_now,
                )
            )
        # A day's window that has closed is no longer held, so it has no new slot:
        # the stored one stays until the local day rolls over.
        today = local_day.to_local_date(inputs.now)
        computed = {row.day for row in rows}
        for day in (today - ONE_DAY, today, today + ONE_DAY):
            if day not in computed and day in inputs.stored_plan_slots:
                rows.append(inputs.stored_plan_slots[day])
        self._mariadb.replace_room_forecast_slots(PLAN, rows)

    def _store(
        self,
        scenario: str,
        inputs: ForecastInputs,
        planned: list[room_forecast.PlannedStep],
        day_ahead_planned: list[room_forecast.PlannedStep] | None = None,
    ) -> None:
        rows = self._interval_rows(scenario, inputs, planned)
        self._mariadb.replace_room_forecast(LIVE, scenario, rows)
        logger.info(f"Room forecast: stored {len(rows)} {scenario} row(s).")
        if day_ahead_planned is not None:
            rows = self._interval_rows(scenario, inputs, day_ahead_planned)
        self._store_day_ahead(scenario, inputs, rows)

    def _store_day_ahead(
        self,
        scenario: str,
        inputs: ForecastInputs,
        rows: list[RoomForecastIntervalRecord],
    ) -> None:
        # The day's rows are the Day-Ahead Forecast (ADR-0044): the hourly runs
        # rewrite them as a fallback until the day's own midnight calculation has
        # stored them, and no run replaces them after that. A run that does not
        # cover every minute of the day (a weather gap) leaves the earlier rows,
        # so a frozen day is never shortened.
        day_start, day_end = inputs.day_ahead_day
        day = local_day.local_wall_time_of(day_start).date()
        done = self._mariadb.read_day_ahead_computed_at(scenario, day_start, day_end)
        if done is not None and done >= day_start:
            logger.info(
                f"Room forecast: {scenario} day-ahead rows of {day} were "
                "calculated at midnight, left as they were."
            )
            return
        day_rows = [
            replace(row, kind=DAY_AHEAD)
            for row in rows
            if day_start <= row.starts_at < day_end
        ]
        covered = sum((row.ends_at - row.starts_at for row in day_rows), timedelta())
        if covered < day_end - day_start:
            logger.info(
                f"Room forecast: {scenario} does not cover all of {day}, "
                "day-ahead rows left as they were."
            )
            return
        self._mariadb.replace_room_forecast(
            DAY_AHEAD, scenario, day_rows, day_start, day_end
        )

    def _interval_rows(
        self,
        scenario: str,
        inputs: ForecastInputs,
        planned: list[room_forecast.PlannedStep],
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


def _programmed(
    inputs: ForecastInputs, schedule: WeeklySchedule
) -> list[room_forecast.PlannedStep]:
    """The room following the Hive schedule as programmed, never a hold."""
    return room_forecast.hold_forecast(
        inputs.model,
        inputs.start,
        inputs.weather,
        lambda local: room_forecast.schedule_target_at_step(schedule, local),
    )


def _stored_start_of(moment: datetime) -> datetime:
    """The start of the 10-minute row holding a moment (naive UTC)."""
    return moment.replace(
        minute=moment.minute // STORED_MINUTES * STORED_MINUTES,
        second=0,
        microsecond=0,
    )
