"""The facts a Thermostat Poll carries: Heating On, Evidence Poll, and whether it
holds a temperature. No database."""

from datetime import datetime

import pytest

from octopus_app.data.thermostat_poll import ThermostatPoll

POLLED_AT = datetime(2026, 11, 20, 18, 0)


def poll(
    state: str | None = "OFF",
    boost_active: bool | None = False,
    online: bool | None = True,
    target_temp: float | None = 19.0,
) -> ThermostatPoll:
    return ThermostatPoll(
        polled_at=POLLED_AT,
        current_temp=18.0,
        target_temp=target_temp,
        mode="SCHEDULE",
        state=state,
        boost_active=boost_active,
        online=online,
    )


@pytest.mark.parametrize(
    ("state", "boost_active", "heating_on"),
    [
        ("ON", False, True),
        ("OFF", True, True),
        ("OFF", False, False),
        (None, None, False),
    ],
)
def test_the_heating_is_on_when_the_thermostat_calls_for_heat_or_a_boost_runs(
    state: str | None, boost_active: bool | None, heating_on: bool
) -> None:
    assert poll(state=state, boost_active=boost_active).heating_on is heating_on


def test_an_offline_poll_calling_for_heat_still_counts_as_heating_on() -> None:
    assert poll(state="ON", online=False).heating_on is True


@pytest.mark.parametrize(
    ("online", "is_evidence"),
    [(True, True), (None, True), (False, False)],
)
def test_a_poll_is_evidence_unless_hive_reports_the_thermostat_offline(
    online: bool | None, is_evidence: bool
) -> None:
    assert poll(online=online).is_evidence is is_evidence


@pytest.mark.parametrize(
    ("target_temp", "online", "temp", "holds"),
    [
        (19.0, True, 19.0, True),
        (19.0, True, 19.2, True),  # the same half degree
        (19.0, True, 19.5, False),
        (None, True, 19.0, False),
        (19.0, False, 19.0, False),  # offline: stale target
    ],
)
def test_a_poll_holds_a_temperature_when_its_target_is_the_same_half_degree(
    target_temp: float | None, online: bool | None, temp: float, holds: bool
) -> None:
    assert poll(target_temp=target_temp, online=online).holds(temp) is holds
