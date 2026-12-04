"""octopus-app wires the Outage Alert into its Tick only when ntfy is configured
(spec: feature-outage-alert, issue #888)."""

import logging
from datetime import UTC, datetime, timedelta

import pytest
import responses

from common.mariadb.model import job_run
from common.ntfy import NtfySettings
from common.tick import Step, hourly
from octopus_app.common.config import ApplicationSettings
from octopus_app.data.mysql.client import MariaDBClient
from octopus_app.main import build_tick

TOPIC_URL = "https://ntfy.sh/home-monitoring-octopus-outage-test"
CONFIG = {
    "octopus": {"account_number": "A-1234ABCD", "api_key": "sk_live_test"},
    "mariadb": {
        "host": "localhost",
        "port": 3306,
        "database": "octopus",
        "username": "test",
        "password": "test",
    },
    "data_refresh": {"refresh_interval_hours": 1, "retention_days": 45},
}


class _Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 7, 10, 5, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


def _failing() -> None:
    raise RuntimeError("HTTP 503")


def _run_failing_job_until_12_05(
    mariadb_client: MariaDBClient, ntfy: NtfySettings | None
) -> None:
    """An hourly job last succeeded at 09:05 and fails at every Tick to 12:05."""
    with mariadb_client.session_write_scope() as session:
        session.add(
            job_run(
                job_name="pricing_refresh",
                status="success",
                ran_at=datetime(2026, 12, 7, 9, 5),
            )
        )
    clock = _Clock()
    tick = build_tick(
        [Step("pricing_refresh", hourly(), _failing)], mariadb_client, clock, ntfy
    )
    while clock.now <= datetime(2026, 12, 7, 12, 5, tzinfo=UTC):
        worker = tick.tick(clock.now)
        if worker is not None:
            worker.join(timeout=10)
        clock.now += timedelta(minutes=10)


def test_settings_without_an_ntfy_section_have_no_ntfy() -> None:
    assert ApplicationSettings.model_validate(CONFIG).ntfy is None


def test_settings_read_the_ntfy_topic_and_quiet_hours() -> None:
    config = {
        **CONFIG,
        "ntfy": {
            "topic_url": TOPIC_URL,
            "quiet_hours": {"start": "23:00", "end": "07:00"},
        },
    }

    ntfy = ApplicationSettings.model_validate(config).ntfy

    assert ntfy is not None
    assert ntfy.topic_url == TOPIC_URL
    assert ntfy.quiet_hours.start.hour == 23


@responses.activate
def test_an_overdue_job_is_pushed_to_the_configured_topic(
    mariadb_client: MariaDBClient,
) -> None:
    responses.add(responses.POST, TOPIC_URL, status=200)

    _run_failing_job_until_12_05(mariadb_client, NtfySettings(topic_url=TOPIC_URL))

    assert [call.request.headers["Title"] for call in responses.calls] == [
        "octopus-app: jobs overdue"
    ]


@responses.activate
@pytest.mark.parametrize(
    "ntfy", [None, NtfySettings(topic_url="")], ids=["no section", "empty topic"]
)
def test_without_ntfy_a_warning_is_logged_and_the_tick_runs_with_no_alert(
    mariadb_client: MariaDBClient,
    caplog: pytest.LogCaptureFixture,
    ntfy: NtfySettings | None,
) -> None:
    with caplog.at_level(logging.WARNING):
        _run_failing_job_until_12_05(mariadb_client, ntfy)

    assert len(responses.calls) == 0
    assert any(
        "ntfy is not configured" in record.getMessage() for record in caplog.records
    )
