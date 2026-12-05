"""Each Local Day's Locked Gas Prediction: the Heating Model's expected gas for
the day as the day's own first successful forecast run left it (spec:
feature-gas-electricity-dashboard-review, issue #897)."""

from datetime import UTC, date, datetime, timedelta
from functools import partial

import pytest

from octopus_app.data import heating_model
from octopus_app.data.heating_job import HeatingModelJob
from octopus_app.data.heating_model import (
    BASELOAD_WINDOW_DAYS,
    FIT_WINDOW_DAYS,
    THRESHOLDS,
    WEIGHT_MAX,
)
from octopus_app.data.mysql.client import MariaDBClient

from .heating_history_fixtures import (
    seed_forecast_means,
    seed_gas_day,
    seed_planted_history,
    seed_weather_day,
    weather_forecast_table,
)

LAST_GAS_DAY = date(2026, 10, 12)
TODAY = date(2026, 10, 13)
NOW = datetime(2026, 10, 13, 3, 0, tzinfo=UTC)  # the 04:00 local (BST) daily run
HISTORY_DAYS = FIT_WINDOW_DAYS + BASELOAD_WINDOW_DAYS
COARSE_THRESHOLDS = tuple(t for t in THRESHOLDS if round(t * 2) == t * 2)
COARSE_WEIGHTS = (0.0, 0.2, 0.4, 0.6, WEIGHT_MAX)


@pytest.fixture(autouse=True)
def _coarse_fit_grid(monkeypatch: pytest.MonkeyPatch) -> None:
    # These tests are about what is kept, not the fit's precision.
    monkeypatch.setattr(
        heating_model,
        "fit_heating_model",
        partial(
            heating_model.fit_heating_model,
            thresholds=COARSE_THRESHOLDS,
            weights=COARSE_WEIGHTS,
        ),
    )


def test_the_first_run_of_the_day_locks_todays_prediction(
    mariadb_client: MariaDBClient,
) -> None:
    # Given a usable model's history and a weather forecast for the week
    seed_planted_history(mariadb_client, last_day=LAST_GAS_DAY, days=HISTORY_DAYS)
    seed_forecast_means(
        mariadb_client, {TODAY + timedelta(days=i): 6.0 + i for i in range(7)}
    )

    # When the day's first heating model run succeeds
    HeatingModelJob(mariadb_client).refresh(now=NOW)

    # Then today's prediction, and only today's, is locked with its model and time
    stored = mariadb_client.read_latest_heating_model()
    assert stored is not None
    forecast = {row.date: row for _, row in mariadb_client.read_heating_forecast_days()}
    locks = mariadb_client.read_heating_forecast_locks()
    assert [(model_id, row.date) for model_id, row, _ in locks] == [(stored.id, TODAY)]
    _, locked, locked_at = locks[0]
    assert locked == forecast[TODAY]
    assert locked_at == NOW.replace(tzinfo=None)


def _change_forecast_mean(client: MariaDBClient, day: date, mean: float) -> None:
    with client.session_write_scope() as session:
        session.execute(
            weather_forecast_table.update()
            .where(weather_forecast_table.c.target_date == day)
            .values(mean_temp=mean, max_temp=mean + 3.0)
        )


def test_a_later_run_that_day_leaves_the_locked_prediction_unchanged(
    mariadb_client: MariaDBClient,
) -> None:
    # Given today's prediction was locked by the day's first run
    seed_planted_history(mariadb_client, last_day=LAST_GAS_DAY, days=HISTORY_DAYS)
    seed_forecast_means(mariadb_client, {TODAY: 6.0, TODAY + timedelta(days=1): 7.0})
    job = HeatingModelJob(mariadb_client)
    job.refresh(now=NOW)
    [(_, locked, locked_at)] = mariadb_client.read_heating_forecast_locks()

    # When a later run that day sees a colder forecast for today
    _change_forecast_mean(mariadb_client, TODAY, 1.0)
    job.refresh(now=NOW + timedelta(hours=2))

    # Then the rolling forecast holds the new amount, and the lock the first one
    forecast = {row.date: row for _, row in mariadb_client.read_heating_forecast_days()}
    assert forecast[TODAY].expected_gas > locked.expected_gas
    assert mariadb_client.read_heating_forecast_locks() == [
        (_model_id(mariadb_client), locked, locked_at)
    ]


def _model_id(client: MariaDBClient) -> int:
    stored = client.read_latest_heating_model()
    assert stored is not None
    return stored.id


def test_the_next_days_first_run_locks_that_day_and_keeps_yesterdays(
    mariadb_client: MariaDBClient,
) -> None:
    # Given today's prediction is locked
    means, _ = seed_planted_history(
        mariadb_client, last_day=LAST_GAS_DAY, days=HISTORY_DAYS
    )
    seed_forecast_means(mariadb_client, {TODAY: 6.0, TODAY + timedelta(days=1): 7.0})
    job = HeatingModelJob(mariadb_client)
    job.refresh(now=NOW)
    [today_lock] = mariadb_client.read_heating_forecast_locks()

    # When the next day's first run succeeds, with today's weather and gas in
    seed_weather_day(mariadb_client, TODAY, means[LAST_GAS_DAY])
    seed_gas_day(mariadb_client, TODAY, 20.0)
    job.refresh(now=NOW + timedelta(days=1))

    # Then tomorrow is locked as its own run left it, and today's row is kept
    tomorrow = TODAY + timedelta(days=1)
    [(_, forecast)] = mariadb_client.read_heating_forecast_days()
    assert forecast.date == tomorrow
    assert mariadb_client.read_heating_forecast_locks() == [
        today_lock,
        (
            _model_id(mariadb_client),
            forecast,
            (NOW + timedelta(days=1)).replace(tzinfo=None),
        ),
    ]


def test_a_first_run_with_no_forecast_leaves_the_day_for_a_later_run_to_lock(
    mariadb_client: MariaDBClient,
) -> None:
    # Given the day's first run finds no weather forecast, so writes none
    seed_planted_history(mariadb_client, last_day=LAST_GAS_DAY, days=HISTORY_DAYS)
    job = HeatingModelJob(mariadb_client)
    assert job.refresh(now=NOW) is False  # so the Tick keeps the job due
    assert mariadb_client.read_heating_forecast_locks() == []

    # When the forecast arrives and a later run that day succeeds
    seed_forecast_means(mariadb_client, {TODAY: 6.0})
    later = NOW + timedelta(hours=2)
    assert job.refresh(now=later) is True

    # Then that later run locks today's prediction
    [(_, forecast)] = mariadb_client.read_heating_forecast_days()
    assert mariadb_client.read_heating_forecast_locks() == [
        (_model_id(mariadb_client), forecast, later.replace(tzinfo=None))
    ]


def test_a_forecast_without_a_row_for_today_reports_today_unlocked(
    mariadb_client: MariaDBClient,
) -> None:
    # Given no outdoor mean for yesterday, so today's row cannot be projected
    # although tomorrow's can
    seed_planted_history(
        mariadb_client, last_day=LAST_GAS_DAY - timedelta(days=1), days=HISTORY_DAYS
    )
    seed_forecast_means(mariadb_client, {TODAY: 6.0, TODAY + timedelta(days=1): 7.0})

    # When the day's first run succeeds
    locked = HeatingModelJob(mariadb_client).refresh(now=NOW)

    # Then it reports today unlocked, so the Tick keeps the job due
    assert [row.date for _, row in mariadb_client.read_heating_forecast_days()] == [
        TODAY + timedelta(days=1)
    ]
    assert locked is False
    assert mariadb_client.read_heating_forecast_locks() == []
