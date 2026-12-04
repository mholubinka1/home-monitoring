"""The observation refresh runs as a weather Step and records its job_run
(spec: feature-hive-app-weather-jobs-on-tick, issue #893)."""

from datetime import UTC, datetime

from common.tick import Tick
from hive_app.data.model import (
    WeatherForecastDay,
    WeatherForecastHour,
    WeatherObservation,
)
from hive_app.data.mysql import model
from hive_app.data.mysql.client import MariaDBClient
from hive_app.data.weather import WeatherRetriever
from hive_app.main import weather_steps

NOW = datetime(2026, 9, 25, 13, 5, tzinfo=UTC)


class _OpenMeteoSource:
    """A fake WeatherSource whose observation fetch succeeds -- used to prove
    observation persistence is wired end-to-end through the weather Step into
    a recorded job_run success."""

    def __init__(self, mariadb: MariaDBClient) -> None:
        self._mariadb = mariadb

    def fetch_recent_observations(self) -> list[WeatherObservation]:
        return [
            WeatherObservation(
                source="open-meteo",
                location="51.50,-0.10",
                observed_at=datetime(2026, 9, 25, hour, 0, tzinfo=UTC),
                temp=14.5,
                humidity=72,
                pressure=1012.3,
                wind_speed=8.1,
                precipitation=0.0,
            )
            for hour in (11, 12)
        ]

    def persist_observations(self, observations: list[WeatherObservation]) -> None:
        self._mariadb.write_weather_observations(observations)

    def fetch_forecast(self) -> list[WeatherForecastDay]:
        raise NotImplementedError

    def persist_forecast(self, forecast: list[WeatherForecastDay]) -> None:
        raise NotImplementedError

    def fetch_hourly_forecast(self) -> list[WeatherForecastHour]:
        raise NotImplementedError

    def persist_hourly_forecast(self, hours: list[WeatherForecastHour]) -> None:
        raise NotImplementedError


def test_an_observation_refresh_persists_and_the_job_records_success(
    mariadb_client: MariaDBClient,
) -> None:
    weather = WeatherRetriever(_OpenMeteoSource(mariadb_client))
    steps = [
        step
        for step in weather_steps(weather, mariadb_client, lambda: NOW)
        if step.name == "weather_observation_refresh"
    ]

    worker = Tick(steps, mariadb_client, clock=lambda: NOW).tick(NOW)
    assert worker is not None
    worker.join(timeout=10)

    with mariadb_client.session_read_scope() as session:
        runs = session.query(model.job_run).all()
        observations = session.query(model.weather_observation).all()

    assert len(runs) == 1
    assert runs[0].job_name == "weather_observation_refresh"
    assert runs[0].status == "success"
    assert len(observations) == 2
    assert observations[0].source == "open-meteo"
