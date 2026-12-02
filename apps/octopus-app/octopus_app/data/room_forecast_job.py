"""Runs the thermal model forward from the room's newest reading to the end of
tomorrow in 2-minute steps and stores the forecast every 10 minutes (ADR-0035,
ADR-0036)."""

import logging.config
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from logging import Logger, getLogger

from common import local_day
from octopus_app.common.config import ComfortWindows
from octopus_app.common.logging import APP_LOGGER_NAME, config
from octopus_app.data import comfort, heating_intervals, room_forecast
from octopus_app.data.model import (
    HourlyWeather,
    RoomForecastIntervalRecord,
    RoomForecastSlotRecord,
    ThermalModelRecord,
)
from octopus_app.data.mysql.client import MariaDBClient
from octopus_app.data.room_forecast import STEP, STEP_MINUTES
from octopus_app.data.thermal import (
    MINUTES_PER_HOUR,
    ONE_HOUR,
    WATTS_PER_KILOWATT,
    ThermalNumbers,
)

logging.config.dictConfig(config)
logger: Logger = getLogger(APP_LOGGER_NAME)

LIVE = "live"
DAY_AHEAD = "day_ahead"
ONE_DAY = timedelta(days=1)
CURRENT = "current"
PLAN = "plan"
OFF_MODE = "OFF"
MANUAL_MODE = "MANUAL"
MAX_READING_AGE = timedelta(minutes=30)
STORED_MINUTES = 10  # one row per this many minutes
STORED_SPAN = timedelta(minutes=STORED_MINUTES)


_Status = tuple[datetime, float | None, str | None, float | None, bool | None]


class DayAheadNotCalculated(RuntimeError):
    """A midnight attempt left scenarios without their Day-Ahead Forecast; the
    earlier (fallback) rows stay."""

    def __init__(self, day: date, scenarios: list[str]) -> None:
        super().__init__(
            f"The day-ahead forecast of {day} was not calculated at midnight for: "
            f"{', '.join(scenarios)}"
        )


class _UnitRates:
    """The gas unit rate by hour start, each hour read once for a whole run."""

    def __init__(self, read: Callable[[datetime], float | None]) -> None:
        self._read = read
        self._rates: dict[datetime, float | None] = {}

    def at(self, hour: datetime) -> float | None:
        if hour not in self._rates:
            self._rates[hour] = self._read(hour)
        return self._rates[hour]


@dataclass(frozen=True)
class _Inputs:  # pylint: disable=too-many-instance-attributes
    """What both forecasts start from."""

    model: room_forecast.RoomModel
    start: room_forecast.Start
    hours: list[datetime]  # naive UTC starts, to the first weather gap
    weather: list[room_forecast.ForecastHour]  # the same hours, local starts
    boiler_kw: float
    now: datetime
    # [start, end) of the local day whose day-ahead rows the run stores (tomorrow
    # for the hourly run, today at midnight), naive UTC
    day_ahead_day: tuple[datetime, datetime]
    unit_rates: _UnitRates  # shared by both forecasts of the run
    computed_at: datetime  # naive UTC stamped on every row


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
        end = _naive_utc_start_of(today + 2 * ONE_DAY)
        tomorrow = (_naive_utc_start_of(today + ONE_DAY), end)
        built = self._inputs(now, end, tomorrow)
        if built is None:
            return
        inputs, status = built
        self._store_current(inputs, _held_target(status[2], status[3], status[4]))
        self._store_plan(inputs, today)

    def refresh_day_ahead(self, now: datetime | None = None) -> bool:
        """Calculates the local day's Day-Ahead Forecast as at that day's midnight,
        writing only that day's day-ahead rows. Returns whether it attempted a
        calculation, which it does only from 00:00 to 01:00 local time and only
        while a scenario lacks its midnight rows. An attempt that leaves a scenario
        without them (the log says why) raises DayAheadNotCalculated, so the job
        records a failure and the next tick retries."""
        now = (now or datetime.now(UTC)).astimezone(UTC)
        if _local(now.replace(tzinfo=None)).hour != 0:
            return False
        today = local_day.to_local_date(now)
        midnight = _naive_utc_start_of(today)
        end = _naive_utc_start_of(today + ONE_DAY)
        missing = self._scenarios_without_midnight_rows(midnight, end)
        if not missing:
            return False
        # As at midnight: midnight bounds the reading, and the day itself is the
        # day whose day-ahead rows are stored.
        built = self._inputs(
            midnight.replace(tzinfo=UTC),
            end,
            (midnight, end),
            computed_at=now.replace(tzinfo=None),
        )
        if built is None:
            raise DayAheadNotCalculated(today, missing)
        inputs, _ = built
        if CURRENT in missing:
            self._calculate_current_day_ahead(inputs)
        if PLAN in missing:
            self._calculate_plan_day_ahead(inputs, today)
        still_missing = self._scenarios_without_midnight_rows(midnight, end)
        if still_missing:
            raise DayAheadNotCalculated(today, still_missing)
        return True

    def _calculate_current_day_ahead(self, inputs: _Inputs) -> None:
        schedule = room_forecast.parse_schedule(
            self._mariadb.read_latest_heating_schedule()
        )
        if schedule is None:
            logger.warning(
                "Room forecast: the weekly schedule is missing or unreadable, "
                "no current day-ahead forecast calculated at midnight."
            )
            return
        planned = _programmed(inputs, schedule)
        self._store_day_ahead(
            CURRENT, inputs, self._interval_rows(CURRENT, inputs, planned)
        )

    def _calculate_plan_day_ahead(self, inputs: _Inputs, today: date) -> None:
        target = self._plan_target(today)
        if target is None:
            logger.info(
                "Room forecast: no comfort temperature, no plan day-ahead "
                "forecast calculated at midnight."
            )
            return
        planned = self._comfort_planned(inputs, target)
        self._store_day_ahead(PLAN, inputs, self._interval_rows(PLAN, inputs, planned))

    def _comfort_planned(
        self, inputs: _Inputs, target: room_forecast.Target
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

    def _inputs(
        self,
        now: datetime,
        end: datetime,
        day_ahead_day: tuple[datetime, datetime],
        computed_at: datetime | None = None,
    ) -> tuple[_Inputs, _Status] | None:
        """What both forecasts start from, with the newest reading at or before
        now, or None (logged) when one is missing."""
        stored = self._mariadb.read_latest_thermal_model()
        status = self._mariadb.read_latest_heating_status(now)
        model = None if stored is None else _room_model_of(stored.model)
        if model is None:
            logger.info("Room forecast: no usable thermal model, nothing stored.")
            return None
        if status is None or status[1] is None:
            logger.info("Room forecast: no thermostat reading, nothing stored.")
            return None
        if now.replace(tzinfo=None) - status[0] > MAX_READING_AGE:
            logger.info("Room forecast: the newest reading is stale, nothing stored.")
            return None
        first = status[0].replace(minute=0, second=0, microsecond=0)
        weather = self._mariadb.read_hourly_weather_forecast(first, end)
        hours = _hours_with_weather(weather, first, end)
        if not hours:
            # Keep the earlier rows, not replace them with none.
            logger.info("Room forecast: no weather for the first hour, nothing stored.")
            return None
        inputs = _Inputs(
            model,
            room_forecast.Start(
                status[1], _local(status[0]), self._recorded_demand(model, status[0])
            ),
            hours,
            [
                room_forecast.ForecastHour(
                    _local(hour),
                    weather[hour].temp,
                    weather[hour + ONE_HOUR].temp,
                    (weather[hour + ONE_HOUR].radiation or 0.0) / WATTS_PER_KILOWATT,
                )
                for hour in hours
            ],
            self._boiler_kw(now),
            now,
            day_ahead_day,
            _UnitRates(
                lambda hour: self._mariadb.read_gas_unit_rate(self._region_code, hour)
            ),
            computed_at or now.replace(tzinfo=None),
        )
        return inputs, status

    def _store_current(self, inputs: _Inputs, held: float | None) -> None:
        schedule = room_forecast.parse_schedule(
            self._mariadb.read_latest_heating_schedule()
        )
        if schedule is None:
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
        self, schedule: room_forecast.Schedule, today: date, now: datetime
    ) -> None:
        """Today's and tomorrow's current slots, whatever the thermostat's mode."""
        naive_now = now.replace(tzinfo=None)
        rows: list[RoomForecastSlotRecord] = []
        for day in (today, today + ONE_DAY):
            # A slot inside a clock change's skipped hour can have no length: dropped.
            instants = [
                (slot, *_instants_of(slot))
                for slot in room_forecast.schedule_slots(schedule, day)
            ]
            kept = [item for item in instants if item[2] > item[1]]
            # and the slot before it ends where the next begins, not after it.
            rows.extend(
                RoomForecastSlotRecord(
                    day,
                    CURRENT,
                    position,
                    starts,
                    (
                        min(ends, kept[position + 1][1])
                        if position + 1 < len(kept)
                        else ends
                    ),
                    slot.target,
                    naive_now,
                )
                for position, (slot, starts, ends) in enumerate(kept)
            )
        self._mariadb.replace_room_forecast_slots(CURRENT, rows)

    def _store_plan(self, inputs: _Inputs, today: date) -> None:
        target = self._plan_target(today)
        if target is None:
            logger.info("Room forecast: no comfort temperature, no plan stored.")
            self._mariadb.replace_room_forecast(LIVE, PLAN, [])
            self._mariadb.replace_room_forecast_slots(PLAN, [])
            return
        self._store_plan_slots(inputs, target)
        self._store(PLAN, inputs, self._comfort_planned(inputs, target))

    def _plan_target(self, today: date) -> room_forecast.Target | None:
        """The comfort plan's target by window-opening day, or None when there is
        no comfort temperature."""
        # The newest comfort temperature up to today's; tomorrow has no row yet, so
        # it serves both days.
        previous = self._mariadb.read_previous_comfort_day(today + timedelta(days=1))
        if previous is None:
            return None
        current = comfort.value_in_force_at_end(previous)
        # On a new install with no row before today, today's row stands in.
        yesterday = self._mariadb.read_previous_comfort_day(today) or previous

        def target(opening_day: date) -> float:
            # A window still open after midnight keeps the value of the day it
            # opened on.
            if opening_day < today:
                return comfort.value_in_force_at_end(yesterday)
            return current

        return target

    def _store_plan_slots(self, inputs: _Inputs, target: room_forecast.Target) -> None:
        """The plan's slot of each local day, its start kept once it has passed."""
        naive_now = inputs.now.replace(tzinfo=None)
        rows: list[RoomForecastSlotRecord] = []
        # Each slot belongs to the day its window opened on.
        for day, slot in room_forecast.plan_slots(
            inputs.model, inputs.start, inputs.weather, target, self._windows
        ):
            starts_at, ends_at = _instants_of(slot)
            if ends_at <= starts_at:
                continue
            # One plan slot a day, so at most one is stored.
            stored = next(iter(self._mariadb.read_room_forecast_slots(PLAN, day)), None)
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
            if day not in computed:
                rows.extend(self._mariadb.read_room_forecast_slots(PLAN, day)[:1])
        self._mariadb.replace_room_forecast_slots(PLAN, rows)

    def _store(
        self,
        scenario: str,
        inputs: _Inputs,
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
        inputs: _Inputs,
        rows: list[RoomForecastIntervalRecord],
    ) -> None:
        # The day's rows are the Day-Ahead Forecast (ADR-0044): the hourly runs
        # rewrite them as a fallback until the day's own midnight calculation has
        # stored them, and no run replaces them after that. A run that does not
        # cover every minute of the day (a weather gap) leaves the earlier rows,
        # so a frozen day is never shortened.
        day_start, day_end = inputs.day_ahead_day
        day = _local(day_start).date()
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
        inputs: _Inputs,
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

    def _boiler_kw(self, now: datetime) -> float:
        """The boiler kW learned from the measured half-hours of the 28 days before
        now."""
        end = heating_intervals.interval_start_of(now.replace(tzinfo=None))
        earlier = self._mariadb.read_heating_intervals(
            end - timedelta(days=heating_intervals.BASELINE_DAYS), end
        )
        return heating_intervals.learned_boiler_kw(
            (row.on_minutes, row.heating_kwh or 0.0)
            for row in earlier
            if row.source == heating_intervals.MEASURED
        )

    def _recorded_demand(
        self, model: room_forecast.RoomModel, reading: datetime
    ) -> list[float]:
        """The minutes the thermostat demanded in each 2-minute step before the
        step containing the reading, over the delay plus the model's step, oldest
        first: the heat that has not finished arriving by the reading."""
        first_step = reading.replace(
            minute=reading.minute // STEP_MINUTES * STEP_MINUTES,
            second=0,
            microsecond=0,
        )
        count = (model.delay_minutes + model.step_minutes) // STEP_MINUTES
        begin = first_step - count * STEP
        on_steps = {
            (polled_at - begin) // STEP
            for polled_at, state, boost in self._mariadb.read_heating_polls(
                begin, first_step
            )
            if heating_intervals.poll_is_on(state, boost)
        }
        return [
            float(STEP_MINUTES) if index in on_steps else 0.0 for index in range(count)
        ]


def _programmed(
    inputs: _Inputs, schedule: room_forecast.Schedule
) -> list[room_forecast.PlannedStep]:
    """The room following the Hive schedule as programmed, never a hold."""
    return room_forecast.hold_forecast(
        inputs.model,
        inputs.start,
        inputs.weather,
        lambda local: room_forecast.schedule_target_at_step(schedule, local),
    )


def _held_target(
    mode: str | None, target: float | None, boost_active: bool | None
) -> float | None:
    """The target the thermostat holds for the whole horizon, or None when it
    follows the Hive schedule. OFF will not heat; MANUAL with no boost running
    (the Away Override, or set by hand) holds its stored target."""
    if mode == OFF_MODE:
        return room_forecast.NO_TARGET
    if mode == MANUAL_MODE and not boost_active:
        return target
    return None


def _hours_with_weather(
    weather: dict[datetime, HourlyWeather], first: datetime, end: datetime
) -> list[datetime]:
    """The hours from first to end with weather, up to the first gap. An hour
    needs its own stamp for the temperature and the next one for the radiation."""
    hours = []
    hour = first
    while hour < end and hour in weather and hour + ONE_HOUR in weather:
        hours.append(hour)
        hour += ONE_HOUR
    return hours


def _stored_start_of(moment: datetime) -> datetime:
    """The start of the 10-minute row holding a moment (naive UTC)."""
    return moment.replace(
        minute=moment.minute // STORED_MINUTES * STORED_MINUTES,
        second=0,
        microsecond=0,
    )


def _naive_utc_start_of(day: date) -> datetime:
    """Midnight starting the local day, as naive UTC."""
    return local_day.start_of_local_day(day).astimezone(UTC).replace(tzinfo=None)


def _instants_of(slot: room_forecast.Slot) -> tuple[datetime, datetime]:
    """A slot's naive local start and end as naive UTC, the end never before the
    start (a boundary inside a clock change's skipped hour maps to an earlier
    instant)."""
    starts = local_day.naive_utc_of(slot.start)
    return starts, max(starts, local_day.naive_utc_of(slot.end))


def _local(moment: datetime) -> datetime:
    """A naive UTC moment as naive local wall-clock time."""
    return (
        moment.replace(tzinfo=UTC)
        .astimezone(local_day.get_local_timezone())
        .replace(tzinfo=None)
    )


def _room_model_of(record: ThermalModelRecord) -> room_forecast.RoomModel | None:
    """The model as the forecast uses it, or None when it is unusable."""
    numbers = [
        record.loss_per_degree,
        record.heating_gain,
        record.carried_gain,
        record.sun_gain,
        record.constant_gain,
    ]
    if not record.usable or any(number is None for number in numbers):
        return None
    return room_forecast.RoomModel(
        ThermalNumbers(*numbers),  # type: ignore[arg-type]
        step_minutes=(
            MINUTES_PER_HOUR if record.step_minutes is None else record.step_minutes
        ),
        delay_minutes=(
            0 if record.warm_up_delay_minutes is None else record.warm_up_delay_minutes
        ),
    )
