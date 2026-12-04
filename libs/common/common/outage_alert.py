"""The Outage Alert: one ntfy push when Tick jobs are Overdue, one recovered
notice when none is left (spec: feature-outage-alert, ADR-0046)."""

import logging
from datetime import datetime

from common.ntfy import (
    REMIND_EVERY,
    NtfyClient,
    QuietHours,
    describe_duration,
    is_quiet,
)
from common.tick import OverdueJob

MAX_ERROR_LENGTH = 200


def _line(job: OverdueJob) -> str:
    if job.status == "failing":
        return f"{job.name}: failing ({(job.error or '')[:MAX_ERROR_LENGTH]})"
    return f"{job.name}: {job.status}"


class OutageAlert:
    """Tracks one outage at a time in memory; a restart forgets it (ADR-0046)."""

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
        self._ended: datetime | None = None
        self._logger = logging.getLogger(__name__)

    def check(self, now: datetime, overdue: list[OverdueJob]) -> None:
        """Follow the data on every Tick; quiet hours only hold sends back."""
        quiet = is_quiet(self._quiet_hours, now)
        if self._ended is not None and not self._send_recovered(quiet):
            return
        if overdue:
            self._began = self._began or min(job.due_time for job in overdue)
            self._send_open_or_reminder(now, overdue, quiet)
        elif self._began is not None:
            self._end(now, quiet)

    def _send_open_or_reminder(
        self, now: datetime, overdue: list[OverdueJob], quiet: bool
    ) -> None:
        if quiet:
            return
        body = "\n".join(_line(job) for job in overdue)
        if self._last_push is None:
            title, priority = "jobs overdue", "high"
        elif now - self._last_push >= REMIND_EVERY:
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

    def _end(self, now: datetime, quiet: bool) -> None:
        if self._last_push is None:  # never announced, so nothing to recover
            self._began = None
            return
        self._ended = now
        self._send_recovered(quiet)

    def _send_recovered(self, quiet: bool) -> bool:
        """Send the recovered notice unless quiet; True once it is sent."""
        if quiet or self._began is None or self._ended is None:
            return False
        body = (
            "Every job is on time again after "
            f"{describe_duration(self._ended - self._began)}."
        )
        headers = {
            "Title": f"{self._app_name}: jobs recovered",
            "Priority": "default",
            "Tags": "white_check_mark",
        }
        if not self._post(body, headers):
            return False
        self._began = self._last_push = self._ended = None
        return True

    def _post(self, body: str, headers: dict[str, str]) -> bool:
        try:
            self._client.post(body, headers)
        except Exception:  # pylint: disable=broad-exception-caught
            self._logger.exception("Outage alert push failed.")
            return False
        return True
