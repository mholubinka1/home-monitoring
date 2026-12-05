"""Daily Gas shows each day's predicted gas beside its actual, and the outdoor
forecast for the week ahead (spec: feature-gas-electricity-dashboard-review,
issue #899)."""

import json
from pathlib import Path
from typing import Any

GRAFANA_DIR = Path(__file__).resolve().parents[3] / "data" / "grafana"
DASHBOARD = GRAFANA_DIR / "gas-heating-dashboard.json"
QUERIES_DOCUMENT = GRAFANA_DIR / "mariadb" / "gas-heating-queries.md"
DAILY_GAS = "Daily Gas and Outdoor Temperature (${gas_unit})"
TODAY_LOCAL = "DATE(CONVERT_TZ(UTC_TIMESTAMP(), 'UTC', '${timezone}'))"


def _panel() -> dict[str, Any]:
    panels = json.loads(DASHBOARD.read_text(encoding="utf-8"))["panels"]
    return next(p for p in panels if p["title"] == DAILY_GAS)


def _targets() -> dict[str, str]:
    return {t["refId"]: t["rawSql"] for t in _panel()["targets"]}


def _overrides() -> dict[str, dict[str, Any]]:
    return {
        o["matcher"]["options"]: {p["id"]: p["value"] for p in o["properties"]}
        for o in _panel()["fieldConfig"]["overrides"]
    }


def test_predicted_gas_takes_past_days_from_the_lock_and_today_on_from_the_forecast() -> (
    None
):
    targets = _targets()

    for ref, column in (("D", "expected_kwh"), ("E", "expected_unit_cost_gbp")):
        sql = targets[ref]
        assert f"AS {column}" in sql, ref
        # past days: the Locked Gas Prediction; today on: the rolling forecast
        assert "FROM heating_forecast_lock" in sql, ref
        assert f"< {TODAY_LOCAL}" in sql, ref
        assert "FROM heating_forecast_day" in sql, ref
        assert f">= {TODAY_LOCAL}" in sql, ref
        # the second half of the day, beside the actual bar in the first half
        assert "INTERVAL 12 HOUR" in sql, ref
    # actual bars stay at local midnight, and bars are drawn after their time
    assert "INTERVAL 12 HOUR" not in targets["A"]
    assert "INTERVAL 12 HOUR" not in targets["B"]
    assert _panel()["fieldConfig"]["defaults"]["custom"]["barAlignment"] == 1


def test_locked_days_are_priced_like_the_forecast_in_pounds() -> None:
    sql = _targets()["E"]

    # each branch prices its day with the agreement and rate in force that day
    assert sql.count("JOIN agreement a") == 2
    assert sql.count("pr2.valid_from <= CONVERT_TZ(CAST(") == 2
    assert "AS expected_standing_charge_gbp" in sql


def test_the_outdoor_forecast_continues_the_observed_mean_for_7_days() -> None:
    sql = _targets()["F"]
    forecast = _overrides()["outdoor_forecast"]
    observed = _overrides()["outdoor_mean"]

    assert "FROM weather_forecast" in sql
    assert "AS outdoor_forecast" in sql
    assert f"f.target_date >= {TODAY_LOCAL}" in sql
    assert f"f.target_date < {TODAY_LOCAL} + INTERVAL 7 DAY" in sql
    # the latest fetch for each day, as the temperatures panel reads it
    assert "ORDER BY f2.fetched_at DESC, f2.id DESC LIMIT 1" in sql
    assert forecast["custom.lineStyle"]["fill"] == "dash"
    assert forecast["color"] == observed["color"]
    assert forecast["custom.axisPlacement"] == "right"
    assert forecast["unit"] == "celsius"
    assert forecast["custom.drawStyle"] == "line"
    assert forecast["displayName"] == "outdoor forecast"


def _observed_daily_means_sql() -> str:
    """Query C's own complete-day means: everything before its final SELECT."""
    observed = _targets()["C"]
    return observed[: observed.index("\nSELECT time, outdoor_mean")]


def test_the_outdoor_forecast_starts_at_the_point_the_observed_mean_ends_on() -> None:
    sql = _targets()["F"]

    # the same complete London days over the same window as the solid line
    assert sql.startswith(_observed_daily_means_sql())
    # stamped and rounded as the solid line's points, so the two lines share it
    anchor, forecast = sql.split("UNION ALL")
    assert "CONVERT_TZ(CAST(day AS DATETIME), '${timezone}', 'UTC') AS time" in anchor
    assert "ROUND(mean_temp, 1) AS outdoor_forecast" in anchor
    assert "FROM weather_forecast" in forecast


def test_the_join_point_is_the_newest_complete_day_before_today() -> None:
    sql = _targets()["F"]
    latest = sql[
        sql.index("latest AS (") : sql.index("\nSELECT time, outdoor_forecast")
    ]

    # the newest complete day, however old, as the temperatures panel joins
    # at the newest reading however old
    assert "ORDER BY day DESC LIMIT 1" in latest
    # read once: MariaDB evaluates a CTE again for every reference
    assert sql.count("FROM daily") == 1
    # today completes at its last hourly reading but is forecast, not joined
    assert f"day < {TODAY_LOCAL}" in latest


def test_the_queries_document_carries_daily_gas_and_the_lock_table() -> None:
    document = QUERIES_DOCUMENT.read_text(encoding="utf-8")
    targets = _targets()

    for ref in ("D", "E", "F"):
        assert targets[ref].strip() in document, ref
    schema = document[
        document.index("## Schema assumed") : document.index("## Retired tables")
    ]
    assert "heating_forecast_lock" in schema
