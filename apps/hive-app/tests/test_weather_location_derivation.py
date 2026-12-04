import logging
from datetime import UTC, datetime

import pytest
import responses
from weather_hourly_payloads import recent_hourly_payload

from common.tick import Tick
from hive_app.common.config import LocationSettings
from hive_app.data.model import ResolvedLocation
from hive_app.data.mysql import model
from hive_app.data.mysql.client import MariaDBClient
from hive_app.data.weather_location import WeatherLocationUnavailableError
from hive_app.main import _build_weather_retriever, weather_steps

POSTCODES_IO_ENDPOINT = "https://api.postcodes.io/postcodes/AB12CD"
IPWHO_ENDPOINT = "https://ipwho.is/"
OPEN_METEO_ENDPOINT = "https://api.open-meteo.com/v1/forecast"

OPEN_METEO_HOURLY_RESPONSE = recent_hourly_payload(1)


@responses.activate
def test_with_no_weather_config_an_account_postcode_locates_the_observation_and_is_cached(
    mariadb_client: MariaDBClient,
) -> None:
    mariadb_client.write_account_postcode("AB12CD")
    responses.add(
        responses.GET,
        POSTCODES_IO_ENDPOINT,
        json={"status": 200, "result": {"latitude": 51.4, "longitude": -0.05}},
        status=200,
    )
    responses.add(
        responses.GET, OPEN_METEO_ENDPOINT, json=OPEN_METEO_HOURLY_RESPONSE, status=200
    )

    retriever = _build_weather_retriever(None, mariadb_client)
    retriever.refresh()

    open_meteo_request = responses.calls[-1].request
    assert "latitude=51.4" in open_meteo_request.url
    assert "longitude=-0.05" in open_meteo_request.url
    with mariadb_client.session_read_scope() as session:
        observations = session.query(model.weather_observation).all()
        locations = session.query(model.weather_location).all()
    assert [o.source for o in observations] == ["open-meteo"]
    assert [(loc.latitude, loc.longitude, loc.source) for loc in locations] == [
        (51.4, -0.05, "postcode")
    ]


@responses.activate
def test_a_cached_ip_location_is_kept_when_postcodes_io_cannot_locate_the_postcode(
    mariadb_client: MariaDBClient,
) -> None:
    mariadb_client.write_weather_location(ResolvedLocation(53.4, -2.2, "ip"))
    mariadb_client.write_account_postcode("AB12CD")
    responses.add(responses.GET, POSTCODES_IO_ENDPOINT, status=500)
    responses.add(
        responses.GET, OPEN_METEO_ENDPOINT, json=OPEN_METEO_HOURLY_RESPONSE, status=200
    )

    _build_weather_retriever(None, mariadb_client).refresh()

    assert "latitude=53.4" in responses.calls[-1].request.url
    assert IPWHO_ENDPOINT not in [c.request.url for c in responses.calls]
    location = mariadb_client.read_weather_location()
    assert location is not None and location.source == "ip"


@responses.activate
def test_a_cached_location_is_used_without_geocoding_again(
    mariadb_client: MariaDBClient,
) -> None:
    mariadb_client.write_account_postcode("AB12CD")
    responses.add(
        responses.GET,
        POSTCODES_IO_ENDPOINT,
        json={"status": 200, "result": {"latitude": 51.4, "longitude": -0.05}},
        status=200,
    )
    responses.add(
        responses.GET, OPEN_METEO_ENDPOINT, json=OPEN_METEO_HOURLY_RESPONSE, status=200
    )
    retriever = _build_weather_retriever(None, mariadb_client)
    retriever.refresh()
    calls_so_far = len(responses.calls)

    retriever.refresh()

    second_refresh_calls = responses.calls[calls_so_far:]
    assert [call.request.url.split("?")[0] for call in second_refresh_calls] == [
        OPEN_METEO_ENDPOINT
    ]


@responses.activate
def test_with_no_account_postcode_ip_geolocation_locates_the_observation_and_is_cached(
    mariadb_client: MariaDBClient,
) -> None:
    responses.add(
        responses.GET,
        IPWHO_ENDPOINT,
        json={"success": True, "latitude": 53.4, "longitude": -2.2},
        status=200,
    )
    responses.add(
        responses.GET, OPEN_METEO_ENDPOINT, json=OPEN_METEO_HOURLY_RESPONSE, status=200
    )

    _build_weather_retriever(None, mariadb_client).refresh()

    open_meteo_request = responses.calls[-1].request
    assert "latitude=53.4" in open_meteo_request.url
    assert "longitude=-2.2" in open_meteo_request.url
    with mariadb_client.session_read_scope() as session:
        locations = session.query(model.weather_location).all()
    assert [(loc.latitude, loc.longitude, loc.source) for loc in locations] == [
        (53.4, -2.2, "ip")
    ]


@responses.activate
def test_an_explicit_location_config_is_used_and_never_cached(
    mariadb_client: MariaDBClient,
) -> None:
    mariadb_client.write_account_postcode("AB12CD")
    responses.add(
        responses.GET, OPEN_METEO_ENDPOINT, json=OPEN_METEO_HOURLY_RESPONSE, status=200
    )

    _build_weather_retriever(
        LocationSettings(latitude=50.1, longitude=-1.2), mariadb_client
    ).refresh()

    assert len(responses.calls) == 1
    assert "latitude=50.1" in responses.calls[0].request.url
    assert "longitude=-1.2" in responses.calls[0].request.url
    with mariadb_client.session_read_scope() as session:
        assert session.query(model.weather_location).count() == 0


@responses.activate
def test_when_no_location_resolves_the_run_fails_clearly_and_a_later_run_recovers(
    mariadb_client: MariaDBClient, caplog: pytest.LogCaptureFixture
) -> None:
    responses.add(responses.GET, IPWHO_ENDPOINT, json={"success": False}, status=200)
    retriever = _build_weather_retriever(None, mariadb_client)

    with pytest.raises(WeatherLocationUnavailableError):
        retriever.refresh()

    assert "Weather Location" in caplog.text
    with mariadb_client.session_read_scope() as session:
        assert session.query(model.weather_location).count() == 0
        assert session.query(model.weather_observation).count() == 0

    responses.replace(
        responses.GET,
        IPWHO_ENDPOINT,
        json={"success": True, "latitude": 53.4, "longitude": -2.2},
        status=200,
    )
    responses.add(
        responses.GET, OPEN_METEO_ENDPOINT, json=OPEN_METEO_HOURLY_RESPONSE, status=200
    )

    retriever.refresh()

    with mariadb_client.session_read_scope() as session:
        assert session.query(model.weather_observation).count() == 1


@responses.activate
def test_with_no_weather_config_both_weather_steps_run_and_the_forecast_uses_the_derived_location(
    mariadb_client: MariaDBClient,
) -> None:
    mariadb_client.write_account_postcode("AB12CD")
    responses.add(
        responses.GET,
        POSTCODES_IO_ENDPOINT,
        json={"status": 200, "result": {"latitude": 51.4, "longitude": -0.05}},
        status=200,
    )
    responses.add(
        responses.GET, OPEN_METEO_ENDPOINT, json=OPEN_METEO_HOURLY_RESPONSE, status=200
    )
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
    now = datetime(2026, 9, 26, 12, 5, tzinfo=UTC)
    steps = [
        step
        for step in weather_steps(
            _build_weather_retriever(None, mariadb_client), mariadb_client, lambda: now
        )
        if step.name in ("weather_observation_refresh", "weather_forecast_refresh")
    ]

    # Observations first, then the forecast, as the Worker runs them.
    worker = Tick(steps, mariadb_client, clock=lambda: now).tick(now)
    assert worker is not None
    worker.join(timeout=10)

    assert [step.name for step in steps] == [
        "weather_observation_refresh",
        "weather_forecast_refresh",
    ]
    assert "latitude=51.4" in responses.calls[-1].request.url
    with mariadb_client.session_read_scope() as session:
        assert session.query(model.weather_observation).count() == 1
        assert session.query(model.weather_forecast).count() == 2
        assert {run.status for run in session.query(model.job_run).all()} == {"success"}


@responses.activate
def test_deriving_the_location_logs_its_source_and_coordinates(
    mariadb_client: MariaDBClient, caplog: pytest.LogCaptureFixture
) -> None:
    mariadb_client.write_account_postcode("AB12CD")
    responses.add(
        responses.GET,
        POSTCODES_IO_ENDPOINT,
        json={"status": 200, "result": {"latitude": 51.4, "longitude": -0.05}},
        status=200,
    )
    responses.add(
        responses.GET, OPEN_METEO_ENDPOINT, json=OPEN_METEO_HOURLY_RESPONSE, status=200
    )

    with caplog.at_level(logging.INFO):
        _build_weather_retriever(None, mariadb_client).refresh()

    messages = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO]
    assert any("postcode" in m and "51.4" in m and "-0.05" in m for m in messages)


@pytest.mark.parametrize(
    "postcodes_io_reply",
    [
        {"status": 500},
        {"status": 404, "json": {"status": 404, "error": "Invalid postcode"}},
        {"status": 200, "json": {"status": 200, "result": None}},
    ],
)
@responses.activate
def test_when_postcodes_io_cannot_locate_the_postcode_ip_geolocation_is_used(
    mariadb_client: MariaDBClient, postcodes_io_reply: dict[str, object]
) -> None:
    mariadb_client.write_account_postcode("AB12CD")
    responses.add(responses.GET, POSTCODES_IO_ENDPOINT, **postcodes_io_reply)
    responses.add(
        responses.GET,
        IPWHO_ENDPOINT,
        json={"success": True, "latitude": 53.4, "longitude": -2.2},
        status=200,
    )
    responses.add(
        responses.GET, OPEN_METEO_ENDPOINT, json=OPEN_METEO_HOURLY_RESPONSE, status=200
    )

    _build_weather_retriever(None, mariadb_client).refresh()

    assert "latitude=53.4" in responses.calls[-1].request.url
    with mariadb_client.session_read_scope() as session:
        locations = session.query(model.weather_location).all()
    assert [loc.source for loc in locations] == ["ip"]


@responses.activate
def test_a_postcodes_io_failure_never_puts_the_postcode_in_the_logs(
    mariadb_client: MariaDBClient, caplog: pytest.LogCaptureFixture
) -> None:
    mariadb_client.write_account_postcode("AB12CD")
    responses.add(responses.GET, POSTCODES_IO_ENDPOINT, status=500)
    responses.add(
        responses.GET,
        IPWHO_ENDPOINT,
        json={"success": True, "latitude": 53.4, "longitude": -2.2},
        status=200,
    )
    responses.add(
        responses.GET, OPEN_METEO_ENDPOINT, json=OPEN_METEO_HOURLY_RESPONSE, status=200
    )

    with caplog.at_level(logging.INFO):
        _build_weather_retriever(None, mariadb_client).refresh()

    assert "latitude=53.4" in responses.calls[-1].request.url
    assert "AB12CD" not in caplog.text
    messages = [r.getMessage() for r in caplog.records]
    assert any("ip" in m and "53.4" in m and "-2.2" in m for m in messages)


@responses.activate
def test_an_ip_derived_location_is_upgraded_once_the_account_postcode_exists(
    mariadb_client: MariaDBClient,
) -> None:
    responses.add(
        responses.GET,
        IPWHO_ENDPOINT,
        json={"success": True, "latitude": 53.4, "longitude": -2.2},
        status=200,
    )
    responses.add(
        responses.GET, OPEN_METEO_ENDPOINT, json=OPEN_METEO_HOURLY_RESPONSE, status=200
    )
    retriever = _build_weather_retriever(None, mariadb_client)
    retriever.refresh()
    mariadb_client.write_account_postcode("AB12CD")
    responses.add(
        responses.GET,
        POSTCODES_IO_ENDPOINT,
        json={"status": 200, "result": {"latitude": 51.4, "longitude": -0.05}},
        status=200,
    )

    retriever.refresh()

    assert "latitude=51.4" in responses.calls[-1].request.url
    with mariadb_client.session_read_scope() as session:
        locations = session.query(model.weather_location).all()
    assert [(loc.latitude, loc.longitude, loc.source) for loc in locations] == [
        (51.4, -0.05, "postcode")
    ]


@responses.activate
def test_a_postcodes_io_failure_with_a_cached_ip_location_does_not_claim_a_fallback(
    mariadb_client: MariaDBClient, caplog: pytest.LogCaptureFixture
) -> None:
    mariadb_client.write_weather_location(ResolvedLocation(53.4, -2.2, "ip"))
    mariadb_client.write_account_postcode("AB12CD")
    responses.add(responses.GET, POSTCODES_IO_ENDPOINT, status=500)
    responses.add(
        responses.GET, OPEN_METEO_ENDPOINT, json=OPEN_METEO_HOURLY_RESPONSE, status=200
    )

    with caplog.at_level(logging.WARNING):
        _build_weather_retriever(None, mariadb_client).refresh()

    assert "postcodes.io could not locate the Account Postcode." in caplog.text
    assert "falling back" not in caplog.text
