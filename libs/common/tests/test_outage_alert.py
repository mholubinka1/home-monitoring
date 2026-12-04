"""The Outage Alert: one ntfy push when a Tick job is Overdue (its Due Time as at
2 hours ago still has no success), and one recovered notice when none is left
(spec: feature-outage-alert, ADR-0046).

Driven through a real Tick at chosen instants, with job_run in the test database,
the alert's check as the Tick's on_tick hook, and ntfy captured by responses."""

import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest
import responses

from common.mariadb.client import MariaDBClientBase
from common.mariadb.model import job_run
from common.ntfy import NtfyClient
from common.outage_alert import OutageAlert
from common.tick import OverdueJob, Step, Tick, hourly

TOPIC_URL = "https://ntfy.sh/home-monitoring-outage-alert-test"
TEN_MINUTES = timedelta(minutes=10)


class _Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


def _utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)  # type: ignore[misc]


def _seed_run(
    mariadb_client: MariaDBClientBase, name: str, status: str, ran_at: datetime
) -> None:
    with mariadb_client.session_write_scope() as session:
        session.add(
            job_run(
                job_name=name,
                status=status,
                ran_at=ran_at.astimezone(UTC).replace(tzinfo=None),
            )
        )


def _failing(error: str) -> Callable[[], None]:
    def run() -> None:
        raise RuntimeError(error)

    return run


def _watched_tick(
    mariadb_client: MariaDBClientBase, steps: list[Step], clock: _Clock
) -> Tick:
    alert = OutageAlert("octopus-app", NtfyClient(TOPIC_URL), quiet_hours=None)
    return Tick(steps, mariadb_client, clock, on_tick=alert.check)


def _tick_at(tick: Tick, clock: _Clock, now: datetime) -> None:
    clock.now = now
    worker = tick.tick(now)
    if worker is not None:
        worker.join(timeout=10)


def _tick_every_ten_minutes(
    tick: Tick, clock: _Clock, first: datetime, last: datetime
) -> None:
    now = first
    while now <= last:
        _tick_at(tick, clock, now)
        now += TEN_MINUTES


def _titles() -> list[str]:
    return [call.request.headers["Title"] for call in responses.calls]


@responses.activate
def test_a_job_failing_since_its_10_oclock_due_time_is_pushed_at_the_12_05_tick(
    mariadb_client: MariaDBClientBase,
) -> None:
    # Given an hourly job that last succeeded at 09:05 and fails from 10:05 on
    responses.add(responses.POST, TOPIC_URL, status=200)
    _seed_run(mariadb_client, "pricing_refresh", "success", _utc(2026, 12, 7, 9, 5))
    steps = [Step("pricing_refresh", hourly(), _failing("HTTP 503"))]
    clock = _Clock()
    tick = _watched_tick(mariadb_client, steps, clock)

    # When the Tick runs every ten minutes up to 11:55
    _tick_every_ten_minutes(
        tick, clock, _utc(2026, 12, 7, 10, 5), _utc(2026, 12, 7, 11, 55)
    )

    # Then nothing is pushed yet
    assert _titles() == []

    # And when the Tick runs at 12:05, one push says jobs are overdue
    _tick_at(tick, clock, _utc(2026, 12, 7, 12, 5))
    assert _titles() == ["octopus-app: jobs overdue"]


def _bodies() -> list[str]:
    return [
        call.request.body.decode("utf-8") if call.request.body else ""
        for call in responses.calls
    ]


@responses.activate
def test_the_push_marks_the_failing_job_with_its_error_and_its_dependant_as_skipped(
    mariadb_client: MariaDBClientBase,
) -> None:
    # Given a job failing with a long error since 10:05, and a job that needs it
    responses.add(responses.POST, TOPIC_URL, status=200)
    for name in ("agile_forecast_refresh", "cost_forecast_refresh"):
        _seed_run(mariadb_client, name, "success", _utc(2026, 12, 7, 9, 5))
    long_error = "x" * 300
    steps = [
        Step("agile_forecast_refresh", hourly(), _failing(long_error)),
        Step(
            "cost_forecast_refresh",
            hourly(),
            lambda: None,
            ("agile_forecast_refresh",),
        ),
    ]
    clock = _Clock()
    tick = _watched_tick(mariadb_client, steps, clock)

    # When both are Overdue at the 12:05 Tick
    _tick_every_ten_minutes(
        tick, clock, _utc(2026, 12, 7, 10, 5), _utc(2026, 12, 7, 12, 5)
    )

    # Then the push lists the first as failing, its error cut to 200 characters,
    # and the second as skipped
    assert _bodies() == [
        f"agile_forecast_refresh: failing ({'x' * 200})\ncost_forecast_refresh: skipped"
    ]


@responses.activate
def test_a_hung_worker_shows_its_jobs_as_not_run(
    mariadb_client: MariaDBClientBase,
) -> None:
    # Given two hourly jobs that last succeeded at 08:05, and a Worker that hangs
    # inside the first from the 09:05 Tick
    responses.add(responses.POST, TOPIC_URL, status=200)
    for name in ("pricing_refresh", "heating_hour_refresh"):
        _seed_run(mariadb_client, name, "success", _utc(2026, 12, 7, 8, 5))
    release = threading.Event()
    steps = [
        Step("pricing_refresh", hourly(), release.wait),
        Step("heating_hour_refresh", hourly(), lambda: None),
    ]
    clock = _Clock()
    tick = _watched_tick(mariadb_client, steps, clock)
    clock.now = _utc(2026, 12, 7, 9, 5)
    worker = tick.tick(clock.now)

    # When the Tick runs at 11:05 with the Worker still hung
    clock.now = _utc(2026, 12, 7, 11, 5)
    tick.tick(clock.now)
    release.set()
    assert worker is not None
    worker.join(timeout=10)

    # Then the push lists both jobs as not run
    assert _bodies() == ["pricing_refresh: not run\nheating_hour_refresh: not run"]


@responses.activate
def test_one_recovered_notice_gives_the_outage_length_once_nothing_is_overdue(
    mariadb_client: MariaDBClientBase,
) -> None:
    # Given a job failing since its 10:00 Due Time that succeeds from 13:05
    responses.add(responses.POST, TOPIC_URL, status=200)
    _seed_run(mariadb_client, "pricing_refresh", "success", _utc(2026, 12, 7, 9, 5))
    clock = _Clock()

    def fails_until_13_05() -> None:
        if clock.now < _utc(2026, 12, 7, 13, 5):
            raise RuntimeError("HTTP 503")

    tick = _watched_tick(
        mariadb_client, [Step("pricing_refresh", hourly(), fails_until_13_05)], clock
    )

    # When the Tick runs every ten minutes from 10:05 to 13:35
    _tick_every_ten_minutes(
        tick, clock, _utc(2026, 12, 7, 10, 5), _utc(2026, 12, 7, 13, 35)
    )

    # Then the open push is followed by one recovered notice at 13:15, for the
    # 3 hours 15 minutes since the 10:00 Due Time
    assert _titles() == ["octopus-app: jobs overdue", "octopus-app: jobs recovered"]
    assert "3 hours 15 minutes" in _bodies()[1]


def test_a_failing_on_tick_hook_does_not_stop_the_due_jobs(
    mariadb_client: MariaDBClientBase, caplog: pytest.LogCaptureFixture
) -> None:
    # Given a Tick whose on_tick hook raises
    calls: list[str] = []

    def broken_hook(now: datetime, overdue: list[OverdueJob]) -> None:
        raise RuntimeError("hook broke")

    clock = _Clock()
    tick = Tick(
        [Step("pricing_refresh", hourly(), lambda: calls.append("pricing_refresh"))],
        mariadb_client,
        clock,
        on_tick=broken_hook,
    )

    # When the Tick runs
    with caplog.at_level(logging.ERROR):
        _tick_at(tick, clock, _utc(2026, 12, 7, 10, 5))

    # Then the due job still runs and the hook's error is logged
    assert calls == ["pricing_refresh"]
    assert any("hook broke" in (r.exc_text or "") for r in caplog.records)


@responses.activate
def test_overdue_is_measured_in_utc_across_the_autumn_clock_change(
    mariadb_client: MariaDBClientBase,
) -> None:
    # Given an hourly job failing since its Due Time at 01:00 BST (00:00 UTC) on
    # 25 Oct 2026, the night the clocks go back
    responses.add(responses.POST, TOPIC_URL, status=200)
    _seed_run(mariadb_client, "pricing_refresh", "success", _utc(2026, 10, 24, 23, 5))
    steps = [Step("pricing_refresh", hourly(), _failing("HTTP 503"))]
    clock = _Clock()
    tick = _watched_tick(mariadb_client, steps, clock)

    # When the Tick runs through the repeated 01:00 hour to 01:55 GMT
    _tick_every_ten_minutes(
        tick, clock, _utc(2026, 10, 25, 0, 5), _utc(2026, 10, 25, 1, 55)
    )

    # Then nothing is pushed until 02:05 GMT, two real hours after the Due Time
    assert _titles() == []
    _tick_at(tick, clock, _utc(2026, 10, 25, 2, 5))
    assert _titles() == ["octopus-app: jobs overdue"]
