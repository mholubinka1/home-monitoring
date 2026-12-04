"""The weather history backfill runs at every Tick until the stored history
reaches its start date (spec: feature-hive-app-weather-jobs-on-tick, issue #894,
ADR-0047).

Driven through a real Tick holding only the backfill Step, with job_run and
weather in the test database and Open-Meteo's archive captured by responses."""

import json
import logging
from datetime import UTC, datetime
from typing import Any
from unittest.mock import Mock, patch

import pytest
import responses
from weather_hourly_payloads import hourly_payload

from common.tick import Tick
from hive_app.data.model import ResolvedLocation, WeatherObservation
from hive_app.data.mysql import model
from hive_app.data.mysql.client import MariaDBClient
from hive_app.data.weather import WeatherRetriever
from hive_app.main import weather_steps

ARCHIVE_ENDPOINT = "https://archive-api.open-meteo.com/v1/archive"
BACKFILL = "weather_history_backfill"
NOW = datetime(2026, 10, 11, 9, 5, tzinfo=UTC)
LATER = datetime(2026, 10, 11, 9, 15, tzinfo=UTC)
HOME_KEY = "51.40,-0.05"
FIRST_HOUR = datetime(2024, 7, 24, 0, tzinfo=UTC)


def _backfill_tick(mariadb: MariaDBClient) -> Tick:
    """A Tick holding only the backfill Step, so no live refresh runs."""
    steps = [
        step
        for step in weather_steps(Mock(spec=WeatherRetriever), mariadb, lambda: NOW)
        if step.name == BACKFILL
    ]
    assert steps, "weather_steps has no backfill Step"
    return Tick(steps, mariadb, clock=lambda: NOW)


def _tick_at(tick: Tick, now: datetime) -> None:
    worker = tick.tick(now)
    if worker is not None:
        worker.join(timeout=10)


def _backfill_runs(mariadb: MariaDBClient) -> list[tuple[str, str | None]]:
    with mariadb.session_read_scope() as session:
        return [
            (run.status, run.error_message)
            for run in session.query(model.job_run)
            .filter(model.job_run.job_name == BACKFILL)
            .order_by(model.job_run.id)
            .all()
        ]


def _store(
    mariadb: MariaDBClient, observed_at: datetime, source: str, location: str
) -> None:
    mariadb.write_weather_observations(
        [
            WeatherObservation(
                source=source,
                location=location,
                observed_at=observed_at,
                temp=10.0,
                humidity=None,
                pressure=None,
                wind_speed=None,
                precipitation=None,
            )
        ]
    )


@responses.activate
def test_with_a_cached_location_and_no_stored_weather_the_tick_backfills(
    mariadb_client: MariaDBClient,
) -> None:
    # Given a cached location and no stored weather
    mariadb_client.write_weather_location(ResolvedLocation(51.4, -0.05, "postcode"))
    responses.add(
        responses.GET, ARCHIVE_ENDPOINT, json=hourly_payload(["2024-07-24T00:00"])
    )
    tick = _backfill_tick(mariadb_client)

    # When a Tick runs
    _tick_at(tick, NOW)

    # Then the history is fetched back to its start date and a success recorded
    assert _backfill_runs(mariadb_client) == [("success", None)]
    assert responses.calls[-1].request.params["start_date"] == "2024-07-24"


@pytest.mark.parametrize("source", ["open-meteo", "open-meteo-archive"])
@responses.activate
def test_stored_history_reaching_the_start_date_makes_no_call_and_no_row(
    mariadb_client: MariaDBClient, source: str
) -> None:
    # Given stored weather reaching the first hour, and a recent hour from the
    # other source (the oldest hour across both counts)
    mariadb_client.write_weather_location(ResolvedLocation(51.4, -0.05, "postcode"))
    other = "open-meteo-archive" if source == "open-meteo" else "open-meteo"
    _store(mariadb_client, datetime(2026, 10, 6, 12, tzinfo=UTC), other, HOME_KEY)
    _store(mariadb_client, FIRST_HOUR, source, HOME_KEY)

    # When a Tick runs
    _tick_at(_backfill_tick(mariadb_client), NOW)

    # Then the archive is not called and no job_run row is written
    assert len(responses.calls) == 0
    assert _backfill_runs(mariadb_client) == []


@responses.activate
def test_stored_history_starting_later_still_backfills(
    mariadb_client: MariaDBClient,
) -> None:
    mariadb_client.write_weather_location(ResolvedLocation(51.4, -0.05, "postcode"))
    _store(mariadb_client, datetime(2024, 7, 24, 1, tzinfo=UTC), "open-meteo", HOME_KEY)
    responses.add(
        responses.GET, ARCHIVE_ENDPOINT, json=hourly_payload(["2024-07-24T00:00"])
    )

    _tick_at(_backfill_tick(mariadb_client), NOW)

    assert _backfill_runs(mariadb_client) == [("success", None)]


@responses.activate
def test_history_stored_only_under_another_location_backfills_the_current_one(
    mariadb_client: MariaDBClient,
) -> None:
    # Given history reaching the start date, but only under another location
    mariadb_client.write_weather_location(ResolvedLocation(51.4, -0.05, "postcode"))
    _store(mariadb_client, FIRST_HOUR, "open-meteo-archive", "52.00,-1.00")
    responses.add(
        responses.GET, ARCHIVE_ENDPOINT, json=hourly_payload(["2024-07-24T00:00"])
    )

    # When a Tick runs
    _tick_at(_backfill_tick(mariadb_client), NOW)

    # Then the backfill runs for the cached location
    assert mariadb_client.oldest_weather_observation(HOME_KEY) == FIRST_HOUR
    assert _backfill_runs(mariadb_client) == [("success", None)]


@responses.activate
def test_without_a_location_nothing_is_fetched_until_one_is_cached(
    mariadb_client: MariaDBClient,
) -> None:
    # Given no cached location
    responses.add(
        responses.GET, ARCHIVE_ENDPOINT, json=hourly_payload(["2024-07-24T00:00"])
    )
    tick = _backfill_tick(mariadb_client)

    # When a Tick runs, then nothing is fetched and no row is written
    _tick_at(tick, NOW)
    assert len(responses.calls) == 0
    assert _backfill_runs(mariadb_client) == []

    # And when a location is cached before the next Tick, that Tick backfills
    mariadb_client.write_weather_location(ResolvedLocation(51.4, -0.05, "postcode"))
    _tick_at(tick, LATER)
    assert _backfill_runs(mariadb_client) == [("success", None)]


@responses.activate
def test_a_failed_backfill_runs_again_at_the_next_tick_with_no_coordinates_recorded(
    mariadb_client: MariaDBClient, caplog: pytest.LogCaptureFixture
) -> None:
    # Given a cached location and an archive failing once (3 attempts), then OK
    mariadb_client.write_weather_location(ResolvedLocation(51.4, -0.05, "postcode"))
    for _ in range(3):
        responses.add(responses.GET, ARCHIVE_ENDPOINT, status=500)
    responses.add(
        responses.GET, ARCHIVE_ENDPOINT, json=hourly_payload(["2024-07-24T00:00"])
    )
    tick = _backfill_tick(mariadb_client)

    # When Ticks run at 09:05 and 09:15
    with (
        caplog.at_level(logging.DEBUG),
        patch("hive_app.weather_backfill.time.sleep"),
    ):
        _tick_at(tick, NOW)
        _tick_at(tick, LATER)

    # Then the 09:15 Tick runs it again, and the failure holds no coordinates:
    # the archive's 500 is a requests error whose text is the URL
    runs = _backfill_runs(mariadb_client)
    assert [status for status, _ in runs] == ["failure", "success"]
    assert "51.4" not in (runs[0][1] or "")
    assert "51.4" not in caplog.text


@responses.activate
def test_a_successful_backfill_logs_hours_stored_and_complete_days(
    mariadb_client: MariaDBClient, caplog: pytest.LogCaptureFixture
) -> None:
    mariadb_client.write_weather_location(ResolvedLocation(51.4, -0.05, "postcode"))
    responses.add(
        responses.GET, ARCHIVE_ENDPOINT, json=hourly_payload(["2024-07-24T00:00"])
    )

    with caplog.at_level(logging.INFO, logger="hive-monitor"):
        _tick_at(_backfill_tick(mariadb_client), NOW)

    # 2024-07-24 to 2026-10-10 is 809 local days; a few stored hours complete none.
    assert "stored 3 hours" in caplog.text
    assert "complete days: 0 of 809" in caplog.text
    assert "51.4" not in caplog.text


# The write fails inside a chunk, which the backfill wraps; the second location
# read (the backfill's own, after the gate's) fails before any chunk.
@pytest.mark.parametrize(
    "failing_call", ["write_weather_observations", "read_weather_location"]
)
@responses.activate
def test_a_raw_backfill_error_never_reaches_job_run_or_the_logs(
    mariadb_client: MariaDBClient, caplog: pytest.LogCaptureFixture, failing_call: str
) -> None:
    mariadb_client.write_weather_location(ResolvedLocation(51.4, -0.05, "postcode"))
    responses.add(
        responses.GET, ARCHIVE_ENDPOINT, json=hourly_payload(["2024-07-24T00:00"])
    )
    raw_error = ValueError("lat=51.40 lon=-0.05")
    failures: Any = (
        raw_error
        if failing_call == "write_weather_observations"
        else [mariadb_client.read_weather_location(), raw_error]
    )

    with (
        caplog.at_level(logging.DEBUG),
        patch.object(MariaDBClient, failing_call, side_effect=failures),
    ):
        _tick_at(_backfill_tick(mariadb_client), NOW)

    runs = _backfill_runs(mariadb_client)
    assert [status for status, _ in runs] == ["failure"]
    assert "51.40" not in (runs[0][1] or "")
    assert "51.40" not in caplog.text


@responses.activate
def test_a_failing_completeness_report_does_not_fail_the_stored_backfill(
    mariadb_client: MariaDBClient, caplog: pytest.LogCaptureFixture
) -> None:
    mariadb_client.write_weather_location(ResolvedLocation(51.4, -0.05, "postcode"))
    responses.add(
        responses.GET, ARCHIVE_ENDPOINT, json=hourly_payload(["2024-07-24T00:00"])
    )

    with (
        caplog.at_level(logging.DEBUG),
        patch.object(
            MariaDBClient,
            "read_weather_observation_hours",
            side_effect=ValueError("lat=51.40 lon=-0.05"),
        ),
    ):
        _tick_at(_backfill_tick(mariadb_client), NOW)

    assert _backfill_runs(mariadb_client) == [("success", None)]
    # 2024-07-24 to 2026-10-11 is three chunks, requested once each.
    assert len(responses.calls) == 3
    assert "completeness report unavailable (ValueError)" in caplog.text
    assert "51.4" not in caplog.text


# The three chunks of the 2024-07-24 to 2026-10-11 range: oldest, middle, newest.
@pytest.mark.parametrize("failing_start", ["2024-07-24", "2024-10-12", "2025-10-12"])
@responses.activate
def test_a_persistently_failing_chunk_leaves_the_gap_for_the_next_tick(
    mariadb_client: MariaDBClient, failing_start: str
) -> None:
    mariadb_client.write_weather_location(ResolvedLocation(51.4, -0.05, "postcode"))

    # Any: responses adds `params` to the PreparedRequest it hands the callback.
    def fail_the_chunk_starting_on(request: Any) -> tuple[int, dict[str, str], str]:
        start = request.params["start_date"]
        if start == failing_start:
            return 500, {}, ""
        # The chunk's own first hour, so a stored chunk moves the oldest stored
        # hour exactly as real data would.
        return 200, {}, json.dumps(hourly_payload([f"{start}T00:00"]))

    responses.add_callback(
        responses.GET, ARCHIVE_ENDPOINT, callback=fail_the_chunk_starting_on
    )
    tick = _backfill_tick(mariadb_client)

    with patch("hive_app.weather_backfill.time.sleep"):
        _tick_at(tick, NOW)
        # Newer chunks are stored, but the history does not reach back to the
        # start, so the next Tick backfills again.
        calls_before = len(responses.calls)
        _tick_at(tick, LATER)

    assert len(responses.calls) > calls_before
    assert [status for status, _ in _backfill_runs(mariadb_client)] == [
        "failure",
        "failure",
    ]


@pytest.mark.parametrize(
    "failing_read", ["read_weather_location", "oldest_weather_observation"]
)
@responses.activate
def test_a_database_error_checking_stored_history_is_a_failure_with_no_raw_text(
    mariadb_client: MariaDBClient, caplog: pytest.LogCaptureFixture, failing_read: str
) -> None:
    # Given complete stored history for the cached location, and a database read
    # failing once with SQL and coordinates in its text
    mariadb_client.write_weather_location(ResolvedLocation(51.4, -0.05, "postcode"))
    _store(mariadb_client, FIRST_HOUR, "open-meteo-archive", HOME_KEY)
    tick = _backfill_tick(mariadb_client)

    # When a Tick runs with the read failing, then the next with it working
    with caplog.at_level(logging.DEBUG):
        with patch.object(
            MariaDBClient,
            failing_read,
            side_effect=ConnectionError("SELECT ... lat=51.40"),
        ):
            _tick_at(tick, NOW)
        _tick_at(tick, LATER)

    # Then one failure is recorded, worded without the SQL or coordinates; the
    # next Tick checks again and finds the history complete (no row, no fetch)
    runs = _backfill_runs(mariadb_client)
    assert [status for status, _ in runs] == ["failure"]
    assert "ConnectionError" in (runs[0][1] or "")
    assert "51.40" not in (runs[0][1] or "")
    assert "SELECT" not in caplog.text
    assert "51.40" not in caplog.text
    assert len(responses.calls) == 0
