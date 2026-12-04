import logging.config
from datetime import timedelta
from logging import Logger, getLogger

from common.ntfy import NtfyClient, describe_duration
from hive_app.common.logging import APP_LOGGER_NAME, config

logging.config.dictConfig(config)
logger: Logger = getLogger(APP_LOGGER_NAME)

RUNBOOK_URL = (
    "https://github.com/mholubinka1/home-monitoring/blob/main/"
    "deployments/hive-app/REAUTH_RUNBOOK.md"
)


class NtfyDataNotifier:
    """Posts the "Hive data lost" (and 3-hourly "still lost") and "Hive data
    restored" notifications to a configured ntfy.sh topic URL (see ADR-0031).
    ntfy.sh's public-topic API needs no auth/JSON: a plain-text body POSTed to
    the topic URL, with Title/Priority/Tags/Click sent as headers (which must
    stay latin-1 safe, so ASCII only)."""

    def __init__(self, topic_url: str) -> None:
        self._client = NtfyClient(topic_url)

    def notify_data_lost(
        self, age: timedelta, reason: str | None, reminder: bool = False
    ) -> None:
        body = f"No Hive heating data for {describe_duration(age)}."
        if reason is not None:
            body += f" Latest poll failure: {reason.rstrip('.')}."
        self._client.post(
            body,
            {
                "Title": (
                    "hive-app: Hive data still lost"
                    if reminder
                    else "hive-app: Hive data lost"
                ),
                "Priority": "high",
                "Tags": "warning",
                "Click": RUNBOOK_URL,
            },
        )
        logger.info("Sent Hive data-lost alert to the configured ntfy.sh topic.")

    def notify_data_restored(self, outage: timedelta) -> None:
        self._client.post(
            f"Hive heating data is arriving again after {describe_duration(outage)}.",
            {
                "Title": "hive-app: Hive data restored",
                "Priority": "default",
                "Tags": "white_check_mark",
            },
        )
        logger.info("Sent Hive data-restored notice to the configured ntfy.sh topic.")

    def notify_presence_lost(self, age: timedelta, reminder: bool = False) -> None:
        self._client.post(
            f"Presence is unknown: no Pi-hole reading for {describe_duration(age)}.",
            {
                "Title": (
                    "hive-app: presence signal still lost"
                    if reminder
                    else "hive-app: presence signal lost"
                ),
                "Priority": "high",
                "Tags": "warning",
            },
        )
        logger.info("Sent presence-lost alert to the configured ntfy.sh topic.")

    def notify_presence_restored(self, outage: timedelta) -> None:
        self._client.post(
            f"Presence is known again after {describe_duration(outage)}.",
            {
                "Title": "hive-app: presence signal restored",
                "Priority": "default",
                "Tags": "white_check_mark",
            },
        )
        logger.info("Sent presence-restored notice to the configured ntfy.sh topic.")

    def notify_heating_unreachable(
        self, age: timedelta, reason: str, reminder: bool = False
    ) -> None:
        self._client.post(
            f"Hive has reported the heating {reason} for {describe_duration(age)}; "
            "the Comfort Schedule can't take effect.",
            {
                "Title": (
                    "hive-app: Hive heating still unreachable"
                    if reminder
                    else "hive-app: Hive heating unreachable"
                ),
                "Priority": "high",
                "Tags": "warning",
            },
        )
        logger.info("Sent heating-unreachable alert to the configured ntfy.sh topic.")

    def notify_heating_reachable(self, outage: timedelta) -> None:
        self._client.post(
            f"Hive heating is reachable again after {describe_duration(outage)}.",
            {
                "Title": "hive-app: Hive heating reachable again",
                "Priority": "default",
                "Tags": "white_check_mark",
            },
        )
        logger.info("Sent heating-reachable notice to the configured ntfy.sh topic.")
