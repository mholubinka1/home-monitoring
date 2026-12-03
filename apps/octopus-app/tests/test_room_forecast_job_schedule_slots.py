"""The Room Forecast job clears a scenario's stored slots when it skips that
scenario. The slots' shapes are tested in test_forecast_scenario.

London is on GMT in November, so local time is UTC. The schedule is made up: 7 C
all week, except Tuesday's slot at 19 C from 05:40 to 06:25."""

from datetime import UTC, datetime, timedelta

from octopus_app.data.mysql.client import MariaDBClient
from octopus_app.data.room_forecast_job import RoomForecastJob

from . import room_forecast_fixtures
from .room_forecast_fixtures import (  # noqa: F401  # pylint: disable=unused-import
    PINNED_WINDOWS,
    REGION,
    seed_comfort,
    seed_plan_inputs,
    seed_reading,
    seed_schedule,
    seed_weather_forecast,
    slot_rows,
    thermal_model_client,
    tuesday_slot_schedule,
)

# A Tuesday, ten minutes into the 05:00 hour.
NOW = datetime(2026, 11, 17, 5, 10, tzinfo=UTC)
# The fixtures' own time: Tuesday afternoon.
NOW_PLAN = room_forecast_fixtures.NOW


def test_an_unreadable_schedule_removes_the_earlier_slots(
    client: MariaDBClient,
) -> None:
    # Given slots stored by an earlier run
    seed_reading(client, NOW - timedelta(minutes=5), room=16.0)
    seed_schedule(client, tuesday_slot_schedule())
    seed_weather_forecast(
        client, first=datetime(2026, 11, 17, 5), last=datetime(2026, 11, 19, 0)
    )
    RoomForecastJob(client, REGION, PINNED_WINDOWS).refresh(NOW)
    assert slot_rows(client, "current")

    # When the weekly schedule becomes unreadable and the job runs
    seed_schedule(client, {"tuesday": "unreadable"})
    RoomForecastJob(client, REGION, PINNED_WINDOWS).refresh(NOW)

    # Then no current slots remain
    assert not slot_rows(client, "current")


def test_no_comfort_temperature_removes_the_earlier_plan_slots(
    client: MariaDBClient,
) -> None:
    # Given plan slots stored by an earlier run
    seed_plan_inputs(client, room=14.0)
    seed_comfort(client, NOW_PLAN.date(), 19.3)
    RoomForecastJob(client, REGION, PINNED_WINDOWS).refresh(NOW_PLAN)
    assert slot_rows(client, "plan")

    # When the comfort temperature is gone and the job runs
    seed_comfort(client, NOW_PLAN.date(), None)
    RoomForecastJob(client, REGION, PINNED_WINDOWS).refresh(NOW_PLAN)

    # Then no plan slots remain
    assert not slot_rows(client, "plan")
