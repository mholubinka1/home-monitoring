"""The yearly-comparison backfill's startup gate, submitted to the Tick's Worker."""

import datetime
from datetime import UTC
from datetime import datetime as dt
from decimal import Decimal
from unittest.mock import Mock

from common.mariadb.model import job_run
from common.tick import Step, Tick, every_tick, hourly
from octopus_app.data.consumption_summary import ConsumptionSummaryBackfill
from octopus_app.data.model import ConsumptionSummary, Energy
from octopus_app.data.mysql.client import MariaDBClient
from octopus_app.main import run_backfill_at_startup, run_startup_steps

STARTUP = dt(2026, 10, 10, tzinfo=UTC)


def _tick(mariadb_client: MariaDBClient) -> Tick:
    return Tick([], mariadb_client, lambda: STARTUP)


def _summary_day(
    day: datetime.date, count: int | None, energy: Energy = Energy.gas
) -> ConsumptionSummary:
    return ConsumptionSummary(
        energy=energy, date=day, total_kwh=Decimal(1), half_hour_count=count
    )


def _runs(mariadb_client: MariaDBClient) -> list[tuple[str, str]]:
    with mariadb_client.session_read_scope() as session:
        return [(run.job_name, run.status) for run in session.query(job_run).all()]


def _submitted(backfill: Mock, mariadb_client: MariaDBClient) -> bool:
    worker = run_backfill_at_startup(
        backfill, mariadb_client, _tick(mariadb_client), as_of=STARTUP
    )
    if worker is None:
        return False
    worker.join(timeout=10)
    return True


def test_the_backfill_is_submitted_and_recorded_on_a_first_startup(
    mariadb_client: MariaDBClient,
) -> None:
    backfill = Mock(spec=ConsumptionSummaryBackfill)

    assert _submitted(backfill, mariadb_client)

    backfill.run.assert_called_once()
    assert _runs(mariadb_client) == [("yearly_comparison_backfill", "success")]


def test_the_backfill_is_submitted_when_counted_days_reach_back_one_day_short_of_six_months(
    mariadb_client: MariaDBClient,
) -> None:
    one_day_short = datetime.date(2026, 4, 11)
    mariadb_client.write_consumption_summary(
        [
            _summary_day(one_day_short, 48),
            _summary_day(one_day_short, 48, Energy.electricity),
        ]
    )
    backfill = Mock(spec=ConsumptionSummaryBackfill)

    assert _submitted(backfill, mariadb_client)

    backfill.run.assert_called_once()


def test_the_backfill_is_not_submitted_once_counted_days_reach_back_exactly_six_months(
    mariadb_client: MariaDBClient,
) -> None:
    # 183 days before STARTUP's London date (2026-10-10), for both energies.
    boundary = datetime.date(2026, 4, 10)
    mariadb_client.write_consumption_summary(
        [_summary_day(boundary, 48), _summary_day(boundary, 48, Energy.electricity)]
    )
    backfill = Mock(spec=ConsumptionSummaryBackfill)

    assert not _submitted(backfill, mariadb_client)

    backfill.run.assert_not_called()


def test_the_backfill_is_submitted_when_the_summary_has_totals_but_no_counted_days(
    mariadb_client: MariaDBClient,
) -> None:
    mariadb_client.write_consumption_summary(
        [_summary_day(datetime.date(2024, 10, 1), None)]
    )
    backfill = Mock(spec=ConsumptionSummaryBackfill)

    assert _submitted(backfill, mariadb_client)


def test_the_backfill_is_submitted_when_one_energys_counted_days_fall_short_of_six_months(
    mariadb_client: MariaDBClient,
) -> None:
    mariadb_client.write_consumption_summary(
        [
            _summary_day(datetime.date(2025, 10, 1), 48, Energy.electricity),
            _summary_day(datetime.date(2026, 9, 1), 48),
        ]
    )
    backfill = Mock(spec=ConsumptionSummaryBackfill)

    assert _submitted(backfill, mariadb_client)


def test_the_backfill_is_submitted_when_one_energy_has_no_summary_rows_at_all(
    mariadb_client: MariaDBClient,
) -> None:
    mariadb_client.write_consumption_summary(
        [_summary_day(datetime.date(2025, 10, 1), 48, Energy.electricity)]
    )
    backfill = Mock(spec=ConsumptionSummaryBackfill)

    assert _submitted(backfill, mariadb_client)


def test_a_restart_late_in_the_midnight_window_calculates_the_day_ahead_before_the_backfill(
    mariadb_client: MariaDBClient,
) -> None:
    order: list[str] = []
    backfill = Mock(spec=ConsumptionSummaryBackfill)
    backfill.run.side_effect = lambda: order.append("backfill")
    tick = _tick(mariadb_client)
    steps = [
        Step("pricing_refresh", hourly(), lambda: order.append("pricing")),
        Step("day_ahead_forecast", every_tick(), lambda: order.append("day_ahead")),
    ]

    worker = run_startup_steps(tick, steps, backfill, mariadb_client, as_of=STARTUP)
    assert worker is not None
    worker.join(timeout=10)

    assert order == ["day_ahead", "backfill"]
    assert _runs(mariadb_client) == [
        ("day_ahead_forecast", "success"),
        ("yearly_comparison_backfill", "success"),
    ]


def test_a_failing_backfill_is_recorded_once_and_waits_for_the_next_start(
    mariadb_client: MariaDBClient,
) -> None:
    backfill = Mock(spec=ConsumptionSummaryBackfill)
    backfill.run.side_effect = RuntimeError("Octopus API unavailable")

    assert _submitted(backfill, mariadb_client)

    backfill.run.assert_called_once()
    assert _runs(mariadb_client) == [("yearly_comparison_backfill", "failure")]
