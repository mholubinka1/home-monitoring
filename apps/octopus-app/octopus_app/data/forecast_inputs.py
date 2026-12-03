"""Forecast Inputs: everything a Room Forecast starts from, read once as at one
instant, or the reason it cannot start."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from common import local_day
from common.weekly_schedule import WeeklySchedule
from octopus_app.data import comfort, heating_intervals, room_forecast
from octopus_app.data.model import (
    HourlyWeather,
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
from octopus_app.data.thermostat_poll import ThermostatPoll

MAX_READING_AGE = timedelta(minutes=30)
OFF_MODE = "OFF"
MANUAL_MODE = "MANUAL"
PLAN = "plan"  # the Plan scenario, as stored


class UnitRates:
    """The gas unit rate by hour start, each hour read once for a whole run."""

    def __init__(self, read: Callable[[datetime], float | None]) -> None:
        self._read = read
        self._rates: dict[datetime, float | None] = {}

    def at(self, hour: datetime) -> float | None:
        if hour not in self._rates:
            self._rates[hour] = self._read(hour)
        return self._rates[hour]


@dataclass(frozen=True)
class ForecastInputs:  # pylint: disable=too-many-instance-attributes
    """What both forecasts start from."""

    model: room_forecast.RoomModel
    start: room_forecast.Start
    hours: list[datetime]  # naive UTC starts, to the first weather gap
    weather: list[room_forecast.ForecastHour]  # the same hours, local starts
    boiler_kw: float
    now: datetime
    # [start, end) of the local day whose day-ahead rows the run stores, naive UTC
    day_ahead_day: tuple[datetime, datetime]
    unit_rates: UnitRates  # shared by both forecasts of the run
    computed_at: datetime  # naive UTC stamped on every row
    schedule: WeeklySchedule  # may be unreadable
    # the stored plan slot of each local day from two days ago to tomorrow that has
    # one
    stored_plan_slots: dict[date, RoomForecastSlotRecord]
    # the target the thermostat holds for the whole horizon, None when it follows
    # the Hive schedule
    hold: float | None
    # the comfort plan's target by window-opening day, None without a comfort
    # temperature
    comfort_target: room_forecast.Target | None


@dataclass(frozen=True)
class Unusable:
    """Why the forecast cannot start."""

    reason: str


def as_at(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    mariadb: MariaDBClient,
    region_code: str,
    now: datetime,
    end: datetime,
    day_ahead_day: tuple[datetime, datetime],
    computed_at: datetime | None = None,
) -> ForecastInputs | Unusable:
    """What both forecasts start from, with the newest reading at or before now,
    or why one is missing."""
    stored = mariadb.read_latest_thermal_model()
    poll = mariadb.read_latest_thermostat_poll(now)
    today = local_day.to_local_date(now)
    model = None if stored is None else _room_model_of(stored.model)
    if model is None:
        return Unusable("no usable thermal model")
    if poll is None or poll.current_temp is None:
        return Unusable("no thermostat reading")
    if now.replace(tzinfo=None) - poll.polled_at > MAX_READING_AGE:
        return Unusable("the newest reading is stale")
    first = poll.polled_at.replace(minute=0, second=0, microsecond=0)
    weather = mariadb.read_hourly_weather_forecast(first, end)
    hours = _hours_with_weather(weather, first, end)
    if not hours:
        return Unusable("no weather for the first hour")
    return ForecastInputs(
        model,
        room_forecast.Start(
            poll.current_temp,
            local_day.local_wall_time_of(poll.polled_at),
            _recorded_demand(mariadb, model, poll.polled_at),
        ),
        hours,
        [
            room_forecast.ForecastHour(
                local_day.local_wall_time_of(hour),
                weather[hour].temp,
                weather[hour + ONE_HOUR].temp,
                (weather[hour + ONE_HOUR].radiation or 0.0) / WATTS_PER_KILOWATT,
            )
            for hour in hours
        ],
        _boiler_kw(mariadb, now),
        now,
        day_ahead_day,
        UnitRates(lambda hour: mariadb.read_gas_unit_rate(region_code, hour)),
        computed_at or now.replace(tzinfo=None),
        WeeklySchedule(mariadb.read_latest_heating_schedule()),
        _stored_plan_slots(mariadb, today),
        _held_target(poll),
        _comfort_target(mariadb, today),
    )


def _stored_plan_slots(
    mariadb: MariaDBClient, today: date
) -> dict[date, RoomForecastSlotRecord]:
    """The first stored plan slot of each local day from two days ago to
    tomorrow, days with none omitted."""
    slots = {}
    for offset in range(-2, 2):
        day = today + timedelta(days=offset)
        stored = mariadb.read_room_forecast_slots(PLAN, day)
        if stored:
            slots[day] = stored[0]
    return slots


def _comfort_target(mariadb: MariaDBClient, today: date) -> room_forecast.Target | None:
    """The comfort plan's target by window-opening day, or None when there is
    no comfort temperature."""
    # The newest comfort temperature up to today's; tomorrow has no row yet, so
    # it serves both days.
    previous = mariadb.read_previous_comfort_day(today + timedelta(days=1))
    if previous is None:
        return None
    current = comfort.value_in_force_at_end(previous)
    # On a new install with no row before today, today's row stands in.
    yesterday = mariadb.read_previous_comfort_day(today) or previous

    def target(opening_day: date) -> float:
        # A window still open after midnight keeps the value of the day it
        # opened on.
        if opening_day < today:
            return comfort.value_in_force_at_end(yesterday)
        return current

    return target


def _held_target(poll: ThermostatPoll) -> float | None:
    """The target the thermostat holds for the whole horizon, or None when it
    follows the Hive schedule. OFF will not heat; MANUAL with no boost running
    (the Away Override, or set by hand) holds its stored target."""
    if poll.mode == OFF_MODE:
        return room_forecast.NO_TARGET
    if poll.mode == MANUAL_MODE and not poll.boost_active:
        return poll.target_temp
    return None


def _boiler_kw(mariadb: MariaDBClient, now: datetime) -> float:
    """The boiler kW learned from the measured half-hours of the 28 days before
    now."""
    end = heating_intervals.interval_start_of(now.replace(tzinfo=None))
    earlier = mariadb.read_heating_intervals(
        end - timedelta(days=heating_intervals.BASELINE_DAYS), end
    )
    return heating_intervals.learned_boiler_kw(
        (row.on_minutes, row.heating_kwh or 0.0)
        for row in earlier
        if row.source == heating_intervals.MEASURED
    )


def _recorded_demand(
    mariadb: MariaDBClient, model: room_forecast.RoomModel, reading: datetime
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
        (poll.polled_at - begin) // STEP
        for poll in mariadb.read_thermostat_polls(begin, first_step)
        if poll.heating_on
    }
    return [float(STEP_MINUTES) if index in on_steps else 0.0 for index in range(count)]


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
