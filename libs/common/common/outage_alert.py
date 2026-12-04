"""The Outage Alert: one ntfy push when Tick jobs are Overdue, one recovered
notice when none is left (spec: feature-outage-alert, ADR-0046)."""

import logging
import re
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta

from common.mariadb.client import MariaDBClientBase
from common.ntfy import (
    REMIND_EVERY,
    NtfyClient,
    NtfySettings,
    QuietHours,
    describe_duration,
    is_quiet,
)
from common.tick import OverdueJob, Step, Tick

MAX_ERROR_LENGTH = 200
# Octopus request URLs carry meter identifiers; the topic is readable by anyone
# holding its GUID, so URLs never leave job_run.
# A connection error names only the path, after "url: " (no scheme).
_URL = re.compile(r"https?://\S+|(?<=url: )\S+", re.IGNORECASE)


def _line(job: OverdueJob) -> str:
    if job.status == "failing" and job.error:
        # One line per job: a multi-line error (SQL, tracebacks) is folded.
        error = " ".join(_URL.sub("<url>", job.error).split())[:MAX_ERROR_LENGTH]
        return f"{job.name}: failing ({error})"
    return f"{job.name}: {job.status}"


class OutageAlert:
    """Tracks one outage at a time in memory; a restart forgets it (ADR-0046).

    State: `_began` is the earliest Due Time missed (the outage is open while it
    is set); `_last_push` is when the open push or last reminder went out (None
    means the outage was never announced); `_held` is the length of an ended
    outage whose recovered notice is held back by quiet hours or a failed push.
    A held notice is kept apart from the open outage, so a new outage is
    tracked from its own Due Time while the notice waits.
    """

    def __init__(
        self,
        app_name: str,
        client: NtfyClient,
        quiet_hours: QuietHours | None,
    ) -> None:
        self._app_name = app_name
        self._client = client
        self._quiet_hours = quiet_hours
        self._began: datetime | None = None
        self._last_push: datetime | None = None
        self._held: timedelta | None = None
        self._logger = logging.getLogger(__name__)

    def check(self, now: datetime, overdue: list[OverdueJob]) -> None:
        """Follow the data on every Tick; quiet hours only hold sends back.

        State is updated even in quiet hours so the outage length and the
        recovery stay true to the data; what is due goes out at the first
        non-quiet check.
        """
        quiet = is_quiet(self._quiet_hours, now)
        self._send_recovered(quiet)
        if overdue:
            self._began = self._began or min(job.due_time for job in overdue)
            # A held recovered notice goes out before anything about a new one.
            if self._held is None:
                self._send_open_or_reminder(now, overdue, quiet)
        elif self._began is not None:
            self._end(now, self._began, quiet)

    def _send_open_or_reminder(
        self, now: datetime, overdue: list[OverdueJob], quiet: bool
    ) -> None:
        if quiet:
            return
        body = "\n".join(_line(job) for job in overdue)
        if self._last_push is None:
            title, priority = "jobs overdue", "high"
        # A Step with remind=False (the Day-Ahead Forecast) never prompts a
        # reminder, but is listed when another job does.
        elif now - self._last_push >= REMIND_EVERY and any(
            job.remind for job in overdue
        ):
            title, priority = "jobs still overdue", "high"
        else:
            return
        headers = {
            "Title": f"{self._app_name}: {title}",
            "Priority": priority,
            "Tags": "warning",
        }
        if self._post(body, headers):
            self._last_push = now

    def _end(self, now: datetime, began: datetime, quiet: bool) -> None:
        if self._last_push is None:  # never announced, so nothing to announce
            self._began = None
            return
        self._held = now - began
        self._began = self._last_push = None
        self._send_recovered(quiet)

    def _send_recovered(self, quiet: bool) -> None:
        """Send the held recovered notice, if any, unless quiet."""
        if quiet or self._held is None:
            return
        body = f"Every job is on time again after {describe_duration(self._held)}."
        headers = {
            "Title": f"{self._app_name}: jobs recovered",
            "Priority": "default",
            "Tags": "white_check_mark",
        }
        if self._post(body, headers):
            self._held = None

    def _post(self, body: str, headers: dict[str, str]) -> bool:
        try:
            self._client.post(body, headers)
        except Exception:  # pylint: disable=broad-exception-caught
            self._logger.exception("Outage alert push failed.")
            return False
        return True


def build_tick(  # pylint: disable=too-many-arguments
    app_name: str,
    steps: Sequence[Step],
    store: MariaDBClientBase,
    clock: Callable[[], datetime],
    ntfy: NtfySettings | None,
    *,
    logger: logging.Logger | None = None,
) -> Tick:
    """The app's Tick, with the Outage Alert as its on_tick hook when ntfy has
    a topic; otherwise a warning says the app will send none."""
    logger = logger or logging.getLogger(__name__)
    if ntfy is None or not ntfy.topic_url:
        logger.warning(
            f"ntfy is not configured; {app_name} will not send an Outage Alert."
        )
        return Tick(steps, store, clock=clock, logger=logger)
    alert = OutageAlert(app_name, NtfyClient(ntfy.topic_url), ntfy.quiet_hours)
    return Tick(steps, store, clock=clock, logger=logger, on_tick=alert.check)
