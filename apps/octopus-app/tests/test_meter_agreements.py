from datetime import UTC, datetime

from octopus_app.data.meter_agreements import MeterAgreements
from octopus_app.data.octopus.model import Agreement

VARIABLE = "VAR-24-10-01"
AGILE = "AGILE-24-10-01"


def _agreement(
    product_code: str, valid_from: datetime, valid_to: datetime | None
) -> Agreement:
    return Agreement(
        tariff_code=f"E-1R-{product_code}-H", valid_from=valid_from, valid_to=valid_to
    )


def test_the_covering_agreement_is_the_one_whose_range_contains_the_instant() -> None:
    first = _agreement(
        VARIABLE, datetime(2025, 1, 1, tzinfo=UTC), datetime(2026, 1, 1, tzinfo=UTC)
    )
    open_ended = _agreement(AGILE, datetime(2026, 1, 1, tzinfo=UTC), None)
    agreements = MeterAgreements([first, open_ended])

    assert agreements.covering(datetime(2025, 6, 1, tzinfo=UTC)) is first
    # valid_to is exclusive: the renewal instant belongs to the next agreement
    assert agreements.covering(datetime(2026, 1, 1, tzinfo=UTC)) is open_ended
    assert agreements.covering(datetime(2030, 1, 1, tzinfo=UTC)) is open_ended
    assert agreements.covering(datetime(2024, 6, 1, tzinfo=UTC)) is None


def test_a_slot_no_agreement_covers_takes_the_latest_already_begun_or_the_first() -> (
    None
):
    first = _agreement(
        VARIABLE, datetime(2025, 1, 1, tzinfo=UTC), datetime(2025, 7, 1, tzinfo=UTC)
    )
    # a zero-width agreement inside the gap never counts as begun
    zero_width = _agreement(
        AGILE, datetime(2025, 7, 15, tzinfo=UTC), datetime(2025, 7, 15, tzinfo=UTC)
    )
    renewal = _agreement(
        VARIABLE, datetime(2025, 8, 1, tzinfo=UTC), datetime(2026, 1, 1, tzinfo=UTC)
    )
    agreements = MeterAgreements([renewal, zero_width, first])

    assert agreements.for_slot(datetime(2025, 3, 1, tzinfo=UTC)) is first
    # in the gap between the two contracts
    assert agreements.for_slot(datetime(2025, 7, 20, tzinfo=UTC)) is first
    # after the last contract ends, it is expected to renew
    assert agreements.for_slot(datetime(2026, 6, 1, tzinfo=UTC)) is renewal
    # before the first ever began
    assert agreements.for_slot(datetime(2024, 6, 1, tzinfo=UTC)) is first


def test_usage_on_the_current_tariff_runs_back_to_the_last_product_change() -> None:
    agile = _agreement(
        AGILE, datetime(2023, 1, 1, tzinfo=UTC), datetime(2024, 1, 1, tzinfo=UTC)
    )
    variable = _agreement(
        VARIABLE, datetime(2024, 1, 1, tzinfo=UTC), datetime(2025, 1, 1, tzinfo=UTC)
    )
    # a zero-width agreement on another product does not break the run
    zero_width = _agreement(
        AGILE, datetime(2025, 1, 15, tzinfo=UTC), datetime(2025, 1, 15, tzinfo=UTC)
    )
    # renewed onto the same product after a gap
    renewal = _agreement(
        VARIABLE, datetime(2025, 2, 1, tzinfo=UTC), datetime(2026, 1, 1, tzinfo=UTC)
    )
    current = _agreement(VARIABLE, datetime(2026, 1, 1, tzinfo=UTC), None)
    agreements = MeterAgreements([current, agile, renewal, zero_width, variable])

    assert agreements.usage_since(current) == datetime(2024, 1, 1, tzinfo=UTC)
    assert agreements.usage_since(agile) == datetime(2023, 1, 1, tzinfo=UTC)
