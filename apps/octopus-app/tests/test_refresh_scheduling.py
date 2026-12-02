import datetime
import threading
from datetime import datetime as dt
from datetime import timedelta
from decimal import Decimal
from unittest.mock import Mock

import pytest
from schedule import Job, Scheduler

from octopus_app.common.config import RefreshSettings
from octopus_app.data.agile_forecast import AgileForecastRetriever
from octopus_app.data.consumption import ConsumptionRetriever
from octopus_app.data.consumption_summary import (
    ConsumptionSummaryBackfill,
    ConsumptionSummaryRetriever,
)
from octopus_app.data.cost_forecast import CostForecastRetriever
from octopus_app.data.heating_job import HeatingModelJob
from octopus_app.data.model import ConsumptionSummary, Energy
from octopus_app.data.mysql import model
from octopus_app.data.mysql.client import MariaDBClient
from octopus_app.data.pricing import PricingRetriever
from octopus_app.data.pruning import DataPruner
from octopus_app.data.room_forecast_job import RoomForecastJob
from octopus_app.main import (
    HEATING_MODEL_JOB,
    PRUNE_OLD_DATA_JOB,
    register_agile_forecast_refresh_job,
    register_cost_forecast_refresh_job,
    register_daily_consumption_job,
    register_day_ahead_forecast_job,
    register_jobs,
    register_pricing_job,
    run_backfill_at_startup,
    run_initial_agile_forecast_sync,
    run_initial_consumption_summary_sync,
    run_initial_cost_forecast_sync,
    run_initial_heating_model_sync,
    run_initial_pricing_sync,
    run_pending_safely,
)

REFRESH_CONFIG = RefreshSettings(refresh_interval=4, retention=45)


def test_registered_job_runs_on_the_configured_refresh_interval(
    mariadb_client: MariaDBClient,
) -> None:
    scheduler = Scheduler()

    job = register_jobs(
        scheduler, REFRESH_CONFIG, Mock(spec=ConsumptionRetriever), mariadb_client
    )

    assert job.interval == REFRESH_CONFIG.refresh_interval
    assert job.unit == "hours"


def test_successful_refresh_is_recorded_as_a_successful_job_run(
    mariadb_client: MariaDBClient,
) -> None:
    scheduler = Scheduler()
    consumption = Mock(spec=ConsumptionRetriever)

    job = register_jobs(scheduler, REFRESH_CONFIG, consumption, mariadb_client)
    worker = job.run()
    worker.join()

    with mariadb_client.session_read_scope() as session:
        runs = session.query(model.job_run).all()

    assert len(runs) == 1
    assert runs[0].job_name == "consumption_refresh"
    assert runs[0].status == "success"
    assert runs[0].error_message is None


def test_persistently_failing_refresh_retries_with_exponential_backoff(
    mariadb_client: MariaDBClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    sleep_delays: list[int] = []
    monkeypatch.setattr("octopus_app.common.decorator.time.sleep", sleep_delays.append)
    scheduler = Scheduler()
    consumption = Mock(spec=ConsumptionRetriever)
    consumption.refresh.side_effect = RuntimeError("Octopus API unavailable")

    job = register_jobs(scheduler, REFRESH_CONFIG, consumption, mariadb_client)
    job.run().join()

    assert sleep_delays == [60, 120, 240, 480]
    assert consumption.refresh.call_count == 5

    with mariadb_client.session_read_scope() as session:
        runs = session.query(model.job_run).all()

    assert len(runs) == 5
    assert all(run.status == "failure" for run in runs)
    assert all(run.error_message == "Octopus API unavailable" for run in runs)


def test_a_second_invocation_is_skipped_while_a_worker_is_already_running(
    mariadb_client: MariaDBClient,
) -> None:
    scheduler = Scheduler()
    consumption = Mock(spec=ConsumptionRetriever)
    started = threading.Event()
    release = threading.Event()
    released_in_time: list[bool] = []

    def slow_refresh() -> None:
        started.set()
        released_in_time.append(release.wait(timeout=5))

    consumption.refresh.side_effect = slow_refresh

    job = register_jobs(scheduler, REFRESH_CONFIG, consumption, mariadb_client)
    first_worker = job.run()
    assert started.wait(timeout=5), "worker did not start within timeout"

    second_worker = job.run()

    release.set()
    first_worker.join()

    assert released_in_time == [True], "worker did not observe release within timeout"
    assert second_worker is first_worker
    assert consumption.refresh.call_count == 1


def test_a_new_invocation_after_the_worker_finished_starts_a_fresh_attempt_count(
    mariadb_client: MariaDBClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("octopus_app.common.decorator.time.sleep", lambda seconds: None)
    scheduler = Scheduler()
    consumption = Mock(spec=ConsumptionRetriever)
    consumption.refresh.side_effect = RuntimeError("Octopus API unavailable")

    job = register_jobs(scheduler, REFRESH_CONFIG, consumption, mariadb_client)
    job.run().join()

    consumption.refresh.side_effect = None
    job.run().join()

    with mariadb_client.session_read_scope() as session:
        runs = session.query(model.job_run).order_by(model.job_run.ran_at).all()

    assert [run.status for run in runs] == ["failure"] * 5 + ["success"]


def test_pricing_job_runs_on_the_configured_interval_and_records_its_outcome(
    mariadb_client: MariaDBClient,
) -> None:
    scheduler = Scheduler()
    pricing = Mock(spec=PricingRetriever)

    job = register_pricing_job(scheduler, REFRESH_CONFIG, pricing, mariadb_client)

    assert job.interval == REFRESH_CONFIG.refresh_interval
    assert job.unit == "hours"

    job.run().join()

    with mariadb_client.session_read_scope() as session:
        runs = session.query(model.job_run).all()

    assert len(runs) == 1
    assert runs[0].job_name == "pricing_refresh"
    assert runs[0].status == "success"


def test_run_pending_safely_does_not_propagate_a_scheduled_job_failure() -> None:
    scheduler = Mock(spec=Scheduler)
    scheduler.run_pending.side_effect = RuntimeError("boom")

    run_pending_safely(scheduler)


def test_run_initial_pricing_sync_does_not_propagate_a_startup_failure() -> None:
    pricing = Mock(spec=PricingRetriever)
    pricing.refresh.side_effect = RuntimeError("Octopus API unavailable")

    run_initial_pricing_sync(pricing)


def test_a_successful_consumption_summary_run_is_recorded_as_a_successful_job_run(
    mariadb_client: MariaDBClient,
) -> None:
    scheduler = Scheduler()
    consumption_summary = Mock(spec=ConsumptionSummaryRetriever)

    job = register_daily_consumption_job(
        scheduler,
        REFRESH_CONFIG,
        Mock(spec=ConsumptionRetriever),
        consumption_summary,
        Mock(spec=HeatingModelJob),
        Mock(spec=DataPruner),
        mariadb_client,
    )
    job.run().join()

    with mariadb_client.session_read_scope() as session:
        runs = (
            session.query(model.job_run)
            .filter_by(job_name="update_consumption_summary")
            .all()
        )

    assert len(runs) == 1
    assert runs[0].status == "success"


def test_a_persistently_failing_consumption_summary_run_retries_with_backoff(
    mariadb_client: MariaDBClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    sleep_delays: list[int] = []
    monkeypatch.setattr("octopus_app.common.decorator.time.sleep", sleep_delays.append)
    scheduler = Scheduler()
    consumption_summary = Mock(spec=ConsumptionSummaryRetriever)
    consumption_summary.refresh.side_effect = RuntimeError("MariaDB unavailable")
    pruner = Mock(spec=DataPruner)

    job = register_daily_consumption_job(
        scheduler,
        REFRESH_CONFIG,
        Mock(spec=ConsumptionRetriever),
        consumption_summary,
        Mock(spec=HeatingModelJob),
        pruner,
        mariadb_client,
    )
    job.run().join()

    assert sleep_delays == [60, 120, 240, 480]
    assert consumption_summary.refresh.call_count == 5
    pruner.run.assert_not_called()

    with mariadb_client.session_read_scope() as session:
        summary_runs = (
            session.query(model.job_run)
            .filter_by(job_name="update_consumption_summary")
            .all()
        )
        prune_runs = (
            session.query(model.job_run).filter_by(job_name="prune_old_data").all()
        )

    assert len(summary_runs) == 5
    assert all(run.status == "failure" for run in summary_runs)
    assert all(run.error_message == "MariaDB unavailable" for run in summary_runs)
    assert len(prune_runs) == 1
    assert prune_runs[0].status == "skipped"


def test_run_initial_consumption_summary_sync_does_not_propagate_a_startup_failure() -> (
    None
):
    consumption_summary = Mock(spec=ConsumptionSummaryRetriever)
    consumption_summary.refresh.side_effect = RuntimeError("MariaDB unavailable")

    run_initial_consumption_summary_sync(consumption_summary)


def test_run_initial_cost_forecast_sync_does_not_propagate_a_startup_failure() -> None:
    cost_forecast = Mock(spec=CostForecastRetriever)
    cost_forecast.refresh.side_effect = RuntimeError("Kraken unavailable")

    run_initial_cost_forecast_sync(cost_forecast)


def test_cost_forecast_refresh_job_is_registered_hourly(
    mariadb_client: MariaDBClient,
) -> None:
    scheduler = Scheduler()

    job = register_cost_forecast_refresh_job(
        scheduler, Mock(spec=CostForecastRetriever), mariadb_client
    )

    assert job.interval == 1
    assert job.unit == "hours"


def test_a_successful_cost_forecast_run_is_recorded_as_a_successful_job_run(
    mariadb_client: MariaDBClient,
) -> None:
    scheduler = Scheduler()
    cost_forecast = Mock(spec=CostForecastRetriever)

    job = register_cost_forecast_refresh_job(scheduler, cost_forecast, mariadb_client)
    job.run().join()

    with mariadb_client.session_read_scope() as session:
        runs = session.query(model.job_run).all()

    assert len(runs) == 1
    assert runs[0].job_name == "cost_forecast_refresh"
    assert runs[0].status == "success"


def test_a_failed_cost_forecast_run_is_recorded_as_a_failed_job_run(
    mariadb_client: MariaDBClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # This exercises the job-registration/backoff wrapper shared by every
    # job in this file, using a Mock retriever -- it does not touch
    # cost_forecast at all. CostForecastRetriever's own "no row written on
    # failure" behavior is covered separately, against a real MariaDBClient,
    # by the test_kraken_unreachable_* tests in test_cost_forecast_retriever.py.
    monkeypatch.setattr("octopus_app.common.decorator.time.sleep", lambda seconds: None)
    scheduler = Scheduler()
    cost_forecast = Mock(spec=CostForecastRetriever)
    cost_forecast.refresh.side_effect = RuntimeError("Kraken unavailable")

    job = register_cost_forecast_refresh_job(scheduler, cost_forecast, mariadb_client)
    job.run().join()

    with mariadb_client.session_read_scope() as session:
        runs = session.query(model.job_run).all()

    assert all(run.status == "failure" for run in runs)
    assert len(runs) > 0


def test_agile_forecast_refresh_job_is_registered_hourly(
    mariadb_client: MariaDBClient,
) -> None:
    scheduler = Scheduler()

    job = register_agile_forecast_refresh_job(
        scheduler, Mock(spec=AgileForecastRetriever), mariadb_client
    )

    assert job.interval == 1
    assert job.unit == "hours"


def test_a_successful_agile_forecast_run_is_recorded_as_a_successful_job_run(
    mariadb_client: MariaDBClient,
) -> None:
    scheduler = Scheduler()
    agile_forecast = Mock(spec=AgileForecastRetriever)

    job = register_agile_forecast_refresh_job(scheduler, agile_forecast, mariadb_client)
    job.run().join()

    with mariadb_client.session_read_scope() as session:
        runs = session.query(model.job_run).all()

    assert len(runs) == 1
    assert runs[0].job_name == "agile_forecast_refresh"
    assert runs[0].status == "success"


def test_a_failed_agile_forecast_run_is_recorded_as_a_failed_job_run(
    mariadb_client: MariaDBClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("octopus_app.common.decorator.time.sleep", lambda seconds: None)
    scheduler = Scheduler()
    agile_forecast = Mock(spec=AgileForecastRetriever)
    agile_forecast.refresh.side_effect = RuntimeError(
        "agilepredict.com and x2r.uk both unavailable"
    )

    job = register_agile_forecast_refresh_job(scheduler, agile_forecast, mariadb_client)
    job.run().join()

    with mariadb_client.session_read_scope() as session:
        runs = session.query(model.job_run).all()

    assert all(run.status == "failure" for run in runs)
    assert len(runs) > 0


def test_run_initial_agile_forecast_sync_does_not_propagate_a_startup_failure() -> None:
    agile_forecast = Mock(spec=AgileForecastRetriever)
    agile_forecast.refresh.side_effect = RuntimeError(
        "agilepredict.com and x2r.uk both unavailable"
    )

    run_initial_agile_forecast_sync(agile_forecast)


def test_pruning_runs_immediately_after_a_successful_summary_run_in_the_same_tick(
    mariadb_client: MariaDBClient,
) -> None:
    scheduler = Scheduler()
    consumption_summary = Mock(spec=ConsumptionSummaryRetriever)
    pruner = Mock(spec=DataPruner)

    job = register_daily_consumption_job(
        scheduler,
        REFRESH_CONFIG,
        Mock(spec=ConsumptionRetriever),
        consumption_summary,
        Mock(spec=HeatingModelJob),
        pruner,
        mariadb_client,
    )
    job.run().join()

    pruner.run.assert_called_once()
    with mariadb_client.session_read_scope() as session:
        runs = session.query(model.job_run).filter_by(job_name="prune_old_data").all()
    assert len(runs) == 1
    assert runs[0].status == "success"


def test_pruning_is_skipped_and_recorded_when_the_summary_run_ultimately_fails(
    mariadb_client: MariaDBClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("octopus_app.common.decorator.time.sleep", lambda seconds: None)
    scheduler = Scheduler()
    consumption_summary = Mock(spec=ConsumptionSummaryRetriever)
    consumption_summary.refresh.side_effect = RuntimeError("MariaDB unavailable")
    pruner = Mock(spec=DataPruner)

    job = register_daily_consumption_job(
        scheduler,
        REFRESH_CONFIG,
        Mock(spec=ConsumptionRetriever),
        consumption_summary,
        Mock(spec=HeatingModelJob),
        pruner,
        mariadb_client,
    )
    job.run().join()

    pruner.run.assert_not_called()
    with mariadb_client.session_read_scope() as session:
        runs = session.query(model.job_run).filter_by(job_name="prune_old_data").all()
    assert len(runs) == 1
    assert runs[0].status == "skipped"


def test_pruning_reflects_this_cycles_outcome_not_a_stale_previous_success(
    mariadb_client: MariaDBClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression test: prune_old_data must gate on *this* cycle's summary
    outcome, not whichever job_run happened to be most recently recorded.
    A prior cycle's success sitting in the table must not let pruning
    proceed if this cycle's summarization then fails."""
    monkeypatch.setattr("octopus_app.common.decorator.time.sleep", lambda seconds: None)
    mariadb_client.record_job_run("update_consumption_summary", "success")
    scheduler = Scheduler()
    consumption_summary = Mock(spec=ConsumptionSummaryRetriever)
    consumption_summary.refresh.side_effect = RuntimeError("MariaDB unavailable")
    pruner = Mock(spec=DataPruner)

    job = register_daily_consumption_job(
        scheduler,
        REFRESH_CONFIG,
        Mock(spec=ConsumptionRetriever),
        consumption_summary,
        Mock(spec=HeatingModelJob),
        pruner,
        mariadb_client,
    )
    job.run().join()

    pruner.run.assert_not_called()
    with mariadb_client.session_read_scope() as session:
        prune_runs = (
            session.query(model.job_run).filter_by(job_name="prune_old_data").all()
        )
    assert len(prune_runs) == 1
    assert prune_runs[0].status == "skipped"


def test_backfill_runs_and_records_success_on_first_startup(
    mariadb_client: MariaDBClient,
) -> None:
    backfill = Mock(spec=ConsumptionSummaryBackfill)

    worker = run_backfill_at_startup(backfill, mariadb_client)
    assert worker is not None
    worker.join()

    backfill.run.assert_called_once()
    with mariadb_client.session_read_scope() as session:
        runs = session.query(model.job_run).all()
    assert len(runs) == 1
    assert runs[0].job_name == "yearly_comparison_backfill"
    assert runs[0].status == "success"


STARTUP = dt(2026, 10, 10, tzinfo=datetime.UTC)


def _summary_day(day: datetime.date, count: int | None) -> ConsumptionSummary:
    return ConsumptionSummary(
        energy=Energy.gas, date=day, total_kwh=Decimal(1), half_hour_count=count
    )


def test_backfill_runs_when_counted_days_reach_back_one_day_short_of_six_months(
    mariadb_client: MariaDBClient,
) -> None:
    one_day_short = datetime.date(2026, 4, 11)
    mariadb_client.write_consumption_summary(
        [
            _summary_day(one_day_short, 48),
            ConsumptionSummary(
                energy=Energy.electricity,
                date=one_day_short,
                total_kwh=Decimal(1),
                half_hour_count=48,
            ),
        ]
    )
    backfill = Mock(spec=ConsumptionSummaryBackfill)

    worker = run_backfill_at_startup(backfill, mariadb_client, as_of=STARTUP)
    assert worker is not None
    worker.join()

    backfill.run.assert_called_once()
    with mariadb_client.session_read_scope() as session:
        runs = session.query(model.job_run).all()
    assert [(run.job_name, run.status) for run in runs] == [
        ("yearly_comparison_backfill", "success")
    ]


def test_backfill_is_skipped_once_counted_days_reach_back_exactly_six_months(
    mariadb_client: MariaDBClient,
) -> None:
    # 183 days before STARTUP's London date (2026-10-10), for both energies.
    boundary = datetime.date(2026, 4, 10)
    mariadb_client.write_consumption_summary(
        [
            _summary_day(boundary, 48),
            ConsumptionSummary(
                energy=Energy.electricity,
                date=boundary,
                total_kwh=Decimal(1),
                half_hour_count=48,
            ),
        ]
    )
    backfill = Mock(spec=ConsumptionSummaryBackfill)

    worker = run_backfill_at_startup(backfill, mariadb_client, as_of=STARTUP)

    assert worker is None
    backfill.run.assert_not_called()


def test_backfill_runs_when_the_summary_has_totals_but_no_counted_days(
    mariadb_client: MariaDBClient,
) -> None:
    mariadb_client.write_consumption_summary(
        [_summary_day(datetime.date(2024, 10, 1), None)]
    )
    backfill = Mock(spec=ConsumptionSummaryBackfill)

    worker = run_backfill_at_startup(backfill, mariadb_client, as_of=STARTUP)
    assert worker is not None
    worker.join()

    backfill.run.assert_called_once()


def test_backfill_runs_when_one_energys_counted_days_fall_short_of_six_months(
    mariadb_client: MariaDBClient,
) -> None:
    mariadb_client.write_consumption_summary(
        [
            ConsumptionSummary(
                energy=Energy.electricity,
                date=datetime.date(2025, 10, 1),
                total_kwh=Decimal(1),
                half_hour_count=48,
            ),
            _summary_day(datetime.date(2026, 9, 1), 48),
        ]
    )
    backfill = Mock(spec=ConsumptionSummaryBackfill)

    worker = run_backfill_at_startup(backfill, mariadb_client, as_of=STARTUP)
    assert worker is not None
    worker.join()

    backfill.run.assert_called_once()


def test_backfill_runs_when_one_energy_has_no_summary_rows_at_all(
    mariadb_client: MariaDBClient,
) -> None:
    mariadb_client.write_consumption_summary(
        [
            ConsumptionSummary(
                energy=Energy.electricity,
                date=datetime.date(2025, 10, 1),
                total_kwh=Decimal(1),
                half_hour_count=48,
            )
        ]
    )
    backfill = Mock(spec=ConsumptionSummaryBackfill)

    worker = run_backfill_at_startup(backfill, mariadb_client, as_of=STARTUP)
    assert worker is not None
    worker.join()

    backfill.run.assert_called_once()


def test_a_persistently_failing_backfill_retries_with_backoff_and_does_not_crash(
    mariadb_client: MariaDBClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    sleep_delays: list[int] = []
    monkeypatch.setattr("octopus_app.common.decorator.time.sleep", sleep_delays.append)
    backfill = Mock(spec=ConsumptionSummaryBackfill)
    backfill.run.side_effect = RuntimeError("Octopus API unavailable")

    worker = run_backfill_at_startup(backfill, mariadb_client)
    assert worker is not None
    worker.join()

    assert sleep_delays == [60, 120, 240, 480]
    assert backfill.run.call_count == 5

    with mariadb_client.session_read_scope() as session:
        runs = session.query(model.job_run).all()
    assert len(runs) == 5
    assert all(run.status == "failure" for run in runs)


def test_a_successful_backfill_run_calls_retrieve_and_is_recorded_as_successful(
    mariadb_client: MariaDBClient,
) -> None:
    scheduler = Scheduler()
    consumption = Mock(spec=ConsumptionRetriever)

    job = register_daily_consumption_job(
        scheduler,
        REFRESH_CONFIG,
        consumption,
        Mock(spec=ConsumptionSummaryRetriever),
        Mock(spec=HeatingModelJob),
        Mock(spec=DataPruner),
        mariadb_client,
    )
    job.run().join()

    consumption.retrieve.assert_called_once()
    consumption.refresh.assert_not_called()

    with mariadb_client.session_read_scope() as session:
        runs = (
            session.query(model.job_run)
            .filter_by(job_name="consumption_backfill")
            .all()
        )

    assert len(runs) == 1
    assert runs[0].status == "success"


def test_a_backfill_run_recomputes_period_from_at_call_time_not_registration(
    mariadb_client: MariaDBClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    scheduler = Scheduler()
    consumption = Mock(spec=ConsumptionRetriever)
    current_time = dt(2026, 1, 1, tzinfo=datetime.UTC)

    class FrozenDatetime(dt):
        @classmethod
        def now(cls, tz: datetime.tzinfo | None = None) -> dt:  # type: ignore[override]
            return current_time

    monkeypatch.setattr("octopus_app.main.dt", FrozenDatetime)

    job = register_daily_consumption_job(
        scheduler,
        REFRESH_CONFIG,
        consumption,
        Mock(spec=ConsumptionSummaryRetriever),
        Mock(spec=HeatingModelJob),
        Mock(spec=DataPruner),
        mariadb_client,
    )

    current_time = dt(2026, 6, 1, tzinfo=datetime.UTC)
    job.run().join()

    _, kwargs = consumption.retrieve.call_args
    expected = (current_time - timedelta(days=REFRESH_CONFIG.retention)).date()
    assert kwargs["period_from"].date() == expected


def test_a_persistently_failing_backfill_retries_with_exponential_backoff(
    mariadb_client: MariaDBClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    sleep_delays: list[int] = []
    monkeypatch.setattr("octopus_app.common.decorator.time.sleep", sleep_delays.append)
    scheduler = Scheduler()
    consumption = Mock(spec=ConsumptionRetriever)
    consumption.retrieve.side_effect = RuntimeError("Octopus API unavailable")

    job = register_daily_consumption_job(
        scheduler,
        REFRESH_CONFIG,
        consumption,
        Mock(spec=ConsumptionSummaryRetriever),
        Mock(spec=HeatingModelJob),
        Mock(spec=DataPruner),
        mariadb_client,
    )
    job.run().join()

    assert sleep_delays == [60, 120, 240, 480]
    assert consumption.retrieve.call_count == 5

    with mariadb_client.session_read_scope() as session:
        runs = (
            session.query(model.job_run)
            .filter_by(job_name="consumption_backfill")
            .all()
        )

    assert len(runs) == 5
    assert all(run.status == "failure" for run in runs)
    assert all(run.error_message == "Octopus API unavailable" for run in runs)


def test_the_daily_job_refetches_then_summarizes_then_prunes_in_that_order(
    mariadb_client: MariaDBClient,
) -> None:
    steps = Mock()
    consumption = Mock(spec=ConsumptionRetriever)
    consumption_summary = Mock(spec=ConsumptionSummaryRetriever)
    pruner = Mock(spec=DataPruner)
    steps.attach_mock(consumption.retrieve, "refetch")
    steps.attach_mock(consumption_summary.refresh, "summarize")
    steps.attach_mock(pruner.run, "prune")

    job = register_daily_consumption_job(
        Scheduler(),
        REFRESH_CONFIG,
        consumption,
        consumption_summary,
        Mock(spec=HeatingModelJob),
        pruner,
        mariadb_client,
    )
    job.run().join()

    assert [name for name, _, _ in steps.mock_calls] == [
        "refetch",
        "summarize",
        "prune",
    ]
    assert job.unit == "days"
    assert str(job.at_time) == "04:00:00"


def test_a_failed_refetch_does_not_stop_the_summary_or_pruning(
    mariadb_client: MariaDBClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("octopus_app.common.decorator.time.sleep", lambda seconds: None)
    consumption = Mock(spec=ConsumptionRetriever)
    consumption.retrieve.side_effect = RuntimeError("Octopus API unavailable")
    consumption_summary = Mock(spec=ConsumptionSummaryRetriever)
    pruner = Mock(spec=DataPruner)

    job = register_daily_consumption_job(
        Scheduler(),
        REFRESH_CONFIG,
        consumption,
        consumption_summary,
        Mock(spec=HeatingModelJob),
        pruner,
        mariadb_client,
    )
    job.run().join()

    consumption_summary.refresh.assert_called_once()
    pruner.run.assert_called_once()
    with mariadb_client.session_read_scope() as session:
        runs = session.query(model.job_run).order_by(model.job_run.ran_at).all()
    statuses = {(run.job_name, run.status) for run in runs}
    assert ("consumption_backfill", "failure") in statuses
    assert ("update_consumption_summary", "success") in statuses
    assert ("prune_old_data", "success") in statuses


def _daily_job_with(
    mariadb_client: MariaDBClient,
    *,
    summary: Mock | None = None,
    heating: Mock | None = None,
    pruner: Mock | None = None,
) -> Job:
    return register_daily_consumption_job(
        Scheduler(),
        REFRESH_CONFIG,
        Mock(spec=ConsumptionRetriever),
        summary or Mock(spec=ConsumptionSummaryRetriever),
        heating or Mock(spec=HeatingModelJob),
        pruner or Mock(spec=DataPruner),
        mariadb_client,
    )


def _runs_of(mariadb_client: MariaDBClient, job_name: str) -> list[str]:
    with mariadb_client.session_read_scope() as session:
        runs = session.query(model.job_run).filter_by(job_name=job_name).all()
    return [run.status for run in runs]


def test_the_heating_refresh_runs_after_the_summary_and_before_the_prune(
    mariadb_client: MariaDBClient,
) -> None:
    steps = Mock()
    summary = Mock(spec=ConsumptionSummaryRetriever)
    heating = Mock(spec=HeatingModelJob)
    pruner = Mock(spec=DataPruner)
    steps.attach_mock(summary.refresh, "summarize")
    steps.attach_mock(heating.refresh, "heating")
    steps.attach_mock(pruner.run, "prune")

    _daily_job_with(
        mariadb_client, summary=summary, heating=heating, pruner=pruner
    ).run().join()

    assert [name for name, _, _ in steps.mock_calls] == [
        "summarize",
        "heating",
        "prune",
    ]
    assert _runs_of(mariadb_client, HEATING_MODEL_JOB) == ["success"]


def test_a_failing_heating_refresh_is_recorded_and_does_not_stop_the_prune(
    mariadb_client: MariaDBClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("octopus_app.common.decorator.time.sleep", lambda seconds: None)
    heating = Mock(spec=HeatingModelJob)
    heating.refresh.side_effect = RuntimeError("fit exploded")
    pruner = Mock(spec=DataPruner)

    _daily_job_with(mariadb_client, heating=heating, pruner=pruner).run().join()

    assert set(_runs_of(mariadb_client, HEATING_MODEL_JOB)) == {"failure"}
    pruner.run.assert_called_once()
    assert _runs_of(mariadb_client, PRUNE_OLD_DATA_JOB) == ["success"]


def test_a_failed_summary_skips_the_heating_refresh_and_records_it(
    mariadb_client: MariaDBClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("octopus_app.common.decorator.time.sleep", lambda seconds: None)
    summary = Mock(spec=ConsumptionSummaryRetriever)
    summary.refresh.side_effect = RuntimeError("MariaDB unavailable")
    heating = Mock(spec=HeatingModelJob)

    _daily_job_with(mariadb_client, summary=summary, heating=heating).run().join()

    heating.refresh.assert_not_called()
    assert _runs_of(mariadb_client, HEATING_MODEL_JOB) == ["skipped"]


def test_run_initial_heating_model_sync_refreshes_when_ready_for_a_first_fit() -> None:
    heating = Mock(spec=HeatingModelJob)
    heating.ready_for_first_fit.return_value = True

    run_initial_heating_model_sync(heating)

    heating.refresh.assert_called_once()


def test_run_initial_heating_model_sync_waits_while_the_backfill_is_running() -> None:
    heating = Mock(spec=HeatingModelJob)
    heating.ready_for_first_fit.return_value = True
    release = threading.Event()
    backfill = threading.Thread(target=release.wait, daemon=True)
    backfill.start()

    try:
        run_initial_heating_model_sync(heating, backfill)
    finally:
        release.set()
        backfill.join()

    heating.refresh.assert_not_called()


def test_run_initial_heating_model_sync_runs_once_the_backfill_has_finished() -> None:
    heating = Mock(spec=HeatingModelJob)
    heating.ready_for_first_fit.return_value = True
    backfill = threading.Thread(target=lambda: None)
    backfill.start()
    backfill.join()

    run_initial_heating_model_sync(heating, backfill)

    heating.refresh.assert_called_once()


def test_run_initial_heating_model_sync_does_nothing_when_not_ready() -> None:
    heating = Mock(spec=HeatingModelJob)
    heating.ready_for_first_fit.return_value = False

    run_initial_heating_model_sync(heating)

    heating.refresh.assert_not_called()


def test_run_initial_heating_model_sync_does_not_propagate_a_startup_failure() -> None:
    heating = Mock(spec=HeatingModelJob)
    heating.ready_for_first_fit.return_value = True
    heating.refresh.side_effect = RuntimeError("fit exploded")

    run_initial_heating_model_sync(heating)


def day_ahead_job_runs(client: MariaDBClient) -> list[tuple[str, str]]:
    with client.session_read_scope() as session:
        return [
            (run.job_name, run.status)
            for run in session.query(model.job_run)
            .filter(model.job_run.job_name == "day_ahead_forecast")
            .all()
        ]


def test_the_day_ahead_forecast_check_is_registered_every_ten_minutes(
    mariadb_client: MariaDBClient,
) -> None:
    job = register_day_ahead_forecast_job(
        Scheduler(), Mock(spec=RoomForecastJob), mariadb_client
    )

    assert job.interval == 10
    assert job.unit == "minutes"


def test_a_tick_that_attempts_a_midnight_calculation_records_a_successful_run(
    mariadb_client: MariaDBClient,
) -> None:
    room_forecast = Mock(spec=RoomForecastJob)
    room_forecast.refresh_day_ahead.return_value = True

    job = register_day_ahead_forecast_job(Scheduler(), room_forecast, mariadb_client)
    job.run().join()

    assert day_ahead_job_runs(mariadb_client) == [("day_ahead_forecast", "success")]


def test_a_tick_with_nothing_to_attempt_records_no_run(
    mariadb_client: MariaDBClient,
) -> None:
    room_forecast = Mock(spec=RoomForecastJob)
    room_forecast.refresh_day_ahead.return_value = False

    job = register_day_ahead_forecast_job(Scheduler(), room_forecast, mariadb_client)
    job.run().join()

    assert not day_ahead_job_runs(mariadb_client)


def test_a_failing_midnight_calculation_records_a_failed_run_and_waits_for_the_next_tick(
    mariadb_client: MariaDBClient,
) -> None:
    room_forecast = Mock(spec=RoomForecastJob)
    room_forecast.refresh_day_ahead.side_effect = RuntimeError("database gone")

    job = register_day_ahead_forecast_job(Scheduler(), room_forecast, mariadb_client)
    job.run().join()

    assert day_ahead_job_runs(mariadb_client) == [("day_ahead_forecast", "failure")]
    assert room_forecast.refresh_day_ahead.call_count == 1
