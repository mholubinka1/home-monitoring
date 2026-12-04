"""hive-app's weather jobs run on a Tick with the Outage Alert (spec:
feature-hive-app-weather-jobs-on-tick, ADR-0047).

Driven through a real Tick at chosen instants, with job_run in the test database
and ntfy captured by responses. The WeatherRetriever is a stand-in that counts
calls and fails on demand: the Open-Meteo requests themselves are covered by the
retriever's own tests."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import responses

from common.ntfy import NtfySettings
from common.outage_alert import build_tick
from common.tick import Tick
from hive_app.common.config import LocationSettings
from hive_app.data.mysql import model
from hive_app.data.mysql.client import MariaDBClient
from hive_app.main import _build_weather_retriever, weather_steps

TOPIC_URL = "https://ntfy.sh/home-monitoring-hive-weather-tick-test"
TEN_MINUTES = timedelta(minutes=10)
OBSERVATIONS = "weather_observation_refresh"
FORECAST = "weather_forecast_refresh"


class _Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 1, 1, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


class _Weather:
    """Stands in for WeatherRetriever: records each refresh's instant and
    raises while its failing rule says so."""

    def __init__(self, clock: _Clock) -> None:
        self._clock = clock
        self.observation_runs: list[datetime] = []
        self.forecast_runs: list[datetime] = []
        self.observations_fail: Callable[[datetime], bool] = lambda _: False
        self.forecast_fails: Callable[[datetime], bool] = lambda _: False

    def refresh(self) -> None:
        self.observation_runs.append(self._clock.now)
        if self.observations_fail(self._clock.now):
            raise RuntimeError("Open-Meteo HTTP 503")

    def refresh_forecast(self) -> None:
        self.forecast_runs.append(self._clock.now)
        if self.forecast_fails(self._clock.now):
            raise RuntimeError("Open-Meteo HTTP 503")


def _utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)  # type: ignore[misc]


def _seed_success(mariadb: MariaDBClient, name: str, ran_at: datetime) -> None:
    with mariadb.session_write_scope() as session:
        session.add(
            model.job_run(
                job_name=name,
                status="success",
                ran_at=ran_at.astimezone(UTC).replace(tzinfo=None),
            )
        )


def _weather_tick(
    mariadb: MariaDBClient, weather: _Weather, clock: _Clock, ntfy: NtfySettings | None
) -> Tick:
    steps = weather_steps(weather, mariadb, clock)  # type: ignore[arg-type]
    return build_tick("hive-app", steps, mariadb, clock, ntfy)


def _tick_every_ten_minutes(
    tick: Tick, clock: _Clock, first: datetime, last: datetime
) -> None:
    now = first
    while now <= last:
        clock.now = now
        worker = tick.tick(now)
        if worker is not None:
            worker.join(timeout=10)
        now += TEN_MINUTES


@responses.activate
def test_each_weather_refresh_runs_once_an_hour_at_the_05_tick(
    mariadb_client: MariaDBClient,
) -> None:
    # Given both weather refreshes last succeeded at 09:05
    _seed_success(mariadb_client, OBSERVATIONS, _utc(2026, 12, 7, 9, 5))
    _seed_success(mariadb_client, FORECAST, _utc(2026, 12, 7, 9, 5))
    clock = _Clock()
    weather = _Weather(clock)
    tick = _weather_tick(mariadb_client, weather, clock, None)

    # When the Tick runs every ten minutes from 09:15 to 12:55
    _tick_every_ten_minutes(
        tick, clock, _utc(2026, 12, 7, 9, 15), _utc(2026, 12, 7, 12, 55)
    )

    # Then each refresh ran at 10:05, 11:05 and 12:05 only
    hours = [_utc(2026, 12, 7, h, 5) for h in (10, 11, 12)]
    assert weather.observation_runs == hours
    assert weather.forecast_runs == hours


def _pushes() -> list[responses.Call]:
    return [call for call in responses.calls if call.request.url == TOPIC_URL]


def _titles() -> list[str]:
    return [call.request.headers["Title"] for call in _pushes()]


def _bodies() -> list[str]:
    return [
        call.request.body.decode("utf-8") if call.request.body else ""
        for call in _pushes()
    ]


def _job_runs(mariadb: MariaDBClient, name: str) -> list[tuple[str, datetime]]:
    with mariadb.session_read_scope() as session:
        rows = (
            session.query(model.job_run)
            .filter(model.job_run.job_name == name)
            .order_by(model.job_run.ran_at)
            .all()
        )
        return [(row.status, row.ran_at) for row in rows]


@responses.activate
def test_a_failed_observation_refresh_is_retried_at_the_next_tick(
    mariadb_client: MariaDBClient,
) -> None:
    # Given observations last succeeded at 09:05 and fail only at 10:05
    _seed_success(mariadb_client, OBSERVATIONS, _utc(2026, 12, 7, 9, 5))
    _seed_success(mariadb_client, FORECAST, _utc(2026, 12, 7, 9, 5))
    clock = _Clock()
    weather = _Weather(clock)
    weather.observations_fail = lambda now: now == _utc(2026, 12, 7, 10, 5)
    tick = _weather_tick(mariadb_client, weather, clock, None)

    # When the Tick runs every ten minutes from 10:05 to 10:55
    _tick_every_ten_minutes(
        tick, clock, _utc(2026, 12, 7, 10, 5), _utc(2026, 12, 7, 10, 55)
    )

    # Then it is retried at 10:15, and that success is recorded once
    assert weather.observation_runs == [
        _utc(2026, 12, 7, 10, 5),
        _utc(2026, 12, 7, 10, 15),
    ]
    assert [status for status, _ in _job_runs(mariadb_client, OBSERVATIONS)] == [
        "success",
        "failure",
        "success",
    ]


@responses.activate
def test_an_observation_refresh_failing_since_10_is_pushed_reminded_and_recovered(
    mariadb_client: MariaDBClient,
) -> None:
    # Given observations failing from 10:05 until 15:15, and ntfy configured
    responses.add(responses.POST, TOPIC_URL, status=200)
    _seed_success(mariadb_client, OBSERVATIONS, _utc(2026, 12, 7, 9, 5))
    _seed_success(mariadb_client, FORECAST, _utc(2026, 12, 7, 9, 5))
    clock = _Clock()
    weather = _Weather(clock)
    weather.observations_fail = lambda now: now < _utc(2026, 12, 7, 15, 15)
    tick = _weather_tick(
        mariadb_client, weather, clock, NtfySettings(topic_url=TOPIC_URL)
    )

    # When the Tick runs every ten minutes from 10:05 to 11:55
    _tick_every_ten_minutes(
        tick, clock, _utc(2026, 12, 7, 10, 5), _utc(2026, 12, 7, 11, 55)
    )

    # Then nothing is pushed yet
    assert _titles() == []

    # And at 12:05 one push names hive-app and lists the failing refresh
    _tick_every_ten_minutes(
        tick, clock, _utc(2026, 12, 7, 12, 5), _utc(2026, 12, 7, 12, 5)
    )
    assert _titles() == ["hive-app: jobs overdue"]
    assert _bodies() == [f"{OBSERVATIONS}: failing (Open-Meteo HTTP 503)"]

    # And a reminder at 15:05, then a recovered notice once 15:15 succeeds
    _tick_every_ten_minutes(
        tick, clock, _utc(2026, 12, 7, 12, 15), _utc(2026, 12, 7, 15, 25)
    )
    assert _titles() == [
        "hive-app: jobs overdue",
        "hive-app: jobs still overdue",
        "hive-app: jobs recovered",
    ]


@responses.activate
def test_a_forecast_refresh_failing_overnight_is_not_pushed_before_08_05(
    mariadb_client: MariaDBClient,
) -> None:
    # Given the forecast failing since its 21:00 Due Time, with the default
    # quiet hours 22:00-08:00 (local time equals UTC in December)
    responses.add(responses.POST, TOPIC_URL, status=200)
    _seed_success(mariadb_client, OBSERVATIONS, _utc(2026, 12, 7, 20, 5))
    _seed_success(mariadb_client, FORECAST, _utc(2026, 12, 7, 20, 5))
    clock = _Clock()
    weather = _Weather(clock)
    weather.forecast_fails = lambda _: True
    tick = _weather_tick(
        mariadb_client, weather, clock, NtfySettings(topic_url=TOPIC_URL)
    )

    # When the Tick runs every ten minutes from 21:05 to 07:55
    _tick_every_ten_minutes(
        tick, clock, _utc(2026, 12, 7, 21, 5), _utc(2026, 12, 8, 7, 55)
    )

    # Then nothing is pushed, and the held push goes out at 08:05
    assert _titles() == []
    _tick_every_ten_minutes(
        tick, clock, _utc(2026, 12, 8, 8, 5), _utc(2026, 12, 8, 8, 5)
    )
    assert _titles() == ["hive-app: jobs overdue"]
    assert _bodies() == [f"{FORECAST}: failing (Open-Meteo HTTP 503)"]


OPEN_METEO_ENDPOINT = "https://api.open-meteo.com/v1/forecast"


@responses.activate
def test_a_malformed_forecast_response_never_puts_coordinates_in_the_push(
    mariadb_client: MariaDBClient,
) -> None:
    # Given the real forecast refresh, and Open-Meteo answering with its echoed
    # coordinates but no daily forecast, from 10:05 on
    responses.add(responses.POST, TOPIC_URL, status=200)
    responses.add(
        responses.GET,
        OPEN_METEO_ENDPOINT,
        json={"latitude": 51.4, "longitude": -0.05, "timezone": "Europe/London"},
    )
    _seed_success(mariadb_client, FORECAST, _utc(2026, 12, 7, 9, 5))
    clock = _Clock()
    retriever = _build_weather_retriever(
        LocationSettings(latitude=51.4, longitude=-0.05), mariadb_client
    )
    steps = [
        step
        for step in weather_steps(retriever, mariadb_client, clock)
        if step.name == FORECAST
    ]
    tick = build_tick(
        "hive-app", steps, mariadb_client, clock, NtfySettings(topic_url=TOPIC_URL)
    )

    # When the forecast is Overdue at the 12:05 Tick
    _tick_every_ten_minutes(
        tick, clock, _utc(2026, 12, 7, 10, 5), _utc(2026, 12, 7, 12, 5)
    )

    # Then the push names the failing refresh and the missing field, but
    # carries no coordinates
    assert _titles() == ["hive-app: jobs overdue"]
    assert _bodies()[0].startswith(f"{FORECAST}: failing (")
    assert "daily" in _bodies()[0]
    assert "51.4" not in _bodies()[0]
    assert "-0.05" not in _bodies()[0]
