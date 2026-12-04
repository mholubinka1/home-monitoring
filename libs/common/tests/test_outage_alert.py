"""The Outage Alert: one ntfy push when a Tick job is Overdue (its Due Time as at
2 hours ago still has no success), and one recovered notice when none is left
(spec: feature-outage-alert, ADR-0046).

Driven through a real Tick at chosen instants, with job_run in the test database,
the alert's check as the Tick's on_tick hook, and ntfy captured by responses."""

import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime, time, timedelta

import pytest
import responses

from common.mariadb.client import MariaDBClientBase
from common.mariadb.model import job_run
from common.ntfy import NtfyClient, QuietHours
from common.outage_alert import OutageAlert
from common.tick import NOTHING_TO_DO, OverdueJob, Step, Tick, daily_at, hourly

TOPIC_URL = "https://ntfy.sh/home-monitoring-outage-alert-test"
TEN_MINUTES = timedelta(minutes=10)
# Local time equals UTC on these December dates.
NIGHT = QuietHours(start=time(22, 0), end=time(8, 0))


class _Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


def _utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)  # type: ignore[misc]


def _seed_run(
    mariadb_client: MariaDBClientBase,
    name: str,
    status: str,
    ran_at: datetime,
    error: str | None = None,
) -> None:
    with mariadb_client.session_write_scope() as session:
        session.add(
            job_run(
                job_name=name,
                status=status,
                ran_at=ran_at.astimezone(UTC).replace(tzinfo=None),
                error_message=error,
            )
        )


def _failing(error: str) -> Callable[[], None]:
    def run() -> None:
        raise RuntimeError(error)

    return run


def _watched_tick(
    mariadb_client: MariaDBClientBase,
    steps: list[Step],
    clock: _Clock,
    quiet_hours: QuietHours | None = None,
) -> Tick:
    alert = OutageAlert("octopus-app", NtfyClient(TOPIC_URL), quiet_hours)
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


def _fails_until(clock: _Clock, first_success: datetime) -> Callable[[], None]:
    def run() -> None:
        if clock.now < first_success:
            raise RuntimeError("HTTP 503")

    return run


@responses.activate
def test_a_job_that_joins_an_open_outage_appears_in_the_next_reminder(
    mariadb_client: MariaDBClientBase,
) -> None:
    # Given pricing failing since its 10:00 Due Time (pushed at 12:05), and
    # consumption failing since its 11:00 Due Time (Overdue from 13:05)
    responses.add(responses.POST, TOPIC_URL, status=200)
    _seed_run(mariadb_client, "pricing_refresh", "success", _utc(2026, 12, 7, 9, 5))
    _seed_run(
        mariadb_client, "consumption_refresh", "success", _utc(2026, 12, 7, 10, 5)
    )
    clock = _Clock()
    steps = [
        Step("pricing_refresh", hourly(), _failing("HTTP 503")),
        Step(
            "consumption_refresh",
            hourly(),
            _fails_until(clock, _utc(2026, 12, 8, 0, 0)),
        ),
    ]
    tick = _watched_tick(mariadb_client, steps, clock)

    # When the Tick runs every ten minutes from 10:05 to 15:05
    _tick_every_ten_minutes(
        tick, clock, _utc(2026, 12, 7, 10, 5), _utc(2026, 12, 7, 15, 5)
    )

    # Then nothing is pushed when consumption joins, and the 15:05 reminder
    # lists both jobs
    assert _titles() == ["octopus-app: jobs overdue", "octopus-app: jobs still overdue"]
    assert _bodies()[0] == "pricing_refresh: failing (HTTP 503)"
    assert _bodies()[1] == (
        "pricing_refresh: failing (HTTP 503)\nconsumption_refresh: failing (HTTP 503)"
    )


@responses.activate
def test_a_reminder_comes_three_hours_after_the_last_push_and_not_before(
    mariadb_client: MariaDBClientBase,
) -> None:
    # Given an outage pushed at 12:05 that stays open
    responses.add(responses.POST, TOPIC_URL, status=200)
    _seed_run(mariadb_client, "pricing_refresh", "success", _utc(2026, 12, 7, 9, 5))
    steps = [Step("pricing_refresh", hourly(), _failing("HTTP 503"))]
    clock = _Clock()
    tick = _watched_tick(mariadb_client, steps, clock)

    # When the Tick runs every ten minutes to 14:55
    _tick_every_ten_minutes(
        tick, clock, _utc(2026, 12, 7, 10, 5), _utc(2026, 12, 7, 14, 55)
    )

    # Then only the open push has gone, and at 15:05 a reminder follows
    assert _titles() == ["octopus-app: jobs overdue"]
    _tick_at(tick, clock, _utc(2026, 12, 7, 15, 5))
    assert _titles() == ["octopus-app: jobs overdue", "octopus-app: jobs still overdue"]
    assert responses.calls[1].request.headers["Priority"] == "high"


@responses.activate
def test_an_outage_that_opens_and_heals_inside_quiet_hours_sends_nothing(
    mariadb_client: MariaDBClientBase,
) -> None:
    # Given a job failing since its 21:00 Due Time (Overdue at 23:05) that
    # succeeds from 01:55, with quiet hours 22:00-08:00
    responses.add(responses.POST, TOPIC_URL, status=200)
    _seed_run(mariadb_client, "pricing_refresh", "success", _utc(2026, 12, 7, 20, 5))
    clock = _Clock()
    steps = [
        Step("pricing_refresh", hourly(), _fails_until(clock, _utc(2026, 12, 8, 1, 55)))
    ]
    tick = _watched_tick(mariadb_client, steps, clock, NIGHT)

    # When the Tick runs every ten minutes until 08:15
    _tick_every_ten_minutes(
        tick, clock, _utc(2026, 12, 7, 21, 5), _utc(2026, 12, 8, 8, 15)
    )

    # Then nothing is ever sent
    assert _titles() == []


@responses.activate
def test_a_recovery_in_quiet_hours_is_announced_at_8_and_measured_to_the_recovery(
    mariadb_client: MariaDBClientBase,
) -> None:
    # Given a job failing since its 19:00 Due Time (pushed at 21:05) that
    # succeeds from 01:55, so the 02:05 Tick sees nothing Overdue
    responses.add(responses.POST, TOPIC_URL, status=200)
    _seed_run(mariadb_client, "pricing_refresh", "success", _utc(2026, 12, 7, 18, 5))
    clock = _Clock()
    steps = [
        Step("pricing_refresh", hourly(), _fails_until(clock, _utc(2026, 12, 8, 1, 55)))
    ]
    tick = _watched_tick(mariadb_client, steps, clock, NIGHT)

    # When the Tick runs every ten minutes from 19:05 to 07:55
    _tick_every_ten_minutes(
        tick, clock, _utc(2026, 12, 7, 19, 5), _utc(2026, 12, 8, 7, 55)
    )

    # Then only the open push has gone; at 08:05 the recovered notice measures
    # the outage from 19:00 to 02:05
    assert _titles() == ["octopus-app: jobs overdue"]
    _tick_at(tick, clock, _utc(2026, 12, 8, 8, 5))
    assert _titles() == ["octopus-app: jobs overdue", "octopus-app: jobs recovered"]
    assert "7 hours 5 minutes" in _bodies()[1]


@responses.activate
def test_an_outage_still_open_when_quiet_hours_end_is_pushed_at_8_05(
    mariadb_client: MariaDBClientBase,
) -> None:
    # Given a job failing since its 21:00 Due Time (Overdue from 23:05)
    responses.add(responses.POST, TOPIC_URL, status=200)
    _seed_run(mariadb_client, "pricing_refresh", "success", _utc(2026, 12, 7, 20, 5))
    steps = [Step("pricing_refresh", hourly(), _failing("HTTP 503"))]
    clock = _Clock()
    tick = _watched_tick(mariadb_client, steps, clock, NIGHT)

    # When the Tick runs every ten minutes to 07:55
    _tick_every_ten_minutes(
        tick, clock, _utc(2026, 12, 7, 21, 5), _utc(2026, 12, 8, 7, 55)
    )

    # Then nothing is sent until one open push at 08:05
    assert _titles() == []
    _tick_at(tick, clock, _utc(2026, 12, 8, 8, 5))
    assert _titles() == ["octopus-app: jobs overdue"]


@responses.activate
def test_a_push_that_fails_is_sent_at_the_next_tick(
    mariadb_client: MariaDBClientBase,
) -> None:
    # Given ntfy fails once, then accepts
    responses.add(responses.POST, TOPIC_URL, status=500)
    responses.add(responses.POST, TOPIC_URL, status=200)
    _seed_run(mariadb_client, "pricing_refresh", "success", _utc(2026, 12, 7, 9, 5))
    steps = [Step("pricing_refresh", hourly(), _failing("HTTP 503"))]
    clock = _Clock()
    tick = _watched_tick(mariadb_client, steps, clock)

    # When a job is Overdue at 12:05 and the Tick runs again at 12:15 and 12:25
    _tick_every_ten_minutes(
        tick, clock, _utc(2026, 12, 7, 10, 5), _utc(2026, 12, 7, 12, 25)
    )

    # Then the open push is attempted at 12:05 and delivered at 12:15, once
    assert _titles() == ["octopus-app: jobs overdue", "octopus-app: jobs overdue"]


def _day_ahead_missed_on_7_december(clock: _Clock) -> Step:
    """The Day-Ahead Forecast: fails from 00:00 to 01:00 local on 7 Dec, finds
    nothing to do for the rest of that day, and succeeds the next midnight."""

    def run() -> object:
        if clock.now >= _utc(2026, 12, 8, 0, 0):
            return None
        if clock.now.hour == 0:
            raise RuntimeError("Day-ahead forecast not calculated")
        return NOTHING_TO_DO

    return Step("day_ahead_forecast", daily_at(time(0, 0)), run, remind=False)


@responses.activate
def test_a_missed_day_ahead_forecast_on_its_own_is_pushed_once_and_never_reminded(
    mariadb_client: MariaDBClientBase,
) -> None:
    # Given the Day-Ahead Forecast missed on 7 Dec (Overdue from 02:05, pushed
    # at 08:05 after quiet hours)
    responses.add(responses.POST, TOPIC_URL, status=200)
    _seed_run(mariadb_client, "day_ahead_forecast", "success", _utc(2026, 12, 6, 0, 5))
    clock = _Clock()
    tick = _watched_tick(
        mariadb_client, [_day_ahead_missed_on_7_december(clock)], clock, NIGHT
    )

    # When the Tick runs every ten minutes until 21:55
    _tick_every_ten_minutes(
        tick, clock, _utc(2026, 12, 7, 0, 5), _utc(2026, 12, 7, 21, 55)
    )

    # Then only the 08:05 push is sent
    assert _titles() == ["octopus-app: jobs overdue"]
    assert _bodies() == [
        "day_ahead_forecast: failing (Day-ahead forecast not calculated)"
    ]


@responses.activate
def test_a_reminder_lists_the_missed_day_ahead_forecast_when_another_job_is_overdue(
    mariadb_client: MariaDBClientBase,
) -> None:
    # Given the Day-Ahead Forecast failed at 00:55 on 7 Dec (pushed at 08:05),
    # and pricing failing since its 09:00 Due Time (Overdue from 11:05)
    responses.add(responses.POST, TOPIC_URL, status=200)
    _seed_run(mariadb_client, "day_ahead_forecast", "success", _utc(2026, 12, 6, 0, 5))
    _seed_run(
        mariadb_client,
        "day_ahead_forecast",
        "failure",
        _utc(2026, 12, 7, 0, 55),
        "Day-ahead forecast not calculated",
    )
    _seed_run(mariadb_client, "pricing_refresh", "success", _utc(2026, 12, 7, 8, 5))
    clock = _Clock()
    steps = [
        _day_ahead_missed_on_7_december(clock),
        Step("pricing_refresh", hourly(), _failing("HTTP 503")),
    ]
    tick = _watched_tick(mariadb_client, steps, clock, NIGHT)

    # When the Tick runs every ten minutes until 11:05
    _tick_every_ten_minutes(
        tick, clock, _utc(2026, 12, 7, 8, 5), _utc(2026, 12, 7, 11, 5)
    )

    # Then the 11:05 reminder lists both
    assert _titles() == ["octopus-app: jobs overdue", "octopus-app: jobs still overdue"]
    assert _bodies()[1] == (
        "day_ahead_forecast: failing (Day-ahead forecast not calculated)\n"
        "pricing_refresh: failing (HTTP 503)"
    )


@responses.activate
def test_a_day_ahead_only_outage_recovers_the_next_night_with_the_notice_held_to_8(
    mariadb_client: MariaDBClientBase,
) -> None:
    # Given the Day-Ahead Forecast missed on 7 Dec (pushed at 08:05) and
    # calculated at 00:05 on 8 Dec
    responses.add(responses.POST, TOPIC_URL, status=200)
    _seed_run(mariadb_client, "day_ahead_forecast", "success", _utc(2026, 12, 6, 0, 5))
    clock = _Clock()
    tick = _watched_tick(
        mariadb_client, [_day_ahead_missed_on_7_december(clock)], clock, NIGHT
    )

    # When the Tick runs every ten minutes until 07:55 on 8 Dec
    _tick_every_ten_minutes(
        tick, clock, _utc(2026, 12, 7, 0, 5), _utc(2026, 12, 8, 7, 55)
    )

    # Then the recovered notice waits for the 08:05 Tick
    assert _titles() == ["octopus-app: jobs overdue"]
    _tick_at(tick, clock, _utc(2026, 12, 8, 8, 5))
    assert _titles() == ["octopus-app: jobs overdue", "octopus-app: jobs recovered"]


@responses.activate
def test_a_failure_with_no_message_is_listed_as_failing_without_empty_brackets(
    mariadb_client: MariaDBClientBase,
) -> None:
    # Given an hourly job failing since 10:05 with an exception that has no message
    responses.add(responses.POST, TOPIC_URL, status=200)
    _seed_run(mariadb_client, "pricing_refresh", "success", _utc(2026, 12, 7, 9, 5))
    steps = [Step("pricing_refresh", hourly(), _failing(""))]
    clock = _Clock()
    tick = _watched_tick(mariadb_client, steps, clock)

    # When it is Overdue at the 12:05 Tick
    _tick_every_ten_minutes(
        tick, clock, _utc(2026, 12, 7, 10, 5), _utc(2026, 12, 7, 12, 5)
    )

    # Then the push lists it as failing, with no empty brackets
    assert _bodies() == ["pricing_refresh: failing"]


@responses.activate
def test_a_url_in_the_error_is_redacted_so_meter_identifiers_stay_off_the_topic(
    mariadb_client: MariaDBClientBase,
) -> None:
    # Given a job failing with an HTTP error that names the request URL
    responses.add(responses.POST, TOPIC_URL, status=200)
    _seed_run(mariadb_client, "consumption_refresh", "success", _utc(2026, 12, 7, 9, 5))
    error = (
        "404 Client Error: Not Found for url: https://api.octopus.energy/v1/"
        "electricity-meter-points/1200000000000/meters/00A0000000/consumption/"
    )
    steps = [Step("consumption_refresh", hourly(), _failing(error))]
    clock = _Clock()
    tick = _watched_tick(mariadb_client, steps, clock)

    # When it is Overdue at the 12:05 Tick
    _tick_every_ten_minutes(
        tick, clock, _utc(2026, 12, 7, 10, 5), _utc(2026, 12, 7, 12, 5)
    )

    # Then the push keeps the cause but not the URL
    assert _bodies() == [
        "consumption_refresh: failing (404 Client Error: Not Found for url: <url>)"
    ]


@responses.activate
def test_a_connection_failure_path_is_redacted_too(
    mariadb_client: MariaDBClientBase,
) -> None:
    # Given a job failing with a connection error that names only the URL path
    responses.add(responses.POST, TOPIC_URL, status=200)
    _seed_run(mariadb_client, "consumption_refresh", "success", _utc(2026, 12, 7, 9, 5))
    error = (
        "Failed to retrieve consumption: HTTPSConnectionPool(host='api.example', "
        "port=443): Max retries exceeded with url: /v1/electricity-meter-points/"
        "1200000000000/meters/00A0000000/consumption/ (Caused by NameResolutionError)."
    )
    steps = [Step("consumption_refresh", hourly(), _failing(error))]
    clock = _Clock()
    tick = _watched_tick(mariadb_client, steps, clock)

    # When it is Overdue at the 12:05 Tick
    _tick_every_ten_minutes(
        tick, clock, _utc(2026, 12, 7, 10, 5), _utc(2026, 12, 7, 12, 5)
    )

    # Then the meter identifiers are not in the push
    assert "1200000000000" not in _bodies()[0]
    assert "00A0000000" not in _bodies()[0]
    assert "with url: <url>" in _bodies()[0]


@responses.activate
def test_a_job_whose_success_lands_mid_check_is_not_listed_as_overdue(
    mariadb_client: MariaDBClientBase, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Given a job that failed from 10:05 and succeeded at 12:04, read by a check
    # whose success snapshot was taken just before that success landed
    responses.add(responses.POST, TOPIC_URL, status=200)
    _seed_run(mariadb_client, "pricing_refresh", "success", _utc(2026, 12, 7, 9, 5))
    _seed_run(mariadb_client, "pricing_refresh", "success", _utc(2026, 12, 7, 12, 4))
    monkeypatch.setattr(
        mariadb_client,
        "latest_successes",
        lambda names: {"pricing_refresh": _utc(2026, 12, 7, 9, 5)},
    )
    clock = _Clock()
    tick = _watched_tick(
        mariadb_client, [Step("pricing_refresh", hourly(), lambda: None)], clock
    )

    # When the Tick runs at 12:05
    _tick_at(tick, clock, _utc(2026, 12, 7, 12, 5))

    # Then nothing is pushed
    assert _titles() == []


@responses.activate
def test_a_reminder_that_fails_is_sent_at_the_next_tick(
    mariadb_client: MariaDBClientBase,
) -> None:
    # Given an outage pushed at 12:05, and ntfy failing the 15:05 reminder once
    responses.add(responses.POST, TOPIC_URL, status=200)
    responses.add(responses.POST, TOPIC_URL, status=500)
    responses.add(responses.POST, TOPIC_URL, status=200)
    _seed_run(mariadb_client, "pricing_refresh", "success", _utc(2026, 12, 7, 9, 5))
    steps = [Step("pricing_refresh", hourly(), _failing("HTTP 503"))]
    clock = _Clock()
    tick = _watched_tick(mariadb_client, steps, clock)

    # When the Tick runs every ten minutes to 15:35
    _tick_every_ten_minutes(
        tick, clock, _utc(2026, 12, 7, 10, 5), _utc(2026, 12, 7, 15, 35)
    )

    # Then the reminder is retried once at 15:15 and not again after
    assert _titles() == [
        "octopus-app: jobs overdue",
        "octopus-app: jobs still overdue",
        "octopus-app: jobs still overdue",
    ]


@responses.activate
def test_a_recovered_notice_that_fails_is_sent_at_the_next_tick(
    mariadb_client: MariaDBClientBase,
) -> None:
    # Given an outage pushed at 12:05 that recovers by 13:15, and ntfy failing
    # the first recovered notice
    responses.add(responses.POST, TOPIC_URL, status=200)
    responses.add(responses.POST, TOPIC_URL, status=500)
    responses.add(responses.POST, TOPIC_URL, status=200)
    _seed_run(mariadb_client, "pricing_refresh", "success", _utc(2026, 12, 7, 9, 5))
    clock = _Clock()
    steps = [
        Step("pricing_refresh", hourly(), _fails_until(clock, _utc(2026, 12, 7, 13, 5)))
    ]
    tick = _watched_tick(mariadb_client, steps, clock)

    # When the Tick runs every ten minutes to 13:45
    _tick_every_ten_minutes(
        tick, clock, _utc(2026, 12, 7, 10, 5), _utc(2026, 12, 7, 13, 45)
    )

    # Then the recovered notice is retried once at 13:25, still measured to 13:15
    assert _titles() == [
        "octopus-app: jobs overdue",
        "octopus-app: jobs recovered",
        "octopus-app: jobs recovered",
    ]
    assert "3 hours 15 minutes" in _bodies()[2]


def _fails_between(
    clock: _Clock, first_failure: datetime, first_success: datetime, error: str
) -> Callable[[], None]:
    def run() -> None:
        if first_failure <= clock.now < first_success:
            raise RuntimeError(error)

    return run


@responses.activate
def test_a_held_recovered_notice_goes_out_before_a_new_outage_opened_overnight(
    mariadb_client: MariaDBClientBase,
) -> None:
    # Given pricing pushed at 21:05 that recovers at 02:05 (held by quiet hours),
    # and consumption failing since its 03:00 Due Time (Overdue from 05:05)
    responses.add(responses.POST, TOPIC_URL, status=200)
    _seed_run(mariadb_client, "pricing_refresh", "success", _utc(2026, 12, 7, 18, 5))
    _seed_run(
        mariadb_client, "consumption_refresh", "success", _utc(2026, 12, 7, 18, 5)
    )
    clock = _Clock()
    steps = [
        Step(
            "pricing_refresh", hourly(), _fails_until(clock, _utc(2026, 12, 8, 1, 55))
        ),
        Step(
            "consumption_refresh",
            hourly(),
            _fails_between(
                clock, _utc(2026, 12, 8, 3, 0), _utc(2026, 12, 8, 8, 5), "down"
            ),
        ),
    ]
    tick = _watched_tick(mariadb_client, steps, clock, NIGHT)

    # When the Tick runs every ten minutes from 19:05 to 08:05
    _tick_every_ten_minutes(
        tick, clock, _utc(2026, 12, 7, 19, 5), _utc(2026, 12, 8, 8, 5)
    )

    # Then at 08:05 the recovered notice goes out first, then the new outage
    assert _titles() == [
        "octopus-app: jobs overdue",
        "octopus-app: jobs recovered",
        "octopus-app: jobs overdue",
    ]
    assert _bodies()[2] == "consumption_refresh: failing (down)"

    # And when consumption succeeds at 08:05, the 08:15 recovered notice measures
    # the second outage from its 03:00 Due Time
    _tick_at(tick, clock, _utc(2026, 12, 8, 8, 15))
    assert _titles()[3] == "octopus-app: jobs recovered"
    assert "5 hours 15 minutes" in _bodies()[3]


@responses.activate
def test_a_missed_day_ahead_forecast_is_overdue_two_hours_after_midnight_in_spring(
    mariadb_client: MariaDBClientBase,
) -> None:
    # Given the Day-Ahead Forecast failing on 29 Mar 2026, the night the clocks
    # go forward at 01:00 GMT (local midnight is 00:00 UTC)
    responses.add(responses.POST, TOPIC_URL, status=200)
    _seed_run(mariadb_client, "day_ahead_forecast", "success", _utc(2026, 3, 28, 0, 5))
    steps = [
        Step(
            "day_ahead_forecast",
            daily_at(time(0, 0)),
            _failing("Day-ahead forecast not calculated"),
            remind=False,
        )
    ]
    clock = _Clock()
    tick = _watched_tick(mariadb_client, steps, clock)

    # When the Tick runs every ten minutes through the skipped hour to 01:55 UTC
    _tick_every_ten_minutes(
        tick, clock, _utc(2026, 3, 29, 0, 5), _utc(2026, 3, 29, 1, 55)
    )

    # Then nothing is pushed until 02:05 UTC (03:05 BST)
    assert _titles() == []
    _tick_at(tick, clock, _utc(2026, 3, 29, 2, 5))
    assert _titles() == ["octopus-app: jobs overdue"]


@responses.activate
def test_a_multi_line_error_stays_on_its_job_line(
    mariadb_client: MariaDBClientBase,
) -> None:
    # Given a job failing with an error that spans lines, as database errors do
    responses.add(responses.POST, TOPIC_URL, status=200)
    _seed_run(mariadb_client, "pricing_refresh", "success", _utc(2026, 12, 7, 9, 5))
    steps = [Step("pricing_refresh", hourly(), _failing("boom\n[SQL: SELECT 1]"))]
    clock = _Clock()
    tick = _watched_tick(mariadb_client, steps, clock)

    # When it is Overdue at the 12:05 Tick
    _tick_every_ten_minutes(
        tick, clock, _utc(2026, 12, 7, 10, 5), _utc(2026, 12, 7, 12, 5)
    )

    # Then its error is on one line, so the list keeps one job per line
    assert _bodies() == ["pricing_refresh: failing (boom [SQL: SELECT 1])"]


@responses.activate
def test_a_new_outage_that_heals_while_a_recovered_notice_is_held_sends_nothing(
    mariadb_client: MariaDBClientBase,
) -> None:
    # Given pricing pushed at 21:05 that recovers at 02:05 (held by quiet hours),
    # and consumption failing only from its 03:00 to its 06:00 Due Time
    responses.add(responses.POST, TOPIC_URL, status=200)
    _seed_run(mariadb_client, "pricing_refresh", "success", _utc(2026, 12, 7, 18, 5))
    _seed_run(
        mariadb_client, "consumption_refresh", "success", _utc(2026, 12, 7, 18, 5)
    )
    clock = _Clock()
    steps = [
        Step(
            "pricing_refresh", hourly(), _fails_until(clock, _utc(2026, 12, 8, 1, 55))
        ),
        Step(
            "consumption_refresh",
            hourly(),
            _fails_between(
                clock, _utc(2026, 12, 8, 3, 0), _utc(2026, 12, 8, 6, 5), "down"
            ),
        ),
    ]
    tick = _watched_tick(mariadb_client, steps, clock, NIGHT)

    # When the Tick runs every ten minutes from 19:05 to 08:15
    _tick_every_ten_minutes(
        tick, clock, _utc(2026, 12, 7, 19, 5), _utc(2026, 12, 8, 8, 15)
    )

    # Then only the first outage is reported, with its own length
    assert _titles() == [
        "octopus-app: jobs overdue",
        "octopus-app: jobs recovered",
    ]
    assert "7 hours 5 minutes" in _bodies()[1]
