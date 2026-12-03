"""Forecast Inputs: everything a Room Forecast starts from, read once as at one
instant, or the reason it cannot start.

London is on GMT in November, so local time is UTC."""

from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Any

import pytest

from octopus_app.data import forecast_inputs, room_forecast
from octopus_app.data.forecast_inputs import ForecastInputs, Unusable
from octopus_app.data.model import RoomForecastSlotRecord
from octopus_app.data.mysql.client import MariaDBClient

from .room_forecast_fixtures import (  # noqa: F401  # pylint: disable=unused-import
    NOW,
    REGION,
    seed_comfort,
    seed_plan_inputs,
    seed_reading,
    seed_schedule,
    seed_weather_forecast,
    thermal_model_client,
    usable_model,
    weekly_schedule,
)

END = datetime(2026, 11, 19)  # the end of tomorrow, naive UTC
TOMORROW = (datetime(2026, 11, 18), END)


def _as_at(client: MariaDBClient) -> ForecastInputs | Unusable:
    return forecast_inputs.as_at(client, REGION, NOW, END, TOMORROW)


def _no_model(client: MariaDBClient) -> None:
    seed_plan_inputs(client)


def _no_reading(client: MariaDBClient) -> None:
    client.write_thermal_model(usable_model())
    seed_schedule(client, weekly_schedule())
    seed_weather_forecast(client, first=datetime(2026, 11, 17, 13), last=END)


def _stale_reading(client: MariaDBClient) -> None:
    client.write_thermal_model(usable_model())
    seed_reading(client, NOW - timedelta(minutes=31), room=18.0)
    seed_schedule(client, weekly_schedule())
    seed_weather_forecast(client, first=datetime(2026, 11, 17, 13), last=END)


def _no_first_hour_weather(client: MariaDBClient) -> None:
    client.write_thermal_model(usable_model())
    seed_reading(client, NOW - timedelta(minutes=5), room=18.0)
    seed_schedule(client, weekly_schedule())
    # Nothing for 14:00, the reading's hour.
    seed_weather_forecast(client, first=datetime(2026, 11, 17, 16), last=END)


@pytest.mark.parametrize(
    ("seed", "reason"),
    [
        (_no_model, "no usable thermal model"),
        (_no_reading, "no thermostat reading"),
        (_stale_reading, "the newest reading is stale"),
        (_no_first_hour_weather, "no weather for the first hour"),
    ],
)
def test_the_forecast_cannot_start_without_a_model_a_fresh_reading_or_first_hour_weather(
    mariadb_client: MariaDBClient,
    seed: Callable[[MariaDBClient], None],
    reason: str,
) -> None:
    seed(mariadb_client)

    assert _as_at(mariadb_client) == Unusable(reason)


def _seed_usable(client: MariaDBClient, mode: str = "SCHEDULE", **poll: Any) -> None:
    """A fresh reading of 18 C in `mode`, a 7 C schedule and weather to the end
    of tomorrow; the `client` fixture holds a usable model."""
    seed_reading(client, NOW - timedelta(minutes=5), room=18.0, mode=mode, **poll)
    seed_schedule(client, weekly_schedule())
    seed_weather_forecast(client, first=datetime(2026, 11, 17, 14), last=END)


def _snapshot(client: MariaDBClient) -> ForecastInputs:
    inputs = _as_at(client)
    assert isinstance(inputs, ForecastInputs), inputs
    return inputs


@pytest.mark.parametrize(
    ("mode", "poll", "hold"),
    [
        ("MANUAL", {"target_temp": 16.0}, 16.0),
        ("OFF", {"target_temp": 16.0}, room_forecast.NO_TARGET),
        ("MANUAL", {"target_temp": 16.0, "boost_active": True}, None),
        ("SCHEDULE", {"target_temp": 16.0}, None),
    ],
)
def test_the_hold_is_the_manual_target_no_heating_when_off_and_none_otherwise(
    client: MariaDBClient, mode: str, poll: dict[str, Any], hold: float | None
) -> None:
    # MANUAL with no boost (the Away Override, or set by hand) holds its target;
    # OFF will not heat; a boost or the schedule follows the Hive schedule.
    _seed_usable(client, mode, **poll)

    assert _snapshot(client).hold == hold


def test_the_comfort_target_keeps_yesterdays_value_for_a_window_opened_yesterday(
    client: MariaDBClient,
) -> None:
    # Given yesterday's comfort temperature of 18 C and today's of 19 C
    _seed_usable(client)
    seed_comfort(client, date(2026, 11, 16), 18.0, quiet_count=0)
    seed_comfort(client, date(2026, 11, 17), 19.0, quiet_count=0)

    target = _snapshot(client).comfort_target

    # Then a window still open after midnight keeps the value of the day it
    # opened on, and today's and tomorrow's windows take today's.
    assert callable(target)
    assert target(date(2026, 11, 16)) == 18.0
    assert target(date(2026, 11, 17)) == 19.0
    assert target(date(2026, 11, 18)) == 19.0


def test_there_is_no_comfort_target_without_a_comfort_temperature(
    client: MariaDBClient,
) -> None:
    _seed_usable(client)

    assert _snapshot(client).comfort_target is None


def test_the_snapshot_holds_the_latest_weekly_schedule(client: MariaDBClient) -> None:
    _seed_usable(client)
    seed_schedule(client, weekly_schedule({"tuesday": 19.0}))

    schedule = _snapshot(client).schedule

    assert schedule.readable
    assert schedule.target_at(datetime(2026, 11, 17, 12)) == 19.0


def test_with_no_stored_weekly_schedule_the_snapshots_schedule_is_unreadable(
    client: MariaDBClient,
) -> None:
    seed_reading(client, NOW - timedelta(minutes=5), room=18.0)
    seed_weather_forecast(client, first=datetime(2026, 11, 17, 14), last=END)

    assert not _snapshot(client).schedule.readable


def _plan_slot(day: date, starts_at: datetime) -> RoomForecastSlotRecord:
    return RoomForecastSlotRecord(
        day,
        "plan",
        0,
        starts_at,
        starts_at + timedelta(hours=2),
        19.0,
        datetime(2026, 11, 17, 3),
    )


def test_the_snapshot_holds_the_stored_plan_slots_from_two_days_ago_to_tomorrow(
    client: MariaDBClient,
) -> None:
    # A reading just before midnight is dated the day before, and the plan can
    # name the day before that, so the slots of today-2 to today+1 are kept.
    _seed_usable(client)
    stored = {
        day: _plan_slot(
            day, datetime.combine(day, datetime.min.time()) + timedelta(hours=5)
        )
        for day in (date(2026, 11, 14) + timedelta(days=offset) for offset in range(5))
    }
    client.replace_room_forecast_slots("plan", list(stored.values()))

    held = _snapshot(client).stored_plan_slots

    assert held == {
        day: stored[day] for day in sorted(stored) if day >= date(2026, 11, 15)
    }
