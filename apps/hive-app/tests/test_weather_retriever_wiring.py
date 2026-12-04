from datetime import UTC, datetime
from urllib.parse import parse_qs, urlparse

import pytest
import requests
import responses
from weather_hourly_payloads import HOURLY_VARIABLES, recent_hourly_payload

from common.tick import Tick
from hive_app.common.config import LocationSettings
from hive_app.data.mysql import model
from hive_app.data.mysql.client import MariaDBClient
from hive_app.main import _build_weather_retriever, weather_steps

OPEN_METEO_ENDPOINT = "https://api.open-meteo.com/v1/forecast"


@responses.activate
def test_the_retriever_fetches_and_persists_the_recent_hours_from_open_meteo(
    mariadb_client: MariaDBClient,
) -> None:
    responses.add(
        responses.GET,
        OPEN_METEO_ENDPOINT,
        json=recent_hourly_payload(3),
        status=200,
    )

    retriever = _build_weather_retriever(
        LocationSettings(latitude=51.5, longitude=-0.1), mariadb_client
    )
    retriever.refresh()

    assert len(responses.calls) == 1
    assert responses.calls[0].request.url.startswith(OPEN_METEO_ENDPOINT)

    with mariadb_client.session_read_scope() as session:
        stored = session.query(model.weather_observation).all()

    assert len(stored) == 3
    assert {row.source for row in stored} == {"open-meteo"}

    query = parse_qs(urlparse(responses.calls[0].request.url).query)
    assert query["hourly"] == [",".join(HOURLY_VARIABLES)]
    assert query["past_hours"] == ["24"]
    assert query["timezone"] == ["UTC"]


@responses.activate
def test_an_open_meteo_observation_failure_raises_after_exactly_one_request_and_logs_no_fallback(
    mariadb_client: MariaDBClient, caplog: pytest.LogCaptureFixture
) -> None:
    # No other endpoint is registered -- any second request (a retry as a
    # fallback, an ntfy alert) would raise ConnectionError instead of the
    # plain HTTPError this test expects.
    responses.add(responses.GET, OPEN_METEO_ENDPOINT, status=500)

    retriever = _build_weather_retriever(
        LocationSettings(latitude=51.5, longitude=-0.1), mariadb_client
    )

    with pytest.raises(requests.HTTPError):
        retriever.refresh()

    assert len(responses.calls) == 1
    assert "fall" not in caplog.text.lower()


@responses.activate
def test_a_forecast_refresh_persists_rows_and_the_job_records_success(
    mariadb_client: MariaDBClient,
) -> None:
    # End-to-end through the real job registration, not just WeatherRetriever
    # in isolation -- proves the WeatherApiSource adapter and job wrapper are
    # actually wired together correctly, not only that refresh_forecast()
    # itself behaves correctly given a fake source.
    responses.add(
        responses.GET,
        OPEN_METEO_ENDPOINT,
        json={
            "daily": {
                "time": ["2026-09-26", "2026-09-27"],
                "temperature_2m_max": [14.5, 12.1],
            }
        },
        status=200,
    )
    responses.add(
        responses.GET,
        OPEN_METEO_ENDPOINT,
        json={
            "hourly": {
                "time": ["2026-09-26T12:00"],
                "temperature_2m": [14.5],
                "shortwave_radiation": [286.0],
            }
        },
        status=200,
    )

    retriever = _build_weather_retriever(
        LocationSettings(latitude=51.5, longitude=-0.1), mariadb_client
    )

    now = datetime(2026, 9, 26, 12, 5, tzinfo=UTC)
    steps = [
        step
        for step in weather_steps(retriever, mariadb_client, lambda: now)
        if step.name == "weather_forecast_refresh"
    ]
    worker = Tick(steps, mariadb_client, clock=lambda: now).tick(now)
    assert worker is not None
    worker.join(timeout=10)

    with mariadb_client.session_read_scope() as session:
        assert session.query(model.weather_forecast_hour).count() == 1
        runs = session.query(model.job_run).all()
        forecast_rows = (
            session.query(model.weather_forecast)
            .order_by(model.weather_forecast.target_date)
            .all()
        )

    assert len(runs) == 1
    assert runs[0].job_name == "weather_forecast_refresh"
    assert runs[0].status == "success"
    assert len(forecast_rows) == 2
    assert forecast_rows[0].target_date.isoformat() == "2026-09-26"
    assert forecast_rows[1].target_date.isoformat() == "2026-09-27"


@responses.activate
def test_refreshing_the_observation_twice_for_the_same_hours_leaves_the_same_rows(
    mariadb_client: MariaDBClient,
) -> None:
    responses.add(
        responses.GET,
        OPEN_METEO_ENDPOINT,
        json=recent_hourly_payload(3),
        status=200,
    )
    retriever = _build_weather_retriever(
        LocationSettings(latitude=51.5, longitude=-0.1), mariadb_client
    )

    retriever.refresh()
    retriever.refresh()

    with mariadb_client.session_read_scope() as session:
        assert session.query(model.weather_observation).count() == 3
