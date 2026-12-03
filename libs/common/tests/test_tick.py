from collections.abc import Callable
from datetime import UTC, datetime, time
from zoneinfo import ZoneInfo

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
