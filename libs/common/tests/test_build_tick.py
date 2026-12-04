"""Each app with a Tick attaches the Outage Alert, under its own name, only when
ntfy is configured (spec: feature-hive-app-weather-jobs-on-tick, issue #892)."""

import logging
from datetime import UTC, datetime, timedelta

import pytest
import responses

from common.mariadb.client import MariaDBClientBase
from common.mariadb.model import job_run
from common.ntfy import NtfySettings
from common.outage_alert import build_tick
from common.tick import Step, hourly

TOPIC_URL = "https://ntfy.sh/home-monitoring-build-tick-test"
APP_NAMES = ["octopus-app", "hive-app"]


class _Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 7, 10, 5, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


def _failing() -> None:
    raise RuntimeError("HTTP 503")


def _run_failing_job_until_12_05(
    mariadb_client: MariaDBClientBase, app_name: str, ntfy: NtfySettings | None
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
        app_name,
        [Step("pricing_refresh", hourly(), _failing)],
        mariadb_client,
        clock,
        ntfy,
    )
    while clock.now <= datetime(2026, 12, 7, 12, 5, tzinfo=UTC):
        worker = tick.tick(clock.now)
        if worker is not None:
            worker.join(timeout=10)
        clock.now += timedelta(minutes=10)


@responses.activate
@pytest.mark.parametrize("app_name", APP_NAMES)
def test_an_overdue_job_is_pushed_under_the_app_s_name(
    mariadb_client: MariaDBClientBase, app_name: str
) -> None:
    responses.add(responses.POST, TOPIC_URL, status=200)

    _run_failing_job_until_12_05(
        mariadb_client, app_name, NtfySettings(topic_url=TOPIC_URL)
    )

    assert [call.request.headers["Title"] for call in responses.calls] == [
        f"{app_name}: jobs overdue"
    ]


@responses.activate
@pytest.mark.parametrize("app_name", APP_NAMES)
@pytest.mark.parametrize(
    "ntfy", [None, NtfySettings(topic_url="")], ids=["no section", "empty topic"]
)
def test_without_ntfy_a_warning_names_the_app_and_nothing_is_pushed(
    mariadb_client: MariaDBClientBase,
    caplog: pytest.LogCaptureFixture,
    app_name: str,
    ntfy: NtfySettings | None,
) -> None:
    with caplog.at_level(logging.WARNING):
        _run_failing_job_until_12_05(mariadb_client, app_name, ntfy)

    assert len(responses.calls) == 0
    assert (
        f"ntfy is not configured; {app_name} will not send an Outage Alert."
        in caplog.text
    )
