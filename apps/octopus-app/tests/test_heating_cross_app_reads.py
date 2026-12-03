import math
from datetime import date, datetime

from octopus_app.data.mysql.client import (
    MariaDBClient,
    heating_status_table,
    weather_forecast_table,
)
from octopus_app.data.thermostat_poll import ThermostatPoll


def _seed_forecast(
    client: MariaDBClient, target_date: date, mean_temp: float | None
) -> None:
    with client.session_write_scope() as session:
        session.execute(
            weather_forecast_table.insert().values(
                id=f"test-{target_date.isoformat()}",
                source="test",
                target_date=target_date,
                max_temp=20.0,
                mean_temp=mean_temp,
                fetched_at=datetime(2026, 10, 14),
            )
        )


def test_forecast_mean_temperatures_are_read_for_the_inclusive_range(
    mariadb_client: MariaDBClient,
) -> None:
    for day, mean in [(14, 9.0), (15, 8.5), (16, 7.0), (17, 6.0)]:
        _seed_forecast(mariadb_client, date(2026, 10, day), mean)

    means = mariadb_client.read_weather_forecast_mean_temps(
        date(2026, 10, 15), date(2026, 10, 16)
    )

    assert means == {date(2026, 10, 15): 8.5, date(2026, 10, 16): 7.0}


def test_a_missing_or_non_finite_forecast_mean_is_treated_as_no_forecast(
    mariadb_client: MariaDBClient,
) -> None:
    _seed_forecast(mariadb_client, date(2026, 10, 15), None)
    _seed_forecast(mariadb_client, date(2026, 10, 16), math.nan)
    _seed_forecast(mariadb_client, date(2026, 10, 17), math.inf)
    _seed_forecast(mariadb_client, date(2026, 10, 18), 5.0)

    means = mariadb_client.read_weather_forecast_mean_temps(
        date(2026, 10, 15), date(2026, 10, 18)
    )

    assert means == {date(2026, 10, 18): 5.0}


def test_forecast_mean_temperatures_are_empty_when_hive_app_has_never_run(
    mariadb_client_without_weather_tables: MariaDBClient,
) -> None:
    means = mariadb_client_without_weather_tables.read_weather_forecast_mean_temps(
        date(2026, 10, 15), date(2026, 10, 16)
    )

    assert means == {}


def _seed_polls(client: MariaDBClient, *polls: ThermostatPoll) -> None:
    with client.session_write_scope() as session:
        session.execute(
            heating_status_table.insert(),
            [
                {
                    "polled_at": poll.polled_at,
                    "current_temp": poll.current_temp,
                    "target_temp": poll.target_temp,
                    "mode": poll.mode,
                    "state": poll.state,
                    "boost_active": poll.boost_active,
                    "online": poll.online,
                    "schedule": {"now": "ignored"},
                }
                for poll in polls
            ],
        )


def _poll(minute: int, **fields: object) -> ThermostatPoll:
    values: dict[str, object] = {
        "polled_at": datetime(2026, 11, 20, 18, minute),
        "current_temp": 18.0,
        "target_temp": 19.0,
        "mode": "SCHEDULE",
        "state": "OFF",
        "boost_active": False,
        "online": True,
    } | fields
    return ThermostatPoll(**values)  # type: ignore[arg-type]


def test_a_window_of_thermostat_polls_is_read_from_its_start_up_to_its_end(
    mariadb_client: MariaDBClient,
) -> None:
    before = _poll(0)
    at_start = _poll(2, current_temp=18.5, state="ON")
    inside = _poll(4, target_temp=None, mode="MANUAL", boost_active=True, online=False)
    at_end = _poll(6)
    _seed_polls(mariadb_client, inside, at_end, before, at_start)

    polls = mariadb_client.read_thermostat_polls(
        datetime(2026, 11, 20, 18, 2), datetime(2026, 11, 20, 18, 6)
    )

    assert polls == [at_start, inside]


def test_a_window_of_thermostat_polls_is_empty_when_hive_app_has_never_run(
    mariadb_client_without_weather_tables: MariaDBClient,
) -> None:
    polls = mariadb_client_without_weather_tables.read_thermostat_polls(
        datetime(2026, 11, 20, 18, 0), datetime(2026, 11, 20, 19, 0)
    )

    assert polls == []


def test_the_latest_thermostat_poll_is_the_newest_at_or_before_the_bound(
    mariadb_client: MariaDBClient,
) -> None:
    oldest = _poll(0)
    at_bound = _poll(2, mode="MANUAL", target_temp=10.0, online=None)
    newest = _poll(4, state="ON", boost_active=True)
    _seed_polls(mariadb_client, newest, oldest, at_bound)

    assert (
        mariadb_client.read_latest_thermostat_poll(datetime(2026, 11, 20, 18, 3))
        == at_bound
    )
    assert (
        mariadb_client.read_latest_thermostat_poll(datetime(2026, 11, 20, 18, 2))
        == at_bound
    )
    assert mariadb_client.read_latest_thermostat_poll() == newest


def test_there_is_no_latest_thermostat_poll_when_hive_app_has_never_run(
    mariadb_client_without_weather_tables: MariaDBClient,
) -> None:
    assert mariadb_client_without_weather_tables.read_latest_thermostat_poll() is None
