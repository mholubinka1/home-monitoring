"""The Outage Alert: one ntfy push when Tick jobs are Overdue, one recovered
notice when none is left (spec: feature-outage-alert, ADR-0046)."""

import logging
from datetime import datetime

from common.ntfy import NtfyClient, QuietHours, describe_duration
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
        self._logger = logging.getLogger(__name__)

    def check(self, now: datetime, overdue: list[OverdueJob]) -> None:
        if overdue and self._began is None:
            began = min(job.due_time for job in overdue)
            body = "\n".join(_line(job) for job in overdue)
            headers = {
                "Title": f"{self._app_name}: jobs overdue",
                "Priority": "high",
                "Tags": "warning",
            }
            if self._post(body, headers):
                self._began = began
        elif not overdue and self._began is not None:
            body = f"Every job is on time again after {describe_duration(now - self._began)}."
            headers = {
                "Title": f"{self._app_name}: jobs recovered",
                "Priority": "default",
                "Tags": "white_check_mark",
            }
            if self._post(body, headers):
                self._began = None

    def _post(self, body: str, headers: dict[str, str]) -> bool:
        try:
            self._client.post(body, headers)
        except Exception:  # pylint: disable=broad-exception-caught
            self._logger.exception("Outage alert push failed.")
            return False
        return True
