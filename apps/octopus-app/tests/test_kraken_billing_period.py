from datetime import date

import pytest
import requests
import responses

from octopus_app.common.config import OctopusAPISettings
from octopus_app.common.exceptions import APIError
from octopus_app.data.octopus.kraken import BillingPeriodClient, KrakenTransport
from octopus_app.data.octopus.model import BillingPeriod

GRAPHQL_ENDPOINT = "https://api.oegb-kraken.energy/v1/graphql/"


def _mock_token_mint() -> None:
    responses.add(
        responses.POST,
        GRAPHQL_ENDPOINT,
        json={"data": {"obtainKrakenToken": {"token": "kraken-jwt-token"}}},
        status=200,
    )


def _mock_billing_options(start: str, end: object, is_fixed: bool) -> None:
    responses.add(
        responses.POST,
        GRAPHQL_ENDPOINT,
        json={
            "data": {
                "account": {
                    "billingOptions": {
                        "currentBillingPeriodStartDate": start,
                        "currentBillingPeriodEndDate": end,
                        "isFixed": is_fixed,
                    }
                }
            }
        },
        status=200,
    )


def _charge(start: str, title: str = "Electricity", is_reversed: bool = False) -> dict:
    return {
        "__typename": "Charge",
        "title": title,
        "isReversed": is_reversed,
        "consumption": {"startDate": start},
    }


def _statement(*charges: dict) -> dict:
    return {
        "billType": "STATEMENT",
        "transactions": {"edges": [{"node": charge} for charge in charges]},
    }


def _mock_billing_with_statements(*statements: dict) -> None:
    # Statements newest first, as Kraken's account.bills lists them. The
    # billingOptions dates mimic the drifted statement window (the day after
    # a statement issued late on the 10th), which the charges must override.
    responses.add(
        responses.POST,
        GRAPHQL_ENDPOINT,
        json={
            "data": {
                "account": {
                    "billingOptions": {
                        "currentBillingPeriodStartDate": "2026-12-09",
                        "currentBillingPeriodEndDate": None,
                        "isFixed": False,
                    },
                    "bills": {"edges": [{"node": s} for s in statements]},
                }
            }
        },
        status=200,
    )


def _client() -> BillingPeriodClient:
    settings = OctopusAPISettings(account_number="A-1234ABCD", api_key="sk_live_test")
    return BillingPeriodClient(settings, KrakenTransport())


TODAY = date(2026, 12, 16)


@responses.activate
def test_billing_period_follows_the_charges_start_day_not_a_late_statement() -> None:
    _mock_token_mint()
    _mock_billing_with_statements(
        _statement(_charge("2026-11-05", "Gas"), _charge("2026-11-05"))
    )

    billing_period = _client().get_current_billing_period(date(2026, 12, 16))

    assert billing_period == BillingPeriod(
        start=date(2026, 12, 5), end=date(2027, 1, 4)
    )


@pytest.mark.parametrize(
    ("today", "expected"),
    [
        (date(2027, 1, 4), BillingPeriod(date(2026, 12, 5), date(2027, 1, 4))),
        (date(2027, 1, 5), BillingPeriod(date(2027, 1, 5), date(2027, 2, 4))),
    ],
)
@responses.activate
def test_billing_period_rolls_over_on_the_charges_start_day_before_a_new_statement(
    today: date, expected: BillingPeriod
) -> None:
    _mock_token_mint()
    _mock_billing_with_statements(_statement(_charge("2026-11-05")))

    assert _client().get_current_billing_period(today) == expected


@responses.activate
def test_isFixed_true_shifts_both_kraken_dates_back_one_day() -> None:
    _mock_token_mint()
    _mock_billing_options("2026-07-06", "2026-08-05", is_fixed=True)

    billing_period = _client().get_current_billing_period(TODAY)

    assert billing_period.start == date(2026, 7, 5)
    assert billing_period.end == date(2026, 8, 4)


@responses.activate
def test_isFixed_false_derives_the_tariff_window_a_day_before_krakens_ledger_dates() -> (
    None
):
    _mock_token_mint()
    _mock_billing_options("2026-07-06", None, is_fixed=False)

    billing_period = _client().get_current_billing_period(TODAY)

    assert billing_period.start == date(2026, 7, 5)
    assert billing_period.end == date(2026, 8, 4)


@responses.activate
def test_isFixed_false_pins_the_day_before_same_day_next_month_shape() -> None:
    # A second, independent data point (different month, different
    # day-of-month, no clamping involved) pinning the general shape:
    # [day X, day X-1 of next month], not [day X, day X (same)].
    _mock_token_mint()
    _mock_billing_options("2026-03-15", None, is_fixed=False)

    billing_period = _client().get_current_billing_period(TODAY)

    assert billing_period.start == date(2026, 3, 14)
    assert billing_period.end == date(2026, 4, 13)


@responses.activate
def test_isFixed_false_clamps_to_the_last_valid_day_of_a_shorter_month() -> None:
    _mock_token_mint()
    _mock_billing_options("2026-01-31", None, is_fixed=False)

    billing_period = _client().get_current_billing_period(TODAY)

    assert billing_period.start == date(2026, 1, 30)
    assert billing_period.end == date(2026, 2, 27)


@responses.activate
def test_isFixed_false_clamps_correctly_across_a_leap_year_february() -> None:
    _mock_token_mint()
    _mock_billing_options("2028-01-31", None, is_fixed=False)

    billing_period = _client().get_current_billing_period(TODAY)

    assert billing_period.start == date(2028, 1, 30)
    assert billing_period.end == date(2028, 2, 28)


@responses.activate
def test_isFixed_false_rolls_over_a_year_boundary() -> None:
    _mock_token_mint()
    _mock_billing_options("2026-12-15", None, is_fixed=False)

    billing_period = _client().get_current_billing_period(TODAY)

    assert billing_period.start == date(2026, 12, 14)
    assert billing_period.end == date(2027, 1, 13)


@responses.activate
def test_token_mint_failure_raises_a_clear_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("octopus_app.common.decorator.time.sleep", lambda seconds: None)
    responses.add(
        responses.POST,
        GRAPHQL_ENDPOINT,
        json={"errors": [{"message": "Invalid API key"}]},
        status=200,
    )

    with pytest.raises(APIError, match="Invalid API key"):
        _client().get_current_billing_period(TODAY)


@responses.activate
def test_billing_options_query_failure_raises_a_clear_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("octopus_app.common.decorator.time.sleep", lambda seconds: None)
    _mock_token_mint()
    responses.add(
        responses.POST,
        GRAPHQL_ENDPOINT,
        json={"detail": "server error"},
        status=500,
    )

    with pytest.raises(APIError, match="server error"):
        _client().get_current_billing_period(TODAY)


@responses.activate
def test_connection_failure_raises_a_descriptive_runtime_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("octopus_app.common.decorator.time.sleep", lambda seconds: None)
    responses.add(
        responses.POST,
        GRAPHQL_ENDPOINT,
        body=requests.exceptions.ConnectTimeout("connection timed out"),
    )

    with pytest.raises(RuntimeError, match="mint Kraken token.*connection timed out"):
        _client().get_current_billing_period(TODAY)


@responses.activate
def test_every_call_re_authenticates_rather_than_reusing_a_cached_token() -> None:
    _mock_token_mint()
    _mock_billing_options("2026-07-06", "2026-08-05", is_fixed=True)
    _mock_token_mint()
    _mock_billing_options("2026-08-06", "2026-09-05", is_fixed=True)
    client = _client()

    client.get_current_billing_period(TODAY)
    client.get_current_billing_period(TODAY)

    token_mint_calls = [
        call
        for call in responses.calls
        if "obtainKrakenToken" in call.request.body.decode()
    ]
    assert len(token_mint_calls) == 2


def test_isFixed_true_with_no_end_date_raises_rather_than_silently_falling_back() -> (
    None
):
    # isFixed: true with a null end date contradicts Kraken's own schema
    # ("Null if the account is on flexible billing") -- a genuine contract
    # violation, not the expected flexible-billing case. Falling through to
    # the flexible-billing month-clamp math here would fabricate a plausible
    # -looking date instead of surfacing the anomaly.
    with pytest.raises(ValueError, match="isFixed.*true"):
        BillingPeriod.from_billing_options(date(2026, 7, 6), None, is_fixed=True)


@responses.activate
def test_a_mid_period_price_change_split_does_not_move_the_cycle() -> None:
    # A price change on 01 Oct splits each fuel's charge in two; the split's
    # later start must not become the cycle day.
    _mock_token_mint()
    _mock_billing_with_statements(
        _statement(
            _charge("2026-10-01"),
            _charge("2026-10-01", "Gas"),
            _charge("2026-09-05"),
            _charge("2026-09-05", "Gas"),
        )
    )

    billing_period = _client().get_current_billing_period(date(2026, 10, 20))

    assert billing_period == BillingPeriod(date(2026, 10, 5), date(2026, 11, 4))


@responses.activate
def test_a_statement_without_charges_is_skipped_for_an_older_one() -> None:
    _mock_token_mint()
    _mock_billing_with_statements(
        _statement({"__typename": "Payment", "title": "Direct debit"}),
        {},  # a bill that is not a statement carries no transactions
        _statement(_charge("2026-11-05"), _charge("2026-11-05", "Gas")),
    )

    billing_period = _client().get_current_billing_period(TODAY)

    assert billing_period == BillingPeriod(date(2026, 12, 5), date(2027, 1, 4))


@responses.activate
def test_a_reversed_charge_does_not_anchor_the_cycle() -> None:
    _mock_token_mint()
    _mock_billing_with_statements(
        _statement(_charge("2026-10-20", is_reversed=True), _charge("2026-11-05"))
    )

    billing_period = _client().get_current_billing_period(TODAY)

    assert billing_period == BillingPeriod(date(2026, 12, 5), date(2027, 1, 4))


@responses.activate
def test_with_no_charge_on_any_statement_the_statement_window_rule_applies(
    caplog: pytest.LogCaptureFixture,
) -> None:
    _mock_token_mint()
    responses.add(
        responses.POST,
        GRAPHQL_ENDPOINT,
        json={
            "data": {
                "account": {
                    "billingOptions": {
                        "currentBillingPeriodStartDate": "2026-07-06",
                        "currentBillingPeriodEndDate": None,
                        "isFixed": False,
                    },
                    "bills": {
                        "edges": [
                            {"node": _statement({"__typename": "Payment"})},
                            {"node": {}},
                        ]
                    },
                }
            }
        },
        status=200,
    )

    with caplog.at_level("WARNING"):
        billing_period = _client().get_current_billing_period(TODAY)

    assert billing_period == BillingPeriod(date(2026, 7, 5), date(2026, 8, 4))
    assert "statement window" in caplog.text


@pytest.mark.parametrize(
    ("today", "expected"),
    [
        (date(2026, 2, 15), BillingPeriod(date(2026, 1, 31), date(2026, 2, 27))),
        (date(2026, 3, 31), BillingPeriod(date(2026, 3, 31), date(2026, 4, 29))),
    ],
)
@responses.activate
def test_a_cycle_on_the_31st_clamps_in_short_months_without_drifting(
    today: date, expected: BillingPeriod
) -> None:
    _mock_token_mint()
    _mock_billing_with_statements(_statement(_charge("2026-01-31")))

    assert _client().get_current_billing_period(today) == expected


@responses.activate
def test_the_newest_statement_with_charges_anchors_the_cycle_over_older_ones() -> None:
    _mock_token_mint()
    _mock_billing_with_statements(
        _statement(_charge("2026-11-05")), _statement(_charge("2026-10-03"))
    )

    billing_period = _client().get_current_billing_period(TODAY)

    assert billing_period == BillingPeriod(date(2026, 12, 5), date(2027, 1, 4))
