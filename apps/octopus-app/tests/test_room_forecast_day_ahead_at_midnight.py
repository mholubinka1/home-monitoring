"""The Day-Ahead Forecast calculated at midnight: each local day's forecast as at
its own midnight, retried until 01:00, under the Hive schedule as programmed
(ADR-0044).

London is on GMT in November, so local time is UTC."""

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest

from octopus_app.data.mysql import model
from octopus_app.data.mysql.client import MariaDBClient
from octopus_app.data.room_forecast_job import DayAheadNotCalculated, RoomForecastJob

from .room_forecast_fixtures import (  # noqa: F401  # pylint: disable=unused-import
    PINNED_WINDOWS,
    REGION,
    live_rows,
    seed_comfort,
    seed_reading,
    seed_schedule,
    seed_weather_forecast,
    slot_rows,
    thermal_model_client,
    weekly_schedule,
)

TUESDAY = date(2026, 11, 17)
WEDNESDAY_MIDNIGHT = datetime(2026, 11, 18, 0, 0, tzinfo=UTC)


def every_ten_minutes(day: int) -> list[datetime]:
    """The 144 row starts of a day in November 2026."""
    return [
        datetime(2026, 11, day, hour, minute)
        for hour in range(24)
        for minute in range(0, 60, 10)
    ]


def day_ahead_rows(client: MariaDBClient, scenario: str) -> list[Any]:
    rows = model.room_forecast_interval
    with client.session_read_scope() as session:
        return (
            session.query(rows)
            .filter(rows.kind == "day_ahead", rows.scenario == scenario)
            .order_by(rows.starts_at)
            .all()
        )


def seed_midnight_inputs(
    client: MariaDBClient, schedule: dict[str, Any] | None = None
) -> None:
    """A Wednesday schedule, weather from Tuesday 21:00 to Thursday 01:00 and a
    comfort temperature, so both scenarios can be forecast for Wednesday, at
    midnight or by an evening run."""
    seed_schedule(client, schedule or weekly_schedule({"wednesday": 19.0}))
    seed_weather_forecast(
        client, first=datetime(2026, 11, 17, 21), last=datetime(2026, 11, 19, 1)
    )
    seed_comfort(client, TUESDAY, 19.0)


def test_at_midnight_each_scenario_gets_the_new_days_rows_and_nothing_live_changes(
    client: MariaDBClient,
) -> None:
    # Given a fresh reading at 23:58 on Tuesday
    seed_midnight_inputs(client)
    seed_reading(client, WEDNESDAY_MIDNIGHT - timedelta(minutes=2), room=18.0)

    # When the check runs at midnight
    attempted = RoomForecastJob(client, REGION, PINNED_WINDOWS).refresh_day_ahead(
        WEDNESDAY_MIDNIGHT
    )

    # Then both scenarios have day-ahead rows for every 10 minutes of Wednesday,
    # stamped with the time of the attempt, and no live rows or slots were written
    assert attempted is True
    for scenario in ("current", "plan"):
        rows = day_ahead_rows(client, scenario)
        assert [row.starts_at for row in rows] == every_ten_minutes(18)
        assert {row.computed_at for row in rows} == {
            WEDNESDAY_MIDNIGHT.replace(tzinfo=None)
        }
        assert not live_rows(client, scenario)
        assert not slot_rows(client, scenario)


@pytest.mark.parametrize(
    "at",
    [
        datetime(2026, 11, 18, 14, 0, tzinfo=UTC),
        datetime(2026, 11, 18, 1, 0, tzinfo=UTC),
    ],
    ids=["14:00", "01:00"],
)
def test_outside_midnight_to_one_nothing_is_attempted(
    client: MariaDBClient, at: datetime
) -> None:
    # Given everything a calculation needs, with a fresh reading before midnight
    seed_midnight_inputs(client)
    seed_reading(client, WEDNESDAY_MIDNIGHT - timedelta(minutes=2), room=18.0)

    # When the check runs outside 00:00 to 01:00
    attempted = RoomForecastJob(client, REGION, PINNED_WINDOWS).refresh_day_ahead(at)

    # Then nothing is attempted and nothing is stored
    assert attempted is False
    assert not day_ahead_rows(client, "current")
    assert not day_ahead_rows(client, "plan")


def stored(client: MariaDBClient) -> dict[str, list[tuple[datetime, datetime]]]:
    """Each scenario's day-ahead (start, computed at) pairs."""
    return {
        scenario: [
            (row.starts_at, row.computed_at) for row in day_ahead_rows(client, scenario)
        ]
        for scenario in ("current", "plan")
    }


def test_a_day_already_calculated_at_midnight_is_not_calculated_again(
    client: MariaDBClient,
) -> None:
    # Given Wednesday was calculated at midnight
    seed_midnight_inputs(client)
    seed_reading(client, WEDNESDAY_MIDNIGHT - timedelta(minutes=2), room=18.0)
    job = RoomForecastJob(client, REGION, PINNED_WINDOWS)
    assert job.refresh_day_ahead(WEDNESDAY_MIDNIGHT) is True
    before = stored(client)

    # When the check runs again at 00:20
    attempted = job.refresh_day_ahead(WEDNESDAY_MIDNIGHT + timedelta(minutes=20))

    # Then nothing is attempted and the midnight rows stay as they were
    assert attempted is False
    assert stored(client) == before


def test_a_stale_reading_keeps_the_fallback_until_a_later_tick_finds_one_before_midnight(
    client: MariaDBClient,
) -> None:
    # Given the 22:00 hourly run left Wednesday's fallback rows, and the newest
    # reading before midnight is from 23:20, 40 minutes before it
    seed_midnight_inputs(client)
    evening = datetime(2026, 11, 17, 22, 0, tzinfo=UTC)
    seed_reading(client, evening - timedelta(minutes=5), room=18.0)
    job = RoomForecastJob(client, REGION, PINNED_WINDOWS)
    job.refresh(evening)
    seed_reading(client, datetime(2026, 11, 17, 23, 20, tzinfo=UTC), room=18.0)
    fallback = stored(client)

    # When the check runs at midnight, then the attempt fails, naming both
    # scenarios, and the fallback rows stay
    with pytest.raises(DayAheadNotCalculated, match="current, plan"):
        job.refresh_day_ahead(WEDNESDAY_MIDNIGHT)
    assert stored(client) == fallback

    # And when the 23:58 reading arrives late, together with one after midnight,
    # and the check runs at 00:10
    seed_reading(client, WEDNESDAY_MIDNIGHT - timedelta(minutes=2), room=17.0)
    seed_reading(client, WEDNESDAY_MIDNIGHT + timedelta(minutes=6), room=25.0)
    attempted = job.refresh_day_ahead(WEDNESDAY_MIDNIGHT + timedelta(minutes=10))

    # Then it calculates from the 23:58 reading, never the one after midnight
    assert attempted is True
    for scenario in ("current", "plan"):
        rows = day_ahead_rows(client, scenario)
        assert [row.starts_at for row in rows] == every_ten_minutes(18)
        assert rows[0].computed_at == datetime(2026, 11, 18, 0, 10)
        assert rows[0].room_temp < 17.1


def test_an_hourly_run_finishing_after_midnight_never_replaces_the_midnight_rows(
    client: MariaDBClient,
) -> None:
    # Given Wednesday was calculated at midnight
    seed_midnight_inputs(client)
    seed_reading(client, WEDNESDAY_MIDNIGHT - timedelta(minutes=4), room=18.0)
    job = RoomForecastJob(client, REGION, PINNED_WINDOWS)
    assert job.refresh_day_ahead(WEDNESDAY_MIDNIGHT) is True
    midnight_rows = stored(client)

    # When an hourly run that started at 23:59 on Tuesday stores its rows after it
    job.refresh(WEDNESDAY_MIDNIGHT - timedelta(minutes=1))

    # Then Wednesday's day-ahead rows are still the midnight ones
    assert stored(client) == midnight_rows


def test_with_no_comfort_temperature_current_is_calculated_and_the_plan_fallback_stays(
    client: MariaDBClient,
) -> None:
    # Given Wednesday's plan fallback rows from the 22:00 run, then the comfort
    # temperature is gone by midnight
    seed_midnight_inputs(client)
    evening = datetime(2026, 11, 17, 22, 0, tzinfo=UTC)
    seed_reading(client, evening - timedelta(minutes=5), room=18.0)
    job = RoomForecastJob(client, REGION, PINNED_WINDOWS)
    job.refresh(evening)
    plan_fallback = stored(client)["plan"]
    assert plan_fallback
    with client.session_write_scope() as session:
        session.query(model.comfort_day).delete()
    seed_reading(client, WEDNESDAY_MIDNIGHT - timedelta(minutes=2), room=18.0)

    # When the check runs at midnight, then the attempt fails for the plan only
    with pytest.raises(DayAheadNotCalculated, match="plan$"):
        job.refresh_day_ahead(WEDNESDAY_MIDNIGHT)

    # And current is calculated at midnight and the plan keeps its fallback
    assert {at for _, at in stored(client)["current"]} == {
        WEDNESDAY_MIDNIGHT.replace(tzinfo=None)
    }
    assert stored(client)["plan"] == plan_fallback


def test_a_weather_gap_during_the_day_stores_nothing_for_it(
    client: MariaDBClient,
) -> None:
    # Given the weather forecast stops at 18:00 on Wednesday
    seed_schedule(client, weekly_schedule({"wednesday": 19.0}))
    seed_weather_forecast(
        client, first=datetime(2026, 11, 17, 23), last=datetime(2026, 11, 18, 18)
    )
    seed_comfort(client, TUESDAY, 19.0)
    seed_reading(client, WEDNESDAY_MIDNIGHT - timedelta(minutes=2), room=18.0)

    # When the check runs at midnight, then the attempt fails and neither scenario
    # stores a partial day
    with pytest.raises(DayAheadNotCalculated, match="current, plan"):
        RoomForecastJob(client, REGION, PINNED_WINDOWS).refresh_day_ahead(
            WEDNESDAY_MIDNIGHT
        )
    assert stored(client) == {"current": [], "plan": []}


def test_an_unreadable_schedule_at_midnight_keeps_the_current_fallback(
    client: MariaDBClient,
) -> None:
    # Given Wednesday's fallback rows from the 22:00 run, then Hive's schedule
    # becomes unreadable before midnight
    seed_midnight_inputs(client)
    evening = datetime(2026, 11, 17, 22, 0, tzinfo=UTC)
    seed_reading(client, evening - timedelta(minutes=5), room=18.0)
    job = RoomForecastJob(client, REGION, PINNED_WINDOWS)
    job.refresh(evening)
    current_fallback = stored(client)["current"]
    assert current_fallback
    seed_schedule(client, {"monday": "not slots"})
    seed_reading(client, WEDNESDAY_MIDNIGHT - timedelta(minutes=2), room=18.0)

    # When the check runs at midnight, then the attempt fails for current only
    with pytest.raises(DayAheadNotCalculated, match="current$"):
        job.refresh_day_ahead(WEDNESDAY_MIDNIGHT)

    # And current keeps its fallback while the plan is calculated at midnight
    assert stored(client)["current"] == current_fallback
    assert {at for _, at in stored(client)["plan"]} == {
        WEDNESDAY_MIDNIGHT.replace(tzinfo=None)
    }


def test_a_hold_at_midnight_does_not_reach_the_current_day_ahead(
    client: MariaDBClient,
) -> None:
    # Given the Away Override holds 7 C at 23:58, and the programmed schedule asks
    # for 19 C all Wednesday
    seed_midnight_inputs(client)
    seed_reading(
        client,
        WEDNESDAY_MIDNIGHT - timedelta(minutes=2),
        room=18.0,
        mode="MANUAL",
        target_temp=7.0,
    )

    # When the check runs at midnight
    RoomForecastJob(client, REGION, PINNED_WINDOWS).refresh_day_ahead(
        WEDNESDAY_MIDNIGHT
    )

    # Then Wednesday's current day-ahead rows follow the schedule and heat
    assert sum(row.on_minutes for row in day_ahead_rows(client, "current")) > 0


# In June London is on BST, so local midnight is 23:00 UTC the evening before.
THURSDAY_JUNE_MIDNIGHT = datetime(2026, 6, 10, 23, 0, tzinfo=UTC)


def seed_june_inputs(client: MariaDBClient) -> None:
    """Thursday 11 June's schedule, weather and a comfort temperature, and a
    reading at 23:58 BST on Wednesday."""
    seed_schedule(client, weekly_schedule({"thursday": 19.0}))
    seed_weather_forecast(
        client, first=datetime(2026, 6, 10, 20), last=datetime(2026, 6, 12, 0)
    )
    seed_comfort(client, date(2026, 6, 10), 19.0)
    seed_reading(client, THURSDAY_JUNE_MIDNIGHT - timedelta(minutes=2), room=18.0)


def test_in_summer_time_the_check_calculates_the_bst_day_from_its_midnight(
    client: MariaDBClient,
) -> None:
    # Given everything a calculation needs on Wednesday night in June
    seed_june_inputs(client)

    # When the check runs at 00:10 BST (23:10 UTC)
    attempted = RoomForecastJob(client, REGION, PINNED_WINDOWS).refresh_day_ahead(
        THURSDAY_JUNE_MIDNIGHT + timedelta(minutes=10)
    )

    # Then Thursday's rows run from 23:00 UTC on Wednesday for the whole BST day
    assert attempted is True
    for scenario in ("current", "plan"):
        rows = day_ahead_rows(client, scenario)
        assert len(rows) == 144
        assert rows[0].starts_at == THURSDAY_JUNE_MIDNIGHT.replace(tzinfo=None)
        assert rows[-1].starts_at == datetime(2026, 6, 11, 22, 50)


def test_in_summer_time_2350_bst_is_still_the_day_before(
    client: MariaDBClient,
) -> None:
    # Given everything a calculation needs on Wednesday night in June
    seed_june_inputs(client)

    # When the check runs at 23:50 BST (22:50 UTC)
    attempted = RoomForecastJob(client, REGION, PINNED_WINDOWS).refresh_day_ahead(
        THURSDAY_JUNE_MIDNIGHT - timedelta(minutes=10)
    )

    # Then nothing is attempted
    assert attempted is False
    assert stored(client) == {"current": [], "plan": []}
