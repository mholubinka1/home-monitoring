from datetime import UTC, date, datetime
from decimal import Decimal

from octopus_app.data.octopus.model import Rate
from octopus_app.data.rate_segments import DayRates, local_midday

WINTER_DAY = date(2026, 1, 14)  # GMT: the local day is 00:00-24:00 UTC


def _rate(
    starts: datetime, ends: datetime, unit_rate: str, standing_charge: str
) -> Rate:
    return Rate(
        valid_from=starts,
        valid_to=ends,
        unit_rate=Decimal(unit_rate),
        standing_charge=Decimal(standing_charge),
    )


def test_a_fully_published_day_prices_each_segments_share_at_its_own_rate() -> None:
    night = _rate(
        datetime(2026, 1, 14, 0, 0, tzinfo=UTC),
        datetime(2026, 1, 14, 7, 0, tzinfo=UTC),
        "10",
        "40",
    )
    day = _rate(
        datetime(2026, 1, 14, 7, 0, tzinfo=UTC),
        datetime(2026, 1, 15, 0, 0, tzinfo=UTC),
        "30",
        "50",
    )

    rates = DayRates([night, day], WINTER_DAY)

    assert rates.fully_covered()
    assert rates.covers_midday()
    # 24 kWh spread evenly: 7 kWh at 10p and 17 kWh at 30p
    assert rates.variable_cost(Decimal(24)) == Decimal(580)
    # the segment covering local midday supplies the day's standing charge
    assert rates.standing_charge() == Decimal(50)


def test_a_half_published_day_prices_its_uncovered_hours_at_its_own_average() -> None:
    early = _rate(
        datetime(2026, 1, 14, 0, 0, tzinfo=UTC),
        datetime(2026, 1, 14, 6, 0, tzinfo=UTC),
        "10",
        "40",
    )
    morning = _rate(
        datetime(2026, 1, 14, 6, 0, tzinfo=UTC),
        datetime(2026, 1, 14, 12, 0, tzinfo=UTC),
        "20",
        "40",
    )

    rates = DayRates([early, morning], WINTER_DAY)

    assert not rates.fully_covered()
    assert not rates.covers_midday()  # published up to, not including, midday
    assert rates.average_unit_rate() == Decimal(15)
    # 24 kWh spread evenly: 6 kWh at 10p, 6 kWh at 20p, and the 12 kWh of
    # the unpublished afternoon at the published half's 15p average
    assert rates.variable_cost(Decimal(24)) == Decimal(360)


def test_on_a_spring_forward_day_the_standing_charge_is_read_at_13_00_local() -> None:
    # Sunday 2026-03-29 starts at 00:00 GMT and ends at 00:00 BST (23:00 UTC);
    # 12 hours after it starts is 12:00 UTC, 13:00 local.
    spring_day = date(2026, 3, 29)
    morning = _rate(
        datetime(2026, 3, 29, 0, 0, tzinfo=UTC),
        datetime(2026, 3, 29, 12, 0, tzinfo=UTC),
        "20",
        "40",
    )
    afternoon = _rate(
        datetime(2026, 3, 29, 12, 0, tzinfo=UTC),
        datetime(2026, 3, 29, 23, 0, tzinfo=UTC),
        "20",
        "50",
    )

    rates = DayRates([morning, afternoon], spring_day)

    assert local_midday(spring_day) == datetime(2026, 3, 29, 12, 0, tzinfo=UTC)
    assert rates.fully_covered()
    assert rates.covers_midday()
    assert rates.standing_charge() == Decimal(50)
