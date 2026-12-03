"""Runs the thermal model forward from the room's newest reading to the end of
tomorrow in 2-minute steps and stores the forecast every 10 minutes (ADR-0035,
ADR-0036)."""

import logging.config
from datetime import UTC, date, datetime, timedelta
from logging import Logger, getLogger

from common import local_day
from octopus_app.common.config import ComfortWindows
from octopus_app.common.logging import APP_LOGGER_NAME, config
from octopus_app.data import (
    forecast_inputs,
    forecast_scenario,
)
from octopus_app.data.forecast_inputs import ForecastInputs, Unusable
from octopus_app.data.forecast_scenario import ScenarioForecast, Skipped
from octopus_app.data.model import (
    RoomForecastIntervalRecord,
)
from octopus_app.data.mysql.client import MariaDBClient

logging.config.dictConfig(config)
logger: Logger = getLogger(APP_LOGGER_NAME)

LIVE = "live"
DAY_AHEAD = "day_ahead"
ONE_DAY = timedelta(days=1)
CURRENT = "current"
PLAN = "plan"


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
        self._store_scenario(CURRENT, inputs, forecast_scenario.current(inputs))
        self._store_scenario(
            PLAN, inputs, forecast_scenario.plan(inputs, self._windows)
        )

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
            self._calculate_day_ahead(
                CURRENT, inputs, forecast_scenario.current(inputs)
            )
        if PLAN in missing:
            self._calculate_day_ahead(
                PLAN, inputs, forecast_scenario.plan(inputs, self._windows)
            )
        still_missing = self._scenarios_without_midnight_rows(midnight, end)
        if still_missing:
            raise DayAheadNotCalculated(today, still_missing)
        return True

    def _calculate_day_ahead(
        self,
        scenario: str,
        inputs: ForecastInputs,
        result: ScenarioForecast | Skipped,
    ) -> None:
        """Stores a scenario's midnight Day-Ahead Forecast; a skipped scenario
        keeps its old rows."""
        if isinstance(result, Skipped):
            self._log_skipped(
                result,
                f"no {scenario} day-ahead forecast calculated at midnight",
            )
            return
        self._store_day_ahead(scenario, inputs, result.day_ahead)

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

    def _store_scenario(
        self,
        scenario: str,
        inputs: ForecastInputs,
        result: ScenarioForecast | Skipped,
    ) -> None:
        """Replaces a scenario's slots and live rows, then its day-ahead rows. A
        skipped scenario clears them: the earlier line is not left drawn as
        today's."""
        if isinstance(result, Skipped):
            self._log_skipped(result, f"no {scenario} forecast stored")
            self._mariadb.replace_room_forecast(LIVE, scenario, [])
            self._mariadb.replace_room_forecast_slots(scenario, [])
            return
        self._mariadb.replace_room_forecast_slots(scenario, result.slots)
        self._mariadb.replace_room_forecast(LIVE, scenario, result.live)
        logger.info(f"Room forecast: stored {len(result.live)} {scenario} row(s).")
        self._store_day_ahead(scenario, inputs, result.day_ahead)

    @staticmethod
    def _log_skipped(skipped: Skipped, outcome: str) -> None:
        log = logger.warning if skipped.warning else logger.info
        log(f"Room forecast: {skipped.reason}, {outcome}.")

    def _store_day_ahead(
        self,
        scenario: str,
        inputs: ForecastInputs,
        day_rows: list[RoomForecastIntervalRecord] | None,
    ) -> None:
        # The day's rows are the Day-Ahead Forecast (ADR-0044): the hourly runs
        # rewrite them as a fallback until the day's own midnight calculation has
        # stored them, and no run replaces them after that. A run that does not
        # cover every minute of the day (a weather gap, day_rows None) leaves the
        # earlier rows, so a frozen day is never shortened.
        day_start, day_end = inputs.day_ahead_day
        day = local_day.local_wall_time_of(day_start).date()
        done = self._mariadb.read_day_ahead_computed_at(scenario, day_start, day_end)
        if done is not None and done >= day_start:
            logger.info(
                f"Room forecast: {scenario} day-ahead rows of {day} were "
                "calculated at midnight, left as they were."
            )
            return
        if day_rows is None:
            logger.info(
                f"Room forecast: {scenario} does not cover all of {day}, "
                "day-ahead rows left as they were."
            )
            return
        self._mariadb.replace_room_forecast(
            DAY_AHEAD, scenario, day_rows, day_start, day_end
        )
