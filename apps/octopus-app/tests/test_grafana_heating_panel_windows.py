"""The gas dashboard's panel windows, Daily Cost's estimated Actual, and the
dashboard's identity on the Pi (spec: feature-gas-electricity-dashboard-review,
issue #898)."""

import json
from pathlib import Path
from typing import Any

GRAFANA_DIR = Path(__file__).resolve().parents[3] / "data" / "grafana"
DASHBOARD = GRAFANA_DIR / "gas-heating-dashboard.json"
MINUTES_BELOW_COMFORT = "Minutes Below Comfort"
OUTDOOR_BAND = "Daily Outdoor Temperature Band"
COST_COMPARISON = "Daily Cost: Schedules vs Actual"


def _dashboard() -> dict[str, Any]:
    return json.loads(DASHBOARD.read_text(encoding="utf-8"))


def _panel(title: str) -> dict[str, Any]:
    return next(p for p in _dashboard()["panels"] if p["title"] == title)


def _overrides(title: str) -> dict[str, dict[str, Any]]:
    return {
        o["matcher"]["options"]: {p["id"]: p["value"] for p in o["properties"]}
        for o in _panel(title)["fieldConfig"]["overrides"]
    }


def test_minutes_below_comfort_shows_the_last_30_days_and_no_future() -> None:
    panel = _panel(MINUTES_BELOW_COMFORT)

    # a panel time of "30d" is now-30d to now, whatever the dashboard's own range
    assert panel["timeFrom"] == "30d"
    assert not panel.get("timeShift")


def test_the_outdoor_temperature_band_shows_the_last_365_days() -> None:
    panel = _panel(OUTDOOR_BAND)

    assert panel["timeFrom"] == "365d"
    assert not panel.get("timeShift")


def test_daily_costs_actual_is_dashed_while_any_half_hour_is_estimated() -> None:
    sql = " ".join(t["rawSql"] for t in _panel(COST_COMPARISON)["targets"])
    overrides = _overrides(COST_COMPARISON)

    # each actual half-hour carries whether its gas is measured or estimated
    assert "h.source" in sql
    assert "'estimated'" in sql
    # a day is one or the other, never both
    assert "AS actual_cost" in sql
    assert "AS actual_estimated_cost" in sql
    estimated = overrides["actual_estimated_cost"]
    assert estimated["displayName"] == "Actual (estimated)"
    assert estimated["custom.lineStyle"]["fill"] == "dash"
    assert estimated["color"] == overrides["actual_cost"]["color"]
    assert estimated["unit"] == "currencyGBP"
    assert "custom.lineStyle" not in overrides["actual_cost"]
    assert "Actual (estimated)" in _panel(COST_COMPARISON)["description"]


def test_the_gas_dashboard_has_the_pis_id_and_title() -> None:
    dashboard = _dashboard()

    assert dashboard["uid"] == "heating-monitoring"
    assert dashboard["title"] == "pi-desktop: heating-monitoring"
