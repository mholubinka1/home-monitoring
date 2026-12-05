from datetime import UTC, datetime, timedelta, tzinfo
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest

from common.mariadb.model import job_run
from common.tick import Step, Tick
from octopus_app.common.config import RefreshSettings
from octopus_app.data.agile_forecast import AgileForecastRetriever
from octopus_app.data.comfort_job import ComfortDayJob
from octopus_app.data.consumption import ConsumptionRetriever
from octopus_app.data.consumption_summary import ConsumptionSummaryRetriever
from octopus_app.data.cost_forecast import CostForecastRetriever
from octopus_app.data.heating_interval_job import HeatingIntervalJob
from octopus_app.data.heating_job import HeatingModelJob
from octopus_app.data.mysql.client import MariaDBClient
from octopus_app.data.pricing import PricingRetriever
from octopus_app.data.pruning import DataPruner
from octopus_app.data.room_forecast_job import RoomForecastJob
from octopus_app.data.thermal_job import ThermalModelJob
from octopus_app.main import build_steps

REFRESH_CONFIG = RefreshSettings(refresh_interval=4, retention=45)
_LONDON = ZoneInfo("Europe/London")


def _london(*args: int) -> datetime:
    return datetime(*args, tzinfo=_LONDON)  # type: ignore[misc]


class _Jobs:  # pylint: disable=too-many-instance-attributes
    """Mocked jobs, one per step, so a test can make any of them succeed or fail."""

    def __init__(self) -> None:
        self.consumption = Mock(spec=ConsumptionRetriever)
        self.pricing = Mock(spec=PricingRetriever)
        self.agile_forecast = Mock(spec=AgileForecastRetriever)
        self.cost_forecast = Mock(spec=CostForecastRetriever)
        self.heating_hour = Mock(spec=HeatingIntervalJob)
        self.comfort_day = Mock(spec=ComfortDayJob)
        self.thermal_model = Mock(spec=ThermalModelJob)
        self.room_forecast = Mock(spec=RoomForecastJob)
        self.consumption_summary = Mock(spec=ConsumptionSummaryRetriever)
        self.heating = Mock(spec=HeatingModelJob)
        self.pruner = Mock(spec=DataPruner)

    def steps(self) -> list[Step]:
        return build_steps(
            REFRESH_CONFIG,
            consumption=self.consumption,
            pricing=self.pricing,
            agile_forecast=self.agile_forecast,
            cost_forecast=self.cost_forecast,
            heating_hour=self.heating_hour,
            comfort_day=self.comfort_day,
            thermal_model=self.thermal_model,
            room_forecast=self.room_forecast,
            consumption_summary=self.consumption_summary,
            heating=self.heating,
            pruner=self.pruner,
        )


def test_the_steps_are_the_thirteen_jobs_in_order_with_their_due_times_and_needs() -> (
    None
):
    steps = _Jobs().steps()
    # A summer instant, so local and UTC differ: 09:35 BST is 08:35 UTC.
    now = _london(2026, 7, 14, 9, 35).astimezone(UTC)
    every_four_hours = _london(2026, 7, 14, 8, 0)
    hour = _london(2026, 7, 14, 9, 0)
    four_local = _london(2026, 7, 14, 4, 0)
    local_midnight = _london(2026, 7, 14, 0, 0)

    assert [(s.name, s.due(now), tuple(s.needs)) for s in steps] == [
        ("day_ahead_forecast", local_midnight, ()),
        ("consumption_refresh", every_four_hours, ()),
        ("pricing_refresh", every_four_hours, ()),
        ("agile_forecast_refresh", hour, ()),
        ("cost_forecast_refresh", hour, ("agile_forecast_refresh",)),
        ("heating_hour_refresh", hour, ()),
        ("comfort_day_refresh", hour, ("heating_hour_refresh",)),
        ("thermal_model_refresh", hour, ("heating_hour_refresh",)),
        ("room_forecast_refresh", hour, ("heating_hour_refresh",)),
        ("consumption_backfill", four_local, ()),
        ("update_consumption_summary", four_local, ()),
        ("heating_model_refresh", four_local, ("update_consumption_summary",)),
        ("prune_old_data", four_local, ("update_consumption_summary",)),
    ]
    assert [s.name for s in steps if not s.remind] == ["day_ahead_forecast"]


class _Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


def _tick_at(tick: Tick, clock: _Clock, now: datetime) -> None:
    clock.now = now.astimezone(UTC)
    worker = tick.tick(clock.now)
    if worker is not None:
        worker.join(timeout=10)


def _statuses(mariadb_client: MariaDBClient, name: str) -> list[str]:
    with mariadb_client.session_read_scope() as session:
        rows = (
            session.query(job_run)
            .filter_by(job_name=name)
            .order_by(job_run.ran_at, job_run.id)
            .all()
        )
        return [row.status for row in rows]


def test_the_cost_forecast_runs_after_this_hours_agile_forecast_in_the_same_pass(
    mariadb_client: MariaDBClient,
) -> None:
    jobs = _Jobs()
    order: list[str] = []
    jobs.agile_forecast.refresh.side_effect = lambda: order.append("agile")
    jobs.cost_forecast.refresh.side_effect = lambda: order.append("cost")
    clock = _Clock()
    tick = Tick(jobs.steps(), mariadb_client, clock)

    _tick_at(tick, clock, datetime(2026, 12, 3, 19, 5, tzinfo=UTC))

    assert order == ["agile", "cost"]
    assert _statuses(mariadb_client, "cost_forecast_refresh") == ["success"]


def test_the_cost_forecast_is_skipped_when_this_hours_agile_forecast_failed(
    mariadb_client: MariaDBClient,
) -> None:
    jobs = _Jobs()
    jobs.agile_forecast.refresh.side_effect = RuntimeError("AgilePredict down")
    clock = _Clock()
    tick = Tick(jobs.steps(), mariadb_client, clock)

    _tick_at(tick, clock, datetime(2026, 12, 3, 19, 5, tzinfo=UTC))

    jobs.cost_forecast.refresh.assert_not_called()
    assert _statuses(mariadb_client, "cost_forecast_refresh") == ["skipped"]


def _seed(mariadb_client: MariaDBClient, name: str, status: str, at: datetime) -> None:
    with mariadb_client.session_write_scope() as session:
        session.add(
            job_run(
                job_name=name,
                status=status,
                ran_at=at.astimezone(UTC).replace(tzinfo=None),
            )
        )


def _row_count(mariadb_client: MariaDBClient) -> int:
    with mariadb_client.session_read_scope() as session:
        return session.query(job_run).count()


def test_a_restart_between_ticks_runs_nothing_that_already_succeeded(
    mariadb_client: MariaDBClient,
) -> None:
    jobs = _Jobs()
    steps = jobs.steps()
    for step in steps:
        daily = step.due(datetime(2026, 12, 3, 18, 25, tzinfo=UTC)) == datetime(
            2026, 12, 3, 4, 0, tzinfo=_LONDON
        )
        at = (
            datetime(2026, 12, 3, 4, 5, tzinfo=UTC)
            if daily
            else datetime(2026, 12, 3, 18, 5, tzinfo=UTC)
        )
        _seed(mariadb_client, step.name, "success", at)
    rows_before = _row_count(mariadb_client)
    clock = _Clock()
    tick = Tick(steps, mariadb_client, clock)

    _tick_at(tick, clock, datetime(2026, 12, 3, 18, 25, tzinfo=UTC))

    calls = [
        (job_name, call[0])
        for job_name, job in vars(jobs).items()
        for call in job.method_calls
    ]
    assert not calls
    assert _row_count(mariadb_client) == rows_before


def test_a_summary_that_fails_today_skips_the_heating_model_and_prune_despite_yesterdays_success(
    mariadb_client: MariaDBClient,
) -> None:
    jobs = _Jobs()
    jobs.consumption_summary.refresh.side_effect = RuntimeError("summary failed")
    _seed(
        mariadb_client,
        "update_consumption_summary",
        "success",
        datetime(2026, 12, 2, 4, 5, tzinfo=UTC),
    )
    clock = _Clock()
    tick = Tick(jobs.steps(), mariadb_client, clock)

    _tick_at(tick, clock, datetime(2026, 12, 3, 4, 5, tzinfo=UTC))

    jobs.heating.refresh.assert_not_called()
    jobs.pruner.run.assert_not_called()
    assert _statuses(mariadb_client, "heating_model_refresh") == ["skipped"]
    assert _statuses(mariadb_client, "prune_old_data") == ["skipped"]


def test_a_day_ahead_check_with_nothing_to_attempt_records_no_run(
    mariadb_client: MariaDBClient,
) -> None:
    jobs = _Jobs()
    jobs.room_forecast.refresh_day_ahead.return_value = False
    clock = _Clock()
    tick = Tick(jobs.steps(), mariadb_client, clock)

    _tick_at(tick, clock, datetime(2026, 12, 3, 19, 5, tzinfo=UTC))

    jobs.room_forecast.refresh_day_ahead.assert_called_once()
    assert not _statuses(mariadb_client, "day_ahead_forecast")


def test_a_day_ahead_check_that_attempts_a_calculation_records_a_successful_run(
    mariadb_client: MariaDBClient,
) -> None:
    jobs = _Jobs()
    jobs.room_forecast.refresh_day_ahead.return_value = True
    clock = _Clock()
    tick = Tick(jobs.steps(), mariadb_client, clock)

    _tick_at(tick, clock, datetime(2026, 12, 4, 0, 5, tzinfo=UTC))

    assert _statuses(mariadb_client, "day_ahead_forecast") == ["success"]


def test_a_heating_model_run_with_no_forecast_for_today_stays_due_for_the_next_tick(
    mariadb_client: MariaDBClient,
) -> None:
    jobs = _Jobs()
    jobs.heating.refresh.side_effect = [False, True]  # the forecast arrives later
    clock = _Clock()
    tick = Tick(jobs.steps(), mariadb_client, clock)

    _tick_at(tick, clock, datetime(2026, 12, 3, 4, 5, tzinfo=UTC))
    assert not _statuses(mariadb_client, "heating_model_refresh")

    _tick_at(tick, clock, datetime(2026, 12, 3, 4, 15, tzinfo=UTC))
    assert jobs.heating.refresh.call_count == 2
    assert _statuses(mariadb_client, "heating_model_refresh") == ["success"]


def test_the_daily_refetch_works_out_its_retention_window_when_it_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    jobs = _Jobs()
    steps = {step.name: step for step in jobs.steps()}
    run_time = datetime(2026, 6, 1, tzinfo=UTC)

    class FrozenDatetime(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> datetime:  # type: ignore[override]
            return run_time

    monkeypatch.setattr("octopus_app.main.dt", FrozenDatetime)
    steps["consumption_backfill"].run()

    _, kwargs = jobs.consumption.retrieve.call_args
    expected = (run_time - timedelta(days=REFRESH_CONFIG.retention)).date()
    assert kwargs["period_from"].date() == expected
    jobs.consumption.refresh.assert_not_called()


def test_the_day_ahead_forecast_runs_at_00_05_local_and_not_again_after_a_success(
    mariadb_client: MariaDBClient,
) -> None:
    # Given no Day-Ahead Forecast success since local midnight
    jobs = _Jobs()
    jobs.room_forecast.refresh_day_ahead.return_value = True
    clock = _Clock()
    tick = Tick(jobs.steps(), mariadb_client, clock)

    # When the Tick runs at 00:05 and 00:15 local (BST, so 23:05 and 23:15 UTC)
    _tick_at(tick, clock, _london(2026, 7, 15, 0, 5))
    _tick_at(tick, clock, _london(2026, 7, 15, 0, 15))

    # Then it runs at 00:05 only
    jobs.room_forecast.refresh_day_ahead.assert_called_once()
    assert _statuses(mariadb_client, "day_ahead_forecast") == ["success"]
