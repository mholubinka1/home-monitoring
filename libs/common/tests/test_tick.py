import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pytest

from common.mariadb.client import MariaDBClientBase
from common.mariadb.model import job_run
from common.tick import (
    NOTHING_TO_DO,
    Step,
    Tick,
    daily_at,
    every_hours,
    every_tick,
    hourly,
    next_tick_after,
)


class _Clock:
    """A clock the test moves to each tick's instant."""

    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


def _utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)  # type: ignore[misc]


_LONDON = ZoneInfo("Europe/London")


def _london(*args: int) -> datetime:
    return datetime(*args, tzinfo=_LONDON)  # type: ignore[misc]


def _logging_step(name: str, calls: list[str], due: Callable) -> Step:
    return Step(name=name, due=due, run=lambda: calls.append(name))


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


def _runs(mariadb_client: MariaDBClientBase, name: str) -> list[tuple[str, datetime]]:
    with mariadb_client.session_read_scope() as session:
        rows = (
            session.query(job_run)
            .filter_by(job_name=name)
            .order_by(job_run.ran_at, job_run.id)
            .all()
        )
        return [(row.status, row.ran_at) for row in rows]


def _tick_at(tick: Tick, clock: _Clock, now: datetime) -> None:
    """Ticks as production does: with the instant as aware UTC."""
    now = now.astimezone(UTC)
    clock.now = now
    worker = tick.tick(now)
    if worker is not None:
        worker.join(timeout=10)


def test_an_hourly_step_last_successful_in_the_previous_hour_runs_and_is_recorded_at_the_tick(
    mariadb_client: MariaDBClientBase,
) -> None:
    calls: list[str] = []
    clock = _Clock()
    _seed_run(mariadb_client, "pricing_refresh", "success", _utc(2026, 12, 3, 18, 5))
    tick = Tick(
        [_logging_step("pricing_refresh", calls, hourly())], mariadb_client, clock
    )

    _tick_at(tick, clock, _utc(2026, 12, 3, 19, 5))

    assert calls == ["pricing_refresh"]
    assert _runs(mariadb_client, "pricing_refresh") == [
        ("success", datetime(2026, 12, 3, 18, 5)),
        ("success", datetime(2026, 12, 3, 19, 5)),
    ]


def test_an_hourly_step_that_already_succeeded_this_hour_does_not_run_again(
    mariadb_client: MariaDBClientBase,
) -> None:
    calls: list[str] = []
    clock = _Clock()
    _seed_run(mariadb_client, "pricing_refresh", "success", _utc(2026, 12, 3, 19, 5))
    tick = Tick(
        [_logging_step("pricing_refresh", calls, hourly())], mariadb_client, clock
    )

    _tick_at(tick, clock, _utc(2026, 12, 3, 19, 15))

    assert not calls
    assert len(_runs(mariadb_client, "pricing_refresh")) == 1


def test_an_hourly_step_that_failed_this_hour_runs_again_at_the_next_tick(
    mariadb_client: MariaDBClientBase,
) -> None:
    calls: list[str] = []
    clock = _Clock()
    _seed_run(mariadb_client, "pricing_refresh", "success", _utc(2026, 12, 3, 18, 5))
    _seed_run(mariadb_client, "pricing_refresh", "failure", _utc(2026, 12, 3, 19, 5))
    tick = Tick(
        [_logging_step("pricing_refresh", calls, hourly())], mariadb_client, clock
    )

    _tick_at(tick, clock, _utc(2026, 12, 3, 19, 15))

    assert calls == ["pricing_refresh"]
    assert _runs(mariadb_client, "pricing_refresh")[-1] == (
        "success",
        datetime(2026, 12, 3, 19, 15),
    )


def test_a_daily_step_that_succeeded_after_four_local_does_not_run_on_a_restart_tick(
    mariadb_client: MariaDBClientBase,
) -> None:
    calls: list[str] = []
    clock = _Clock()
    _seed_run(mariadb_client, "prune_old_data", "success", _london(2026, 7, 14, 4, 5))
    tick = Tick(
        [_logging_step("prune_old_data", calls, daily_at(time(4, 0)))],
        mariadb_client,
        clock,
    )

    _tick_at(tick, clock, _london(2026, 7, 14, 4, 25))

    assert not calls


def test_a_daily_step_with_no_success_since_four_local_runs_at_the_next_tick(
    mariadb_client: MariaDBClientBase,
) -> None:
    calls: list[str] = []
    clock = _Clock()
    # 03:30 BST is 02:30 UTC: before 04:00 local, though after 04:00 UTC the day before.
    _seed_run(mariadb_client, "prune_old_data", "success", _london(2026, 7, 14, 3, 30))
    tick = Tick(
        [_logging_step("prune_old_data", calls, daily_at(time(4, 0)))],
        mariadb_client,
        clock,
    )

    _tick_at(tick, clock, _london(2026, 7, 14, 4, 25))

    assert calls == ["prune_old_data"]


def test_steps_every_four_hours_are_due_at_local_eight_but_not_again_at_nine(
    mariadb_client: MariaDBClientBase,
) -> None:
    calls: list[str] = []
    clock = _Clock()
    for name in ("consumption_refresh", "pricing_refresh"):
        _seed_run(mariadb_client, name, "success", _london(2026, 7, 14, 6, 5))
    tick = Tick(
        [
            _logging_step("consumption_refresh", calls, every_hours(4)),
            _logging_step("pricing_refresh", calls, every_hours(4)),
        ],
        mariadb_client,
        clock,
    )

    _tick_at(tick, clock, _london(2026, 7, 14, 8, 5))
    assert calls == ["consumption_refresh", "pricing_refresh"]

    _tick_at(tick, clock, _london(2026, 7, 14, 9, 5))
    assert calls == ["consumption_refresh", "pricing_refresh"]


def test_an_every_tick_step_with_nothing_to_do_runs_and_records_no_row(
    mariadb_client: MariaDBClientBase,
) -> None:
    calls: list[str] = []
    clock = _Clock()

    def check_day_ahead() -> object:
        calls.append("day_ahead_forecast")
        return NOTHING_TO_DO

    tick = Tick(
        [Step(name="day_ahead_forecast", due=every_tick(), run=check_day_ahead)],
        mariadb_client,
        clock,
    )

    _tick_at(tick, clock, _utc(2026, 12, 3, 19, 5))
    _tick_at(tick, clock, _utc(2026, 12, 3, 19, 15))

    assert calls == ["day_ahead_forecast", "day_ahead_forecast"]
    assert _runs(mariadb_client, "day_ahead_forecast") == []


def test_due_steps_run_in_the_order_they_are_listed(
    mariadb_client: MariaDBClientBase,
) -> None:
    calls: list[str] = []
    clock = _Clock()
    tick = Tick(
        [
            _logging_step(name, calls, hourly())
            for name in ("agile_forecast_refresh", "cost_forecast_refresh", "a_last")
        ],
        mariadb_client,
        clock,
    )

    _tick_at(tick, clock, _utc(2026, 12, 3, 19, 5))

    assert calls == ["agile_forecast_refresh", "cost_forecast_refresh", "a_last"]


def test_hourly_steps_run_in_both_of_the_autumn_clock_changes_repeated_one_oclock_hours(
    mariadb_client: MariaDBClientBase,
) -> None:
    calls: list[str] = []
    clock = _Clock()
    tick = Tick(
        [
            _logging_step("room_forecast_refresh", calls, hourly()),
            _logging_step("consumption_refresh", calls, every_hours(1)),
        ],
        mariadb_client,
        clock,
    )

    # 25 Oct 2026: 01:05 BST is 00:05 UTC, then 01:05 GMT is 01:05 UTC.
    _tick_at(tick, clock, _utc(2026, 10, 25, 0, 5))
    _tick_at(tick, clock, _utc(2026, 10, 25, 1, 5))

    assert calls == ["room_forecast_refresh", "consumption_refresh"] * 2


def test_hourly_steps_run_once_either_side_of_the_spring_clock_changes_skipped_hour(
    mariadb_client: MariaDBClientBase,
) -> None:
    calls: list[str] = []
    clock = _Clock()
    tick = Tick(
        [
            _logging_step("room_forecast_refresh", calls, hourly()),
            _logging_step("consumption_refresh", calls, every_hours(1)),
        ],
        mariadb_client,
        clock,
    )

    # 29 Mar 2026: 00:05 GMT is 00:05 UTC; 02:05 BST is 01:05 UTC (01:xx local never happens).
    _tick_at(tick, clock, _london(2026, 3, 29, 0, 5))
    _tick_at(tick, clock, _london(2026, 3, 29, 2, 5))
    _tick_at(tick, clock, _london(2026, 3, 29, 2, 15))

    assert calls == ["room_forecast_refresh", "consumption_refresh"] * 2


def _failing_step(name: str, calls: list[str]) -> Step:
    def fail() -> None:
        calls.append(name)
        raise RuntimeError("Octopus API unavailable")

    return Step(name=name, due=hourly(), run=fail)


def test_a_retry_that_finishes_after_the_hour_is_stamped_when_it_started_and_runs_again(
    mariadb_client: MariaDBClientBase,
) -> None:
    calls: list[str] = []
    clock = _Clock()

    def slow_pricing() -> None:
        calls.append("pricing_refresh")
        clock.now += timedelta(minutes=7)  # 18:55 -> 19:02 while it runs

    tick = Tick(
        [Step(name="pricing_refresh", due=hourly(), run=slow_pricing)],
        mariadb_client,
        clock,
    )

    _tick_at(tick, clock, _utc(2026, 12, 3, 18, 55))
    _tick_at(tick, clock, _utc(2026, 12, 3, 19, 5))

    assert calls == ["pricing_refresh", "pricing_refresh"]
    assert _runs(mariadb_client, "pricing_refresh")[0] == (
        "success",
        datetime(2026, 12, 3, 18, 55),
    )


def test_a_dependent_reached_after_the_hour_waits_for_its_need_to_run_for_that_hour(
    mariadb_client: MariaDBClientBase,
) -> None:
    calls: list[str] = []
    clock = _Clock()

    def slow_agile() -> None:
        calls.append("agile_forecast_refresh")
        clock.now += timedelta(minutes=7)  # 18:55 -> 19:02 while it runs

    tick = Tick(
        [
            Step(name="agile_forecast_refresh", due=hourly(), run=slow_agile),
            Step(
                name="cost_forecast_refresh",
                due=hourly(),
                run=lambda: calls.append("cost_forecast_refresh"),
                needs=("agile_forecast_refresh",),
            ),
        ],
        mariadb_client,
        clock,
    )

    _tick_at(tick, clock, _utc(2026, 12, 3, 18, 55))
    _tick_at(tick, clock, _utc(2026, 12, 3, 19, 5))

    assert calls == [
        "agile_forecast_refresh",
        "agile_forecast_refresh",
        "cost_forecast_refresh",
    ]
    assert _runs(mariadb_client, "cost_forecast_refresh")[0] == (
        "skipped",
        datetime(2026, 12, 3, 19, 2),
    )


def test_a_failing_step_is_recorded_with_its_error_and_logged_with_its_name(
    mariadb_client: MariaDBClientBase, caplog: pytest.LogCaptureFixture
) -> None:
    calls: list[str] = []
    clock = _Clock()
    tick = Tick([_failing_step("pricing_refresh", calls)], mariadb_client, clock)

    with caplog.at_level(logging.ERROR):
        _tick_at(tick, clock, _utc(2026, 12, 3, 19, 5))

    with mariadb_client.session_read_scope() as session:
        errors = [row.error_message for row in session.query(job_run).all()]
    assert errors == ["Octopus API unavailable"]
    assert any(
        record.levelno == logging.ERROR
        and "pricing_refresh" in record.getMessage()
        and record.exc_info is not None
        for record in caplog.records
    )


def test_a_step_whose_need_failed_records_skipped_and_stays_due(
    mariadb_client: MariaDBClientBase,
) -> None:
    calls: list[str] = []
    clock = _Clock()
    tick = Tick(
        [
            _failing_step("heating_hour_refresh", calls),
            Step(
                name="room_forecast_refresh",
                due=hourly(),
                run=lambda: calls.append("room_forecast_refresh"),
                needs=("heating_hour_refresh",),
            ),
        ],
        mariadb_client,
        clock,
    )

    _tick_at(tick, clock, _utc(2026, 12, 3, 19, 5))

    assert calls == ["heating_hour_refresh"]
    assert _runs(mariadb_client, "room_forecast_refresh") == [
        ("skipped", datetime(2026, 12, 3, 19, 5))
    ]


def _dependent_steps(calls: list[str]) -> list[Step]:
    return [
        _logging_step("heating_hour_refresh", calls, hourly()),
        Step(
            name="room_forecast_refresh",
            due=hourly(),
            run=lambda: calls.append("room_forecast_refresh"),
            needs=("heating_hour_refresh",),
        ),
    ]


def test_a_skipped_step_runs_in_the_same_pass_once_its_need_succeeds(
    mariadb_client: MariaDBClientBase,
) -> None:
    calls: list[str] = []
    clock = _Clock()
    _seed_run(
        mariadb_client, "heating_hour_refresh", "failure", _utc(2026, 12, 3, 19, 5)
    )
    _seed_run(
        mariadb_client, "room_forecast_refresh", "skipped", _utc(2026, 12, 3, 19, 5)
    )
    tick = Tick(_dependent_steps(calls), mariadb_client, clock)

    _tick_at(tick, clock, _utc(2026, 12, 3, 19, 15))

    assert calls == ["heating_hour_refresh", "room_forecast_refresh"]
    assert _runs(mariadb_client, "room_forecast_refresh")[-1] == (
        "success",
        datetime(2026, 12, 3, 19, 15),
    )


def test_only_the_failed_dependent_runs_when_its_need_already_succeeded_this_hour(
    mariadb_client: MariaDBClientBase,
) -> None:
    calls: list[str] = []
    clock = _Clock()
    _seed_run(
        mariadb_client, "heating_hour_refresh", "success", _utc(2026, 12, 3, 19, 5)
    )
    _seed_run(
        mariadb_client, "room_forecast_refresh", "failure", _utc(2026, 12, 3, 19, 5)
    )
    tick = Tick(_dependent_steps(calls), mariadb_client, clock)

    _tick_at(tick, clock, _utc(2026, 12, 3, 19, 15))

    assert calls == ["room_forecast_refresh"]


class _BlockingStep:
    """A step's run that holds the Worker until the test releases it."""

    def __init__(self) -> None:
        self.started = threading.Event()
        self.release = threading.Event()

    def __call__(self) -> None:
        self.started.set()
        self.release.wait(timeout=10)


def test_a_tick_that_finds_the_worker_busy_hands_nothing_over_and_warns(
    mariadb_client: MariaDBClientBase, caplog: pytest.LogCaptureFixture
) -> None:
    calls: list[str] = []
    clock = _Clock()
    pricing = _BlockingStep()
    tick = Tick(
        [
            Step(name="pricing_refresh", due=hourly(), run=pricing),
            _logging_step("agile_forecast_refresh", calls, every_tick()),
        ],
        mariadb_client,
        clock,
    )
    clock.now = _utc(2026, 12, 3, 19, 5)
    worker = tick.tick(clock.now)
    assert pricing.started.wait(timeout=10)

    with caplog.at_level(logging.WARNING):
        busy = tick.tick(_utc(2026, 12, 3, 19, 15))
    pricing.release.set()
    assert worker is not None
    worker.join(timeout=10)

    assert busy is None
    assert calls == ["agile_forecast_refresh"]
    assert any(
        record.levelno == logging.WARNING and "pricing_refresh" in record.getMessage()
        for record in caplog.records
    )


def test_a_step_submitted_while_the_worker_is_busy_is_not_run_and_warns(
    mariadb_client: MariaDBClientBase, caplog: pytest.LogCaptureFixture
) -> None:
    clock = _Clock()
    pricing = _BlockingStep()
    backfill_calls: list[str] = []
    tick = Tick(
        [Step(name="pricing_refresh", due=hourly(), run=pricing)],
        mariadb_client,
        clock,
    )
    clock.now = _utc(2026, 12, 3, 19, 5)
    worker = tick.tick(clock.now)
    assert pricing.started.wait(timeout=10)

    with caplog.at_level(logging.WARNING):
        submitted = tick.submit(
            _logging_step("yearly_comparison_backfill", backfill_calls, every_tick())
        )
    pricing.release.set()
    assert worker is not None
    worker.join(timeout=10)

    assert submitted is None
    assert not backfill_calls
    assert any(
        record.levelno == logging.WARNING
        and "yearly_comparison_backfill" in record.getMessage()
        for record in caplog.records
    )


def test_a_step_submitted_at_startup_holds_off_the_next_tick_and_is_recorded(
    mariadb_client: MariaDBClientBase,
) -> None:
    calls: list[str] = []
    clock = _Clock()
    backfill = _BlockingStep()
    tick = Tick(
        [_logging_step("pricing_refresh", calls, hourly())], mariadb_client, clock
    )
    clock.now = _utc(2026, 12, 3, 19, 2)

    worker = tick.submit(
        Step(name="yearly_comparison_backfill", due=every_tick(), run=backfill)
    )
    assert backfill.started.wait(timeout=10)
    busy = tick.tick(_utc(2026, 12, 3, 19, 5))
    backfill.release.set()
    assert worker is not None
    worker.join(timeout=10)

    assert busy is None
    assert not calls
    assert _runs(mariadb_client, "yearly_comparison_backfill") == [
        ("success", datetime(2026, 12, 3, 19, 2))
    ]


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (_utc(2026, 12, 3, 19, 7, 12), _utc(2026, 12, 3, 19, 15)),
        (_utc(2026, 12, 3, 19, 55), _utc(2026, 12, 3, 20, 5)),
        (_utc(2026, 12, 3, 23, 58), _utc(2026, 12, 4, 0, 5)),
        # 25 Oct 2026: 01:58 BST, then 01:05 GMT.
        (_utc(2026, 10, 25, 0, 58), _utc(2026, 10, 25, 1, 5)),
        # 29 Mar 2026: 00:58 GMT, then 02:05 BST.
        (_utc(2026, 3, 29, 0, 58), _utc(2026, 3, 29, 1, 5)),
    ],
)
def test_the_next_tick_is_the_next_five_past_a_ten_minute_mark(
    now: datetime, expected: datetime
) -> None:
    assert next_tick_after(now) == expected


class _StoreThatLosesItsConnectionOnce:
    """The test MariaDB, except the first job_run write fails."""

    def __init__(self, mariadb_client: MariaDBClientBase) -> None:
        self._mariadb_client = mariadb_client
        self._failed = False

    def latest_successes(self, job_names: list[str]) -> dict[str, datetime]:
        return self._mariadb_client.latest_successes(job_names)

    def record_job_run(self, job_name: str, status: str, **kwargs: object) -> None:
        if not self._failed:
            self._failed = True
            raise ConnectionError("MariaDB connection lost")
        self._mariadb_client.record_job_run(job_name, status, **kwargs)  # type: ignore[arg-type]


def test_a_pass_that_cannot_record_its_run_is_logged_and_the_next_tick_runs_normally(
    mariadb_client: MariaDBClientBase, caplog: pytest.LogCaptureFixture
) -> None:
    calls: list[str] = []
    clock = _Clock()
    tick = Tick(
        [_logging_step("pricing_refresh", calls, hourly())],
        _StoreThatLosesItsConnectionOnce(mariadb_client),
        clock,
    )

    with caplog.at_level(logging.ERROR):
        _tick_at(tick, clock, _utc(2026, 12, 3, 19, 5))
    _tick_at(tick, clock, _utc(2026, 12, 3, 19, 15))

    assert calls == ["pricing_refresh", "pricing_refresh"]
    assert any(record.levelno == logging.ERROR for record in caplog.records)
    assert _runs(mariadb_client, "pricing_refresh") == [
        ("success", datetime(2026, 12, 3, 19, 15))
    ]


class _StopLoop(Exception):
    pass


def test_the_loop_sleeps_until_each_five_past_mark_and_ticks_there(
    mariadb_client: MariaDBClientBase,
) -> None:
    clock = _Clock()
    clock.now = _utc(2026, 12, 3, 19, 7, 12)
    ticked_at: list[datetime] = []
    ticked = threading.Event()
    sleeps: list[float] = []

    def record_tick() -> None:
        ticked_at.append(clock.now)
        ticked.set()

    def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 2:
            raise _StopLoop
        clock.now += timedelta(seconds=seconds)

    tick = Tick(
        [Step(name="day_ahead_forecast", due=every_tick(), run=record_tick)],
        mariadb_client,
        clock,
    )

    with pytest.raises(_StopLoop):
        tick.run_forever(fake_sleep)
    assert ticked.wait(timeout=10)

    assert sleeps == [468.0, 600.0]
    assert ticked_at == [_utc(2026, 12, 3, 19, 15)]


class _StoreThatCannotReadOnce:
    """The test MariaDB, except the first read of last successes fails."""

    def __init__(self, mariadb_client: MariaDBClientBase) -> None:
        self._mariadb_client = mariadb_client
        self._failed = False

    def latest_successes(self, job_names: list[str]) -> dict[str, datetime]:
        if not self._failed:
            self._failed = True
            raise ConnectionError("MariaDB connection lost")
        return self._mariadb_client.latest_successes(job_names)

    def record_job_run(self, job_name: str, status: str, **kwargs: object) -> None:
        self._mariadb_client.record_job_run(job_name, status, **kwargs)  # type: ignore[arg-type]


def test_the_loop_survives_a_tick_that_cannot_read_job_run_and_ticks_again(
    mariadb_client: MariaDBClientBase, caplog: pytest.LogCaptureFixture
) -> None:
    clock = _Clock()
    clock.now = _utc(2026, 12, 3, 19, 7, 12)
    ticked = threading.Event()
    sleeps: list[float] = []

    def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)
        if len(sleeps) == 3:
            raise _StopLoop
        clock.now += timedelta(seconds=seconds)

    tick = Tick(
        [Step(name="day_ahead_forecast", due=every_tick(), run=ticked.set)],
        _StoreThatCannotReadOnce(mariadb_client),
        clock,
    )

    with caplog.at_level(logging.ERROR), pytest.raises(_StopLoop):
        tick.run_forever(fake_sleep)

    assert ticked.wait(timeout=10)
    assert any(record.levelno == logging.ERROR for record in caplog.records)
