"""The petrol price gauge and chart show where today's price sits between the
lowest and highest price of the last 3 months (spec:
feature-gas-electricity-dashboard-review, issue #896)."""

import json
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
DASHBOARD = REPO_ROOT / "data" / "grafana" / "electricity-dashboard.json"
QUERIES = REPO_ROOT / "data" / "grafana" / "mariadb" / "electricity-queries.md"
GAUGE_ID = 20
CHART_ID = 21
CURRENT_TARIFF_PRICES_ID = 23
THREE_MONTHS = "INTERVAL 3 MONTH"
PETROL_COLOUR = "orange"


def _panel(panel_id: int) -> dict[str, Any]:
    panels = json.loads(DASHBOARD.read_text(encoding="utf-8"))["panels"]
    return next(p for p in panels if p["id"] == panel_id)


def _overrides(panel: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        o["matcher"]["options"]: {p["id"]: p["value"] for p in o["properties"]}
        for o in panel["fieldConfig"]["overrides"]
    }


def test_the_gauge_dial_runs_from_the_3_month_low_to_the_3_month_high() -> None:
    gauge = _panel(GAUGE_ID)
    targets = {t["refId"]: t["rawSql"] for t in gauge["targets"]}
    [config] = [t for t in gauge["transformations"] if t["id"] == "configFromQuery"]

    # A second query gives the range; Grafana applies it as the dial's ends
    range_sql = targets["B"]
    assert THREE_MONTHS in range_sql
    assert "MIN(fuel_price_pence_per_litre)" in range_sql
    assert "MAX(fuel_price_pence_per_litre)" in range_sql
    assert config["options"]["configRefId"] == "B"
    assert {
        (m["fieldName"], m["handlerKey"]) for m in config["options"]["mappings"]
    } == {("dial_min", "min"), ("dial_max", "max")}
    # With no price in the window the dial keeps its old 100 to 200
    assert "COALESCE(MIN(fuel_price_pence_per_litre), 100) AS dial_min" in range_sql
    assert "COALESCE(MAX(fuel_price_pence_per_litre), 200) AS dial_max" in range_sql
    # The needle is still the latest price
    assert "ORDER BY recorded_at DESC LIMIT 1" in targets["A"]


def test_the_price_chart_draws_the_3_month_low_and_high_as_dashed_flat_lines() -> None:
    chart = _panel(CHART_ID)
    targets = {t["refId"]: t["rawSql"] for t in chart["targets"]}
    overrides = _overrides(chart)

    range_sql = targets["B"]
    assert THREE_MONTHS in range_sql
    # one point at each end of the panel's window, so each line spans it flat
    assert "$__timeFrom()" in range_sql
    assert "$__timeTo()" in range_sql
    for series, name in (
        ("price_low_3m", "3-month low"),
        ("price_high_3m", "3-month high"),
    ):
        assert f"AS {series}" in range_sql, series
        assert overrides[series]["displayName"] == name, series
        assert overrides[series]["custom.lineStyle"]["fill"] == "dash", series
        assert overrides[series]["color"]["fixedColor"] == PETROL_COLOUR, series
        assert overrides[series]["custom.axisLabel"] == "p/L", series
        assert overrides[series].get("custom.axisPlacement", "auto") != "right", series


def test_the_electricity_file_carries_the_pis_tariff_prices_title() -> None:
    assert (
        _panel(CURRENT_TARIFF_PRICES_ID)["title"]
        == "Current Tariff Prices: Today/Tomorrow/Future"
    )


def test_the_queries_document_carries_both_changed_petrol_queries() -> None:
    document = QUERIES.read_text(encoding="utf-8")

    for panel_id in (GAUGE_ID, CHART_ID):
        for target in _panel(panel_id)["targets"]:
            assert target["rawSql"].strip() in document, (panel_id, target["refId"])
