from datetime import datetime, time, timedelta

import requests
from pydantic import BaseModel, field_validator

from common.local_day import get_local_timezone

REQUEST_TIMEOUT_SECONDS = 10
REMIND_EVERY = timedelta(hours=3)


class NtfyDeliveryError(Exception):
    """A push failed. The message never holds the topic URL, which is the
    secret that lets anyone post to the topic."""


class NtfyClient:
    """Posts a plain-text message to an ntfy.sh topic URL (see ADR-0031 and ADR-0046).
    ntfy.sh's public-topic API needs no auth/JSON: a plain-text body POSTed to
    the topic URL, with Title/Priority/Tags/Click sent as headers (which must
    stay latin-1 safe, so ASCII only)."""

    def __init__(self, topic_url: str) -> None:
        self._topic_url = topic_url

    def post(self, body: str, headers: dict[str, str]) -> None:
        try:
            response = requests.post(
                self._topic_url,
                data=body.encode("utf-8"),
                headers=headers,
                timeout=REQUEST_TIMEOUT_SECONDS,
            )
            response.raise_for_status()
        except requests.RequestException as error:
            # from None: the original's message and request carry the topic URL.
            if error.response is not None:
                reason = f"HTTP {error.response.status_code}"
            else:
                reason = type(error).__name__
            raise NtfyDeliveryError(f"ntfy push failed: {reason}") from None


def describe_duration(duration: timedelta) -> str:
    """Human text: minutes under 2 hours, hours and minutes up to 48 hours,
    then days and hours."""
    minutes = int(duration.total_seconds() // 60)
    if minutes < 120:
        return _plural(minutes, "minute")
    if minutes < 48 * 60:
        hours, minutes = divmod(minutes, 60)
        return f"{_plural(hours, 'hour')} {_plural(minutes, 'minute')}"
    days, hours = divmod(minutes // 60, 24)
    return f"{_plural(days, 'day')} {_plural(hours, 'hour')}"


def _plural(count: int, unit: str) -> str:
    return f"{count} {unit}" if count == 1 else f"{count} {unit}s"


class QuietHours(BaseModel):
    """The local-time window in which no ntfy message is sent (ADR-0031). It
    may span midnight; equal start and end means there are no quiet hours.
    Written as quoted "HH:MM" text: YAML reads an unquoted 22:00 as the
    number 1320, which must not be mistaken for a time."""

    start: time = time(22, 0)
    end: time = time(8, 0)

    @field_validator("start", "end", mode="before")
    @classmethod
    def _must_be_hh_mm_text(cls, value: object) -> time:
        if isinstance(value, time):
            return value
        problem = f'must be quoted "HH:MM" text such as "22:00", got {value!r}'
        if not isinstance(value, str):
            raise ValueError(problem)  # noqa: TRY004 -- pydantic reports ValueError
        try:
            return datetime.strptime(value, "%H:%M").time()
        except ValueError:
            raise ValueError(problem) from None


class NtfySettings(BaseModel):
    topic_url: str
    quiet_hours: QuietHours = QuietHours()


def is_quiet(quiet_hours: QuietHours | None, now: datetime) -> bool:
    """Whether `now` falls in the quiet window (local time). Callers send
    nothing then and hold what is due until the first check after it ends."""
    if quiet_hours is None:
        return False
    local = now.astimezone(get_local_timezone()).time()
    start, end = quiet_hours.start, quiet_hours.end
    if start <= end:
        return start <= local < end
    return local >= start or local < end
