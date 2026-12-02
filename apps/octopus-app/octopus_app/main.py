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

from schedule import Job, Scheduler, default_scheduler

from common import local_day
from octopus_app.common.config import RefreshSettings, get_settings
from octopus_app.common.decorator import retry_with_exponential_backoff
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


def _retention_window_start(retention_days: int) -> dt:
    current_time = dt.now(datetime.UTC)
    limit = (current_time - timedelta(days=retention_days)).date()
    return dt(limit.year, limit.month, limit.day, tzinfo=datetime.UTC)


def _retrieve_full_window(
    label: str,
    consumption: ConsumptionRetriever,
    refresh_config: RefreshSettings,
) -> None:
    limit_dt = _retention_window_start(refresh_config.retention)
    logger.info(f"{label} Retrieving consumption history from {limit_dt}.")
    consumption.retrieve(period_from=limit_dt)


def startup(
    consumption: ConsumptionRetriever,
    refresh_config: RefreshSettings,
) -> None:
    _retrieve_full_window("Startup.", consumption, refresh_config)


def run_initial_pricing_sync(pricing: PricingRetriever) -> None:
    try:
        pricing.refresh()
    except Exception:
        logger.exception("Pricing sync failed at startup; continuing.")


def run_initial_agile_forecast_sync(agile_forecast: AgileForecastRetriever) -> None:
    try:
        agile_forecast.refresh()
    except Exception:
        logger.exception("Agile forecast sync failed at startup; continuing.")


def run_initial_consumption_summary_sync(
    consumption_summary: ConsumptionSummaryRetriever,
) -> None:
    try:
        consumption_summary.refresh()
    except Exception:
        logger.exception("Consumption summary sync failed at startup; continuing.")


def run_initial_heating_model_sync(
    heating: HeatingModelJob, backfill: threading.Thread | None = None
) -> None:
    """Fits the first model at startup when there is none and enough data. Not
    while the history backfill is still running: a fit on a half-filled history
    would stand for a week, so the first daily run fits it instead. A backfill
    that has already ended, even by failing, does not delay it. Like the other
    startup syncs, this run is logged but not recorded in job_run."""
    try:
        if backfill is not None and backfill.is_alive():
            logger.info("History backfill still running; first heating fit waits.")
        elif heating.ready_for_first_fit():
            heating.refresh()
    except Exception:
        logger.exception("Heating model sync failed at startup; continuing.")


def run_initial_cost_forecast_sync(cost_forecast: CostForecastRetriever) -> None:
    try:
        cost_forecast.refresh()
    except Exception:
        logger.exception("Cost forecast sync failed at startup; continuing.")


def _with_backoff_recording(
    job_name: str,
    refresh_fn: Callable[[], None],
    mariadb: MariaDBClient,
) -> Callable[[], None]:
    """Returns a blocking callable that runs refresh_fn with retry-with-backoff,
    recording the outcome as a job_run. Never raises -- retry_with_exponential_backoff
    swallows the final failure after exhausting its attempts, so callers must check
    the recorded job_run (e.g. via mariadb.latest_job_run_is_successful) to learn the
    outcome, not exception handling."""

    @retry_with_exponential_backoff()
    def attempt_with_backoff() -> None:
        try:
            refresh_fn()
            mariadb.record_job_run(job_name, "success")
        except Exception as e:
            mariadb.record_job_run(job_name, "failure", error=str(e))
            raise RuntimeError(f"{job_name} failed: {e}") from e

    return attempt_with_backoff


def _run_in_background(
    job_name: str, attempt_fn: Callable[[], None]
) -> Callable[[], threading.Thread]:
    """Returns a callable that starts (or reuses) a background worker thread
    running attempt_fn. Skips starting a new worker if one is already running."""
    worker: threading.Thread | None = None

    def run() -> threading.Thread:
        nonlocal worker
        if worker is not None and worker.is_alive():
            logger.info(f"{job_name} is still running; skipping this invocation.")
            return worker
        worker = threading.Thread(target=attempt_fn, daemon=True)
        worker.start()
        return worker

    return run


def _run_with_backoff_in_background(
    job_name: str,
    refresh_fn: Callable[[], None],
    mariadb: MariaDBClient,
) -> Callable[[], threading.Thread]:
    """Returns a callable that starts (or reuses) a background worker thread
    running refresh_fn with retry-with-backoff, recording the outcome as a
    job_run. Skips starting a new worker if one is already running."""
    return _run_in_background(
        job_name, _with_backoff_recording(job_name, refresh_fn, mariadb)
    )


def _schedule_refresh_job(
    scheduler: Scheduler,
    schedule_interval: Callable[[Scheduler], Job],
    job_name: str,
    refresh_fn: Callable[[], None],
    mariadb: MariaDBClient,
) -> Job:
    refresh = _run_with_backoff_in_background(job_name, refresh_fn, mariadb)
    return schedule_interval(scheduler).do(refresh)


def run_backfill_at_startup(
    backfill: ConsumptionSummaryBackfill,
    mariadb: MariaDBClient,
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
    run = _run_with_backoff_in_background(
        YEARLY_COMPARISON_BACKFILL_JOB, backfill.run, mariadb
    )
    return run()


def register_jobs(
    scheduler: Scheduler,
    refresh_config: RefreshSettings,
    consumption: ConsumptionRetriever,
    mariadb: MariaDBClient,
) -> Job:
    return _schedule_refresh_job(
        scheduler,
        lambda s: s.every(refresh_config.refresh_interval).hours,
        CONSUMPTION_REFRESH_JOB,
        consumption.refresh,
        mariadb,
    )


def register_pricing_job(
    scheduler: Scheduler,
    refresh_config: RefreshSettings,
    pricing: PricingRetriever,
    mariadb: MariaDBClient,
) -> Job:
    return _schedule_refresh_job(
        scheduler,
        lambda s: s.every(refresh_config.refresh_interval).hours,
        PRICING_REFRESH_JOB,
        pricing.refresh,
        mariadb,
    )


# pylint: disable-next=too-many-arguments,too-many-positional-arguments
def register_daily_consumption_job(
    scheduler: Scheduler,
    refresh_config: RefreshSettings,
    consumption: ConsumptionRetriever,
    consumption_summary: ConsumptionSummaryRetriever,
    heating: HeatingModelJob,
    pruner: DataPruner,
    mariadb: MariaDBClient,
) -> Job:
    """Registers one daily job that refetches the full raw window, then summarizes,
    then -- only if that summarization succeeded -- refreshes the heating model
    (skipped, and recorded so, otherwise; its failure never stops the prune) and
    prunes raw data, all in the same background thread. Summarizing after the
    refetch means each day's summary reads the freshest raw rows; a failed
    refetch (already retried, then swallowed by _with_backoff_recording) does not
    stop the summary. Sequencing the steps within one thread (rather than as
    independently-scheduled jobs) is deliberate:
    prune_old_data's job_run gate must see *this* cycle's summarization outcome, not
    whichever outcome happened to be most recently recorded when its own tick fired
    -- separately-scheduled jobs can't guarantee that ordering, since each job's own
    retry-with-backoff dispatch is itself asynchronous."""

    def refetch() -> None:
        _retrieve_full_window("Consumption backfill.", consumption, refresh_config)

    refetch_with_backoff = _with_backoff_recording(
        CONSUMPTION_BACKFILL_JOB, refetch, mariadb
    )
    summarize = _with_backoff_recording(
        CONSUMPTION_SUMMARY_JOB, consumption_summary.refresh, mariadb
    )
    refresh_heating = _with_backoff_recording(
        HEATING_MODEL_JOB, heating.refresh, mariadb
    )
    prune = _with_backoff_recording(PRUNE_OLD_DATA_JOB, pruner.run, mariadb)

    def refetch_summarize_refresh_then_prune() -> None:
        refetch_with_backoff()
        summarize()
        if mariadb.latest_job_run_is_successful(CONSUMPTION_SUMMARY_JOB):
            refresh_heating()
            prune()
        else:
            for skipped in (HEATING_MODEL_JOB, PRUNE_OLD_DATA_JOB):
                logger.info(
                    f"{CONSUMPTION_SUMMARY_JOB} did not succeed this cycle; "
                    f"skipping {skipped}."
                )
                mariadb.record_job_run(skipped, "skipped")

    run = _run_in_background(
        CONSUMPTION_BACKFILL_JOB, refetch_summarize_refresh_then_prune
    )
    return scheduler.every().day.at(DAILY_JOB_TIME).do(run)


def register_cost_forecast_refresh_job(
    scheduler: Scheduler,
    cost_forecast: CostForecastRetriever,
    mariadb: MariaDBClient,
) -> Job:
    return _schedule_refresh_job(
        scheduler,
        lambda s: s.every(1).hours,
        COST_FORECAST_REFRESH_JOB,
        cost_forecast.refresh,
        mariadb,
    )


def register_agile_forecast_refresh_job(
    scheduler: Scheduler,
    agile_forecast: AgileForecastRetriever,
    mariadb: MariaDBClient,
) -> Job:
    return _schedule_refresh_job(
        scheduler,
        lambda s: s.every(1).hours,
        AGILE_FORECAST_REFRESH_JOB,
        agile_forecast.refresh,
        mariadb,
    )


def register_heating_hour_job(  # pylint: disable=too-many-arguments,too-many-positional-arguments
    scheduler: Scheduler,
    heating_hour: HeatingIntervalJob,
    comfort_day: ComfortDayJob,
    thermal_model: ThermalModelJob,
    room_forecast: RoomForecastJob,
    mariadb: MariaDBClient,
) -> Job:
    """Registers one hourly job that refreshes the heating intervals (the job keeps
    its `heating_hour_refresh` name so its run history continues), then -- only if
    that succeeded -- the comfort days, the thermal model and the room forecast
    (each skipped, and recorded so, otherwise), in the same background thread.
    A comfort day is settled once from the stored heating intervals (ADR-0034), and
    the room forecast reads their boiler kW, so neither may run while they are
    missing or part-way through a backfill. The thermal model reads the thermostat
    polls directly and runs after them to keep one hourly order (ADR-0036). The
    room forecast reads the comfort day and the thermal model of the same cycle, so
    it runs last. A failed comfort refresh does not stop the
    thermal model or the room forecast: each reads the rows already stored, and
    the room forecast says so when it has no comfort temperature to plan from."""
    refresh_heating_hours = _with_backoff_recording(
        HEATING_HOUR_JOB, heating_hour.refresh, mariadb
    )
    dependants = {
        COMFORT_DAY_JOB: _with_backoff_recording(
            COMFORT_DAY_JOB, comfort_day.refresh, mariadb
        ),
        THERMAL_MODEL_JOB: _with_backoff_recording(
            THERMAL_MODEL_JOB, thermal_model.refresh, mariadb
        ),
        ROOM_FORECAST_JOB: _with_backoff_recording(
            ROOM_FORECAST_JOB, room_forecast.refresh, mariadb
        ),
    }

    def refresh_heating_hours_then_dependants() -> None:
        refresh_heating_hours()
        heating_hours_refreshed = mariadb.latest_job_run_is_successful(HEATING_HOUR_JOB)
        for job_name, refresh in dependants.items():
            if heating_hours_refreshed:
                refresh()
            else:
                logger.info(
                    f"{HEATING_HOUR_JOB} did not succeed this cycle; "
                    f"skipping {job_name}."
                )
                mariadb.record_job_run(job_name, "skipped")

    run = _run_in_background(HEATING_HOUR_JOB, refresh_heating_hours_then_dependants)
    return scheduler.every(1).hours.do(run)


def register_day_ahead_forecast_job(
    scheduler: Scheduler, room_forecast: RoomForecastJob, mariadb: MariaDBClient
) -> Job:
    """Checks every 10 minutes whether a day's Day-Ahead Forecast is still to be
    calculated at midnight. No backoff: the next tick is the retry. A run is
    recorded only when a calculation was attempted."""

    def attempt() -> None:
        try:
            if room_forecast.refresh_day_ahead():
                mariadb.record_job_run(DAY_AHEAD_FORECAST_JOB, "success")
        except Exception as e:
            logger.exception("Day-ahead forecast calculation failed.")
            mariadb.record_job_run(DAY_AHEAD_FORECAST_JOB, "failure", error=str(e))

    return scheduler.every(10).minutes.do(
        _run_in_background(DAY_AHEAD_FORECAST_JOB, attempt)
    )


def run_pending_safely(scheduler: Scheduler) -> None:
    try:
        scheduler.run_pending()
    except Exception:
        logger.exception("Unhandled error while running scheduled jobs.")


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
    consumption_summary = ConsumptionSummaryRetriever(client.mariadb)
    agile_forecast = AgileForecastRetriever(client)
    cost_forecast = CostForecastRetriever(client)
    heating = HeatingModelJob(client.mariadb)
    pruner = DataPruner(client.mariadb, refresh_config.retention)

    startup(consumption, refresh_config)
    run_initial_pricing_sync(pricing)
    # The backfill (background thread) and this eager sync (foreground) can
    # both upsert the same recent (energy, date) row concurrently on first
    # startup. Harmless: both compute the same correct total from the same
    # underlying consumption rows, so whichever writes last is still right.
    backfill_thread = run_backfill_at_startup(
        ConsumptionSummaryBackfill(client), client.mariadb
    )
    run_initial_consumption_summary_sync(consumption_summary)
    run_initial_heating_model_sync(heating, backfill_thread)
    # Primes agile_forecast before the first cost projection ever runs, so a
    # fresh install doesn't compute an Agile customer's projection against
    # an empty table -- cost_forecast reads agile_forecast rather than
    # fetching it live (see register_agile_forecast_refresh_job below).
    run_initial_agile_forecast_sync(agile_forecast)
    run_initial_cost_forecast_sync(cost_forecast)
    register_jobs(default_scheduler, refresh_config, consumption, client.mariadb)
    # The daily job's refetch shares `consumption`'s in-memory cursor with
    # consumption_refresh above, so their background threads can genuinely
    # overlap. Left unguarded, same reasoning as the backfill/eager-sync race
    # above: both compute a correct cursor from idempotent upserts, so
    # whichever finishes last is still right. See ADR-0011.
    register_daily_consumption_job(
        default_scheduler,
        refresh_config,
        consumption,
        consumption_summary,
        heating,
        pruner,
        client.mariadb,
    )
    register_pricing_job(default_scheduler, refresh_config, pricing, client.mariadb)
    register_agile_forecast_refresh_job(
        default_scheduler, agile_forecast, client.mariadb
    )
    register_cost_forecast_refresh_job(default_scheduler, cost_forecast, client.mariadb)
    room_forecast = RoomForecastJob(
        client.mariadb, client.region_code, settings.comfort_windows
    )
    register_heating_hour_job(
        default_scheduler,
        HeatingIntervalJob(client.mariadb, client.region_code),
        ComfortDayJob(client.mariadb, settings.comfort_windows),
        ThermalModelJob(client.mariadb),
        room_forecast,
        client.mariadb,
    )
    # Checked at startup too, so a restart late in the 00:00-01:00 window does not
    # wait past it for the first tick.
    register_day_ahead_forecast_job(
        default_scheduler, room_forecast, client.mariadb
    ).run()

    while True:
        run_pending_safely(default_scheduler)
        time.sleep(1)


if __name__ == "__main__":
    main()
