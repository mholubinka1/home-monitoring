"""The Tick: one clock that decides which jobs are due, and one Worker that runs them.

A Tick fires every ten minutes at :05, :15, ... :55 (see next_tick_after). At
each Tick the steps whose Due Time has passed without a success are handed, in
list order, to the single Worker thread. A step's Due Time is the latest
scheduled instant at or before the Tick (see the due rules); it is due when it
has no success on record, or its last success is before that Due Time.

There is one Worker, so steps never overlap: a Tick that finds the Worker still
busy is skipped with a WARNING. A step whose needs lack a success since its own
Due Time is recorded as "skipped" and stays due. Outcomes land in job_run, so
a restart resumes from the recorded successes. See ADR-0045.

A step is Overdue when its Due Time as at OVERDUE_AFTER ago still has no
success: the Tick has had that long to run it. At the start of every tick, even
one skipped as busy, `overdue(now)` is handed to the optional `on_tick` hook, so
an alert sees a stuck Worker too; a hook that raises is logged and never stops
the Tick. See ADR-0046.
"""

import logging
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from typing import Any, Protocol

from common.local_day import get_local_timezone

# A step is Overdue when its Due Time as at this long ago still has no success.
OVERDUE_AFTER = timedelta(hours=2)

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
    """A named job: when it is due, what it runs, and the steps it needs.

    `run` returning NOTHING_TO_DO records no job_run row, so the step stays due
    and is checked again on the next Tick. Any other return is a success; a
    raised exception is a failure.
    """

    name: str
    due: DueRule
    run: Callable[[], Any]
    needs: Sequence[str] = ()
    remind: bool = True


@dataclass(frozen=True)
class OverdueJob:
    """An Overdue step; status is "failing", "skipped" or "not run"."""

    name: str
    due_time: datetime
    status: str
    error: str | None
    remind: bool = True


class _Store(Protocol):
    def latest_job_run(
        self, job_name: str, since: datetime
    ) -> tuple[str, str | None] | None: ...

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


def _needs_met(step: Step, now: datetime, successes: dict[str, datetime]) -> bool:
    """Each need has a success since this step's Due Time (ever, if none)."""
    due_time = step.due(now)
    return all(
        need in successes and (due_time is None or successes[need] >= due_time)
        for need in step.needs
    )


def next_tick_after(now: datetime) -> datetime:
    """The first instant strictly after now at :05, :15, ... :55 (aware UTC)."""
    now = now.astimezone(UTC)
    floor = now.replace(minute=now.minute // 10 * 10, second=0, microsecond=0)
    candidate = floor + timedelta(minutes=5)
    return candidate if candidate > now else candidate + timedelta(minutes=10)


class Tick:
    """Runs due steps on one daemon Worker thread and records each outcome."""

    def __init__(
        self,
        steps: Sequence[Step],
        store: _Store,
        clock: Callable[[], datetime],
        logger: logging.Logger | None = None,
        on_tick: Callable[[datetime, list[OverdueJob]], None] | None = None,
    ) -> None:
        self._on_tick = on_tick
        self._steps = list(steps)
        self._store = store
        self._clock = clock
        self._logger = logger or logging.getLogger(__name__)
        self._worker: threading.Thread | None = None
        self._running = ""

    def tick(self, now: datetime) -> threading.Thread | None:
        """Hand the due steps to the Worker; None if busy (logged) or none due."""
        if self._on_tick is not None:
            try:
                self._on_tick(now, self.overdue(now))
            except Exception:  # pylint: disable=broad-exception-caught
                self._logger.exception("on_tick failed.")
        if self._busy():
            self._logger.warning(
                "Tick at %s skipped: worker still running %s.", now, self._running
            )
            return None
        last = self._store.latest_successes([s.name for s in self._steps])
        due = [s for s in self._steps if _is_due(s, now, last.get(s.name))]
        if not due:
            return None
        return self._start(due, last, now)

    def overdue(self, now: datetime) -> list[OverdueJob]:
        """Steps whose Due Time as at now - OVERDUE_AFTER has no success since.

        Steps due on every tick have no Due Time, so they are never Overdue.
        """
        then = now - OVERDUE_AFTER
        last = self._store.latest_successes([s.name for s in self._steps])
        jobs = []
        for step in self._steps:
            due_time = step.due(then)
            if due_time is None or not _is_due(step, then, last.get(step.name)):
                continue
            row = self._store.latest_job_run(step.name, due_time)
            status, error = row if row is not None else ("not run", None)
            if status == "success":  # landed after the snapshot above was read
                continue
            status = {"failure": "failing"}.get(status, status)
            jobs.append(OverdueJob(step.name, due_time, status, error, step.remind))
        return jobs

    def submit(self, step: Step) -> threading.Thread | None:
        """Run one step on the Worker now, without a due check; None if busy."""
        if self._busy():
            self._logger.warning(
                "%s not submitted: worker still running %s.", step.name, self._running
            )
            return None
        return self._start([step], {}, self._clock())

    def _busy(self) -> bool:
        return self._worker is not None and self._worker.is_alive()

    def run_forever(self, sleep: Callable[[float], None]) -> None:
        """Sleep to each :05 mark and tick there; a failed tick is logged."""
        while True:
            now = self._clock()
            sleep((next_tick_after(now) - now).total_seconds())
            try:
                self.tick(self._clock())
            except Exception:  # pylint: disable=broad-exception-caught
                self._logger.exception("Tick failed.")

    def _start(
        self, steps: list[Step], successes: dict[str, datetime], now: datetime
    ) -> threading.Thread:
        worker = threading.Thread(
            target=self._work, args=(steps, successes, now), daemon=True
        )
        self._worker = worker
        worker.start()
        return worker

    def _work(
        self, steps: list[Step], successes: dict[str, datetime], now: datetime
    ) -> None:
        try:
            self._run_pass(steps, successes)
        except Exception:  # pylint: disable=broad-exception-caught
            self._logger.exception("Tick pass at %s failed.", now)

    def _run_pass(self, steps: list[Step], successes: dict[str, datetime]) -> None:
        for step in steps:
            # Stamped when the step starts: a run that began before a Due Time
            # read data from before it, so it must not count as done for it.
            # Needs are judged at that instant too, so a pass that crosses the
            # hour does not run a step on its need's previous-hour data.
            started = self._clock()
            if not _needs_met(step, started, successes):
                self._store.record_job_run(step.name, "skipped", ran_at=started)
                continue
            self._running = step.name
            try:
                result = step.run()
            except Exception as e:  # pylint: disable=broad-exception-caught
                self._logger.exception("%s failed.", step.name)
                self._store.record_job_run(
                    step.name, "failure", error=str(e), ran_at=started
                )
            else:
                if result is NOTHING_TO_DO:
                    continue
                self._store.record_job_run(step.name, "success", ran_at=started)
                successes[step.name] = started
