import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any, Protocol

from common.local_day import get_local_timezone

# A step returns this to say it checked and had nothing to do: no job_run row.
NOTHING_TO_DO = object()

# A due rule maps an aware `now` to the latest Due Time at or before it, or to
# None when the step is due on every tick. A step is due when it has no success
# or its last success is before the Due Time (a success exactly at it counts).
DueRule = Callable[[datetime], datetime | None]


def hourly() -> DueRule:
    """Due at the top of each UTC hour.

    UTC has no clock changes, so the repeated autumn hour and the hour after
    the spring gap each get their own Due Time.
    """

    def due(now: datetime) -> datetime:
        return now.astimezone(UTC).replace(minute=0, second=0, microsecond=0)

    return due


def every_hours(n: int) -> DueRule:
    """Due at the latest multiple of n hours counted from local midnight.

    n == 1 is hourly(). For larger n the local wall-clock hour is used, so a
    repeated autumn hour shares one Due Time.
    """
    if n == 1:
        return hourly()

    def due(now: datetime) -> datetime:
        local = now.astimezone(get_local_timezone())
        return datetime.combine(
            local.date(), time(local.hour // n * n), tzinfo=local.tzinfo
        )

    return due


def daily_at(at: time) -> DueRule:
    """Due at `at` local time each day: today's if reached, else yesterday's."""

    def due(now: datetime) -> datetime:
        zone = get_local_timezone()
        day = now.astimezone(zone).date()
        candidate = datetime.combine(day, at, tzinfo=zone)
        if candidate > now:
            candidate = datetime.combine(day - timedelta(days=1), at, tzinfo=zone)
        return candidate

    return due


def every_tick() -> DueRule:
    """Due on every tick (no Due Time)."""

    return lambda now: None


@dataclass(frozen=True)
class Step:
    name: str
    due: DueRule
    run: Callable[[], Any]
    needs: Sequence[str] = ()


class _Store(Protocol):
    def latest_successes(self, job_names: Sequence[str]) -> dict[str, datetime]: ...

    def record_job_run(
        self,
        job_name: str,
        status: str,
        error: str | None = None,
        ran_at: datetime | None = None,
    ) -> None: ...


def _is_due(step: Step, now: datetime, last_success: datetime | None) -> bool:
    due_time = step.due(now)
    return due_time is None or last_success is None or last_success < due_time


class Tick:
    def __init__(
        self, steps: Sequence[Step], store: _Store, clock: Callable[[], datetime]
    ) -> None:
        self._steps = list(steps)
        self._store = store
        self._clock = clock

    def tick(self, now: datetime) -> threading.Thread | None:
        last = self._store.latest_successes([s.name for s in self._steps])
        due = [s for s in self._steps if _is_due(s, now, last.get(s.name))]
        if not due:
            return None
        worker = threading.Thread(target=self._work, args=(due,))
        worker.start()
        return worker

    def _work(self, steps: list[Step]) -> None:
        for step in steps:
            try:
                result = step.run()
            except Exception as e:
                self._store.record_job_run(
                    step.name, "failure", error=str(e), ran_at=self._clock()
                )
            else:
                if result is NOTHING_TO_DO:
                    continue
                self._store.record_job_run(step.name, "success", ran_at=self._clock())
