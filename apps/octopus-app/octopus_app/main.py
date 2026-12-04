import argparse
import datetime
import logging.config
import sys
import threading
import time
from collections.abc import Callable
from datetime import datetime as dt
from datetime import timedelta
from logging import Logger, getLogger

from common import local_day
from common.ntfy import NtfyClient, NtfySettings
from common.outage_alert import OutageAlert
from common.tick import (
    NOTHING_TO_DO,
    Step,
    Tick,
    daily_at,
    every_hours,
    every_tick,
    hourly,
)
from octopus_app.common.config import RefreshSettings, get_settings
from octopus_app.common.logging import APP_LOGGER_NAME, config
from octopus_app.data.agile_forecast import AgileForecastRetriever
from octopus_app.data.base import MonitoringClient
from octopus_app.data.comfort_job import ComfortDayJob
from octopus_app.data.consumption import ConsumptionRetriever
from octopus_app.data.consumption_summary import (
    ConsumptionSummaryBackfill,
    ConsumptionSummaryRetriever,
)
from octopus_app.data.cost_forecast import CostForecastRetriever
from octopus_app.data.heating_interval_job import HeatingIntervalJob
from octopus_app.data.heating_job import HeatingModelJob
from octopus_app.data.mysql.client import MariaDBClient
from octopus_app.data.pricing import PricingRetriever
from octopus_app.data.pruning import DataPruner
from octopus_app.data.room_forecast_job import RoomForecastJob
from octopus_app.data.thermal_job import ThermalModelJob

logging.config.dictConfig(config)
logger: Logger = getLogger(APP_LOGGER_NAME)

CONSUMPTION_REFRESH_JOB = "consumption_refresh"
CONSUMPTION_BACKFILL_JOB = "consumption_backfill"
PRICING_REFRESH_JOB = "pricing_refresh"
CONSUMPTION_SUMMARY_JOB = "update_consumption_summary"
HEATING_MODEL_JOB = "heating_model_refresh"
HEATING_HOUR_JOB = "heating_hour_refresh"
DAY_AHEAD_FORECAST_JOB = "day_ahead_forecast"
COMFORT_DAY_JOB = "comfort_day_refresh"
THERMAL_MODEL_JOB = "thermal_model_refresh"
ROOM_FORECAST_JOB = "room_forecast_refresh"
PRUNE_OLD_DATA_JOB = "prune_old_data"
YEARLY_COMPARISON_BACKFILL_JOB = "yearly_comparison_backfill"
COST_FORECAST_REFRESH_JOB = "cost_forecast_refresh"
AGILE_FORECAST_REFRESH_JOB = "agile_forecast_refresh"
MIN_COUNTED_HISTORY_DAYS = 183  # roughly 6 months
DAILY_JOB_TIME = "04:00"  # shared by every daily-cadence job, so
# none of them land in watchtower's 03:00 update window -- that schedule is
# configured on the Pi host (pi-desktop's compose stack), not in this repo's
# docker-compose.yml, which only enables watchtower via container labels.


def _retrieve_full_window(
    label: str,
    consumption: ConsumptionRetriever,
    refresh_config: RefreshSettings,
) -> None:
    """Refetch consumption from the start of the retention window, computed now."""
    today = dt.now(datetime.UTC).date()
    limit = today - timedelta(days=refresh_config.retention)
    limit_dt = dt(limit.year, limit.month, limit.day, tzinfo=datetime.UTC)
    logger.info(f"{label} Retrieving consumption history from {limit_dt}.")
    consumption.retrieve(period_from=limit_dt)


def build_steps(  # pylint: disable=too-many-arguments,too-many-locals
    refresh_config: RefreshSettings,
    *,
    consumption: ConsumptionRetriever,
    pricing: PricingRetriever,
    agile_forecast: AgileForecastRetriever,
    cost_forecast: CostForecastRetriever,
    heating_hour: HeatingIntervalJob,
    comfort_day: ComfortDayJob,
    thermal_model: ThermalModelJob,
    room_forecast: RoomForecastJob,
    consumption_summary: ConsumptionSummaryRetriever,
    heating: HeatingModelJob,
    pruner: DataPruner,
) -> list[Step]:
    """The Tick's steps, in the order the Worker runs them."""
    every_refresh = every_hours(refresh_config.refresh_interval)
    daily = daily_at(datetime.time.fromisoformat(DAILY_JOB_TIME))

    def day_ahead() -> object:
        return None if room_forecast.refresh_day_ahead() else NOTHING_TO_DO

    def backfill() -> None:
        _retrieve_full_window("Consumption backfill.", consumption, refresh_config)

    return [
        Step(
            DAY_AHEAD_FORECAST_JOB,
            daily_at(datetime.time(0, 0)),
            day_ahead,
            remind=False,
        ),
        Step(CONSUMPTION_REFRESH_JOB, every_refresh, consumption.refresh),
        Step(PRICING_REFRESH_JOB, every_refresh, pricing.refresh),
        Step(AGILE_FORECAST_REFRESH_JOB, hourly(), agile_forecast.refresh),
        Step(
            COST_FORECAST_REFRESH_JOB,
            hourly(),
            cost_forecast.refresh,
            (AGILE_FORECAST_REFRESH_JOB,),
        ),
        Step(HEATING_HOUR_JOB, hourly(), heating_hour.refresh),
        Step(COMFORT_DAY_JOB, hourly(), comfort_day.refresh, (HEATING_HOUR_JOB,)),
        Step(THERMAL_MODEL_JOB, hourly(), thermal_model.refresh, (HEATING_HOUR_JOB,)),
        Step(ROOM_FORECAST_JOB, hourly(), room_forecast.refresh, (HEATING_HOUR_JOB,)),
        Step(CONSUMPTION_BACKFILL_JOB, daily, backfill),
        Step(CONSUMPTION_SUMMARY_JOB, daily, consumption_summary.refresh),
        Step(HEATING_MODEL_JOB, daily, heating.refresh, (CONSUMPTION_SUMMARY_JOB,)),
        Step(PRUNE_OLD_DATA_JOB, daily, pruner.run, (CONSUMPTION_SUMMARY_JOB,)),
    ]


def build_tick(
    steps: list[Step],
    mariadb: MariaDBClient,
    clock: Callable[[], dt],
    ntfy: NtfySettings | None,
) -> Tick:
    """The Tick, with the Outage Alert as its on_tick hook when ntfy is set."""
    if ntfy is None or not ntfy.topic_url:
        logger.warning(
            "ntfy is not configured; octopus-app will not send an Outage Alert."
        )
        return Tick(steps, mariadb, clock=clock, logger=logger)
    alert = OutageAlert("octopus-app", NtfyClient(ntfy.topic_url), ntfy.quiet_hours)
    return Tick(steps, mariadb, clock=clock, logger=logger, on_tick=alert.check)


def startup(
    consumption: ConsumptionRetriever,
    refresh_config: RefreshSettings,
) -> None:
    """The blocking Startup Backfill: the full retention window, before the Tick."""
    _retrieve_full_window("Startup.", consumption, refresh_config)


def run_backfill_at_startup(
    backfill: ConsumptionSummaryBackfill,
    mariadb: MariaDBClient,
    tick: Tick,
    as_of: dt | None = None,
) -> threading.Thread | None:
    # Gated on the data, not on a prior job_run: the backfill runs whenever the
    # summary's counted days, for every energy, reach back less than
    # MIN_COUNTED_HISTORY_DAYS.
    if as_of is None:
        as_of = dt.now(datetime.UTC)
    threshold = local_day.to_local_date(as_of) - timedelta(
        days=MIN_COUNTED_HISTORY_DAYS
    )
    counted_since = mariadb.counted_history_start()
    if counted_since is not None and counted_since <= threshold:
        logger.info(
            "Consumption summary's counted days reach back at least 6 months; "
            "skipping yearly comparison backfill."
        )
        return None
    if counted_since is None:
        logger.info(
            "Consumption summary has an energy with no counted days; "
            "running yearly comparison backfill."
        )
    else:
        logger.info(
            f"Consumption summary has counted days for every energy only since "
            f"{counted_since}; running yearly comparison backfill."
        )
    return tick.submit(Step(YEARLY_COMPARISON_BACKFILL_JOB, every_tick(), backfill.run))


def run_startup_steps(
    tick: Tick,
    steps: list[Step],
    backfill: ConsumptionSummaryBackfill,
    mariadb: MariaDBClient,
    as_of: dt | None = None,
) -> threading.Thread | None:
    """Checks the Day-Ahead Forecast once and waits for it, so a restart late in the
    00:00-01:00 window still calculates that night's forecast (ADR-0044) rather than
    waiting for the first Tick; then hands the yearly backfill to the Worker if needed.
    """
    day_ahead = next(step for step in steps if step.name == DAY_AHEAD_FORECAST_JOB)
    worker = tick.submit(day_ahead)
    if worker is not None:
        worker.join()
    return run_backfill_at_startup(backfill, mariadb, tick, as_of)


def main() -> None:
    logger.info("Starting octopus-app.")

    try:
        parser = argparse.ArgumentParser()
        parser.add_argument("--config-file")
        args = parser.parse_args()
        settings = get_settings(config_file_path=args.config_file)
        refresh_config = settings.refresh_settings
        local_day.set_local_timezone(settings.timezone)
        logger.info("Startup complete.")
    except Exception as e:
        logger.critical(f"Error loading startup configurations: {e}.")
        sys.exit(1)

    logger.info(f"Consumption data update interval {refresh_config.refresh_interval}.")

    client = MonitoringClient(settings)
    consumption = ConsumptionRetriever(client)
    pricing = PricingRetriever(client, refresh_config.retention)
    room_forecast = RoomForecastJob(
        client.mariadb, client.region_code, settings.comfort_windows
    )
    startup(consumption, refresh_config)
    steps = build_steps(
        refresh_config,
        consumption=consumption,
        pricing=pricing,
        agile_forecast=AgileForecastRetriever(client),
        cost_forecast=CostForecastRetriever(client),
        heating_hour=HeatingIntervalJob(client.mariadb, client.region_code),
        comfort_day=ComfortDayJob(client.mariadb, settings.comfort_windows),
        thermal_model=ThermalModelJob(client.mariadb),
        room_forecast=room_forecast,
        consumption_summary=ConsumptionSummaryRetriever(client.mariadb),
        heating=HeatingModelJob(client.mariadb),
        pruner=DataPruner(client.mariadb, refresh_config.retention),
    )
    tick = build_tick(
        steps, client.mariadb, lambda: dt.now(datetime.UTC), settings.ntfy
    )
    run_startup_steps(tick, steps, ConsumptionSummaryBackfill(client), client.mariadb)
    tick.run_forever(time.sleep)


if __name__ == "__main__":
    main()
