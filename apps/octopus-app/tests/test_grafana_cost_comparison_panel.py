"""The Daily Cost panel of the gas and heating dashboard: each day's Day-Ahead
Forecast of both schedules against what the heating actually cost (ADR-0044)."""

import json
import re
from pathlib import Path

GRAFANA_DIR = Path(__file__).resolve().parents[3] / "data" / "grafana"
DASHBOARD = GRAFANA_DIR / "gas-heating-dashboard.json"
GRID_COLUMNS = 24


def _panel(title: str) -> dict:
    panels = json.loads(DASHBOARD.read_text(encoding="utf-8"))["panels"]
    return next(p for p in panels if p["title"] == title)


def _panel_overrides(title: str) -> dict[str, dict[str, object]]:
    return {
        o["matcher"]["options"]: {p["id"]: p["value"] for p in o["properties"]}
        for o in _panel(title)["fieldConfig"]["overrides"]
    }


COST_COMPARISON = "Daily Cost: Schedules vs Actual"


def _cost_comparison_sql() -> str:
    return " ".join(t["rawSql"] for t in _panel(COST_COMPARISON)["targets"])


def test_the_cost_comparison_panel_sits_full_width_below_the_schedule_table() -> None:
    panel = _panel(COST_COMPARISON)
    table = _panel("Schedule Today")

    assert panel["type"] == "timeseries"
    assert panel["gridPos"]["w"] == GRID_COLUMNS
    assert panel["gridPos"]["x"] == 0
    assert panel["gridPos"]["y"] == table["gridPos"]["y"] + table["gridPos"]["h"]


def test_the_cost_comparison_panel_draws_two_dashed_estimates_and_a_solid_actual() -> (
    None
):
    sql = _cost_comparison_sql()
    overrides = _panel_overrides(COST_COMPARISON)
    defaults = _panel(COST_COMPARISON)["fieldConfig"]["defaults"]

    for series, name in (
        ("current_cost", "Current Schedule (estimated)"),
        ("plan_cost", "Comfort Schedule (estimated)"),
        ("actual_cost", "Actual"),
    ):
        assert overrides[series]["displayName"] == name, series
        assert overrides[series]["unit"] == "currencyGBP", series
        assert f"AS {series}" in sql, series
    for estimate in ("current_cost", "plan_cost"):
        assert overrides[estimate]["custom.lineStyle"]["fill"] == "dash", estimate
    assert "custom.lineStyle" not in overrides["actual_cost"]
    assert defaults["custom"]["drawStyle"] == "line"
    assert defaults["custom"]["spanNulls"] is False
    # a day with no row in any series must still break the line: the gap between
    # two points one day apart (up to 25 hours) is fine, two days apart is not
    assert 25 * 3600 * 1000 < defaults["custom"]["insertNulls"] < 47 * 3600 * 1000
    colours = {s: overrides[s]["color"]["fixedColor"] for s in overrides}
    assert len(set(colours.values())) == 3


def test_the_cost_comparison_estimates_are_the_frozen_day_ahead_forecast() -> None:
    sql = _cost_comparison_sql()

    assert "FROM room_forecast_interval" in sql
    assert "room_forecast_hour" not in sql
    assert sql.count("r.kind = 'day_ahead'") == 2  # both estimate branches
    assert "'live'" not in sql
    # each series label sits in the branch that reads its own scenario
    for series in ("current", "plan"):
        assert re.search(
            rf"'{series}' AS series(?:(?!UNION).)*?r\.scenario = '{series}'",
            sql,
            re.DOTALL,
        ), series
    actual_branch = sql[sql.index("'actual' AS series") :]
    assert "FROM heating_interval" in actual_branch
    # measured and estimated half-hours both count: source labels, never filters
    assert "h.source =" not in sql
    assert "h.source IN" not in sql


def test_the_cost_comparison_covers_thirty_london_days_and_today() -> None:
    sql = _cost_comparison_sql()

    assert _panel(COST_COMPARISON)["timeFrom"] == "31d"
    # Grafana drops the panel's own range for a zoomed or absolute dashboard
    # range, and the panel says so rather than claiming to ignore every range
    assert (
        "zoomed or set to an absolute range" in _panel(COST_COMPARISON)["description"]
    )
    assert "$__timeFilter" not in sql
    assert "INTERVAL 30 DAY" in sql
    assert "DATE(CONVERT_TZ(UTC_TIMESTAMP(), 'UTC', '${timezone}'))" in sql
    # the window starts at London midnight 30 days ago and ends at London
    # midnight tomorrow, so today's Day-Ahead Forecast is drawn from its midnight;
    # today's unfinished Actual is left out by the complete-day rule
    bounds = sql[: sql.index("spans AS (")]
    london_today = "DATE(CONVERT_TZ(UTC_TIMESTAMP(), 'UTC', '${timezone}'))"
    assert f"DATE_SUB({london_today}, INTERVAL 30 DAY)" in bounds
    _, _, to_part = bounds.partition("AS from_utc,")
    to_expression, _, _ = to_part.partition("AS to_utc")
    assert to_expression.strip() == (
        f"CONVERT_TZ(CAST({london_today} + INTERVAL 1 DAY AS DATETIME), "
        "'${timezone}', 'UTC')"
    )
    assert sql.count(" >= b.from_utc") == 3
    assert sql.count(" < b.to_utc") == 3
    # a day's point is at its London midnight, so today's is on the 31-day axis
    assert "INTERVAL 12 HOUR" not in sql
    assert "CONVERT_TZ(CAST(day AS DATETIME), '${timezone}', 'UTC') AS time" in sql


def test_the_cost_comparison_description_explains_the_midnight_rule() -> None:
    description = _panel(COST_COMPARISON)["description"]

    assert "calculated at that day's midnight" in description
    assert "Hive schedule as programmed" in description
    assert "last forecast made before midnight" in description
    assert "Today's estimates show from midnight" in description
    assert "up to 2 December 2026" in description


def test_the_cost_comparison_keeps_a_day_only_when_every_minute_is_priced() -> None:
    sql = _cost_comparison_sql()

    # one shared rule, applied per series because it groups by series first
    covered = "SUM(IF(cost_gbp IS NULL, 0, TIMESTAMPDIFF(MINUTE, starts_at, ends_at)))"
    assert sql.count(f"HAVING {covered} = TIMESTAMPDIFF(") == 1
    assert sql.index("GROUP BY series,") < sql.index("HAVING SUM(")
    assert "COUNT(cost_gbp)" not in sql
    # each output column takes its own series, so no two lines can be swapped
    for series, column in (("current", "current_cost"), ("plan", "plan_cost")):
        assert (
            f"MAX(CASE WHEN series = '{series}' THEN ROUND(cost, 4) END) AS {column}"
            in sql
        ), column
    # the actual day is solid or dashed by whether any half-hour is estimated
    for condition, column in (
        ("estimated_count = 0", "actual_cost"),
        ("estimated_count > 0", "actual_estimated_cost"),
    ):
        assert (
            f"MAX(CASE WHEN series = 'actual' AND {condition} "
            f"THEN ROUND(cost, 4) END) AS {column}" in sql
        ), column
    assert "CONVERT_TZ(CAST(day + INTERVAL 1 DAY AS DATETIME)" in sql


def test_the_cost_comparison_reads_only_the_small_forecast_and_heating_tables() -> None:
    sql = _cost_comparison_sql()

    ctes = set(re.findall(r"\b(\w+) AS \(", sql))
    tables = set(re.findall(r"\b(?:FROM|JOIN) (\w+)", sql)) - ctes
    assert tables == {"room_forecast_interval", "heating_interval"}
