"""The gas dashboard shows its billing period start and end at the top, like the
electricity dashboard, so the period the cost forecast is on can be read at a
glance."""

import json
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
DASHBOARD = REPO_ROOT / "data" / "grafana" / "gas-heating-dashboard.json"
VISIBLE = 0


def _variable(name: str) -> dict[str, Any]:
    dashboard = json.loads(DASHBOARD.read_text(encoding="utf-8"))
    return next(v for v in dashboard["templating"]["list"] if v["name"] == name)


def test_gas_billing_period_start_is_visible() -> None:
    assert _variable("gas_billing_period_start")["hide"] == VISIBLE


def test_gas_billing_period_end_is_visible() -> None:
    assert _variable("gas_billing_period_end")["hide"] == VISIBLE
