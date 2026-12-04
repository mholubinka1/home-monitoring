"""hive-app's main() runs the weather jobs on a Tick thread, and keeps only its
fast jobs on the schedule-library loop (spec: feature-hive-app-weather-jobs-on-tick,
issue #893, ADR-0047)."""

import sys
import threading
import time
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
import yaml
from schedule import default_scheduler

import common.outage_alert
from common.tick import Tick
from hive_app.data.mysql.client import MariaDBClient
from hive_app.main import main

TOPIC_URL = "https://ntfy.sh/home-monitoring-hive-main-test"
CONFIG: dict[str, Any] = {
    "hive": {"username": "someone@example.com", "password": "hunter2"},
    "mariadb": {
        "host": "localhost",
        "port": 1,
        "database": "home_monitoring",
        "username": "test",
        "password": "test",
    },
    # Every optional section, so every fast job registers: ntfy for the Hive
    # data and presence watchdogs, presence for the presence jobs, and Comfort
    # Schedule control "on" for the Heating Unreachable watchdog.
    "ntfy": {"topic_url": TOPIC_URL},
    "presence": {"pihole": {"url": "http://pihole.test", "password": "secret"}},
    "comfort_schedule": {"control": "on"},
}


class _StopTheLoop(Exception):
    """Raised at the first pass of main()'s schedule loop."""


def test_main_runs_the_weather_tick_on_a_daemon_thread_and_keeps_only_the_fast_jobs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mariadb_client: MariaDBClient
) -> None:
    # Given hive-app's config, with Hive, Pi-hole and the database stood in for
    config_file = tmp_path / "config.yml"
    config_file.write_text(yaml.safe_dump(CONFIG))
    monkeypatch.setattr(sys, "argv", ["hive-app", "--config-file", str(config_file)])
    monkeypatch.setattr("hive_app.main.MariaDBClient", lambda _settings: mariadb_client)
    monkeypatch.setattr("hive_app.main.HiveApiSource", Mock())
    monkeypatch.setattr("hive_app.main.HiveAuthenticator", Mock())
    monkeypatch.setattr("hive_app.main.PiholeApiSource", Mock())
    default_scheduler.clear()
    monkeypatch.setattr(
        "hive_app.main.run_pending_safely",
        Mock(side_effect=_StopTheLoop),
    )
    built: dict[str, Any] = {}
    real_build_tick = common.outage_alert.build_tick

    def spy_build_tick(app_name: str, steps: Any, *args: Any, **kwargs: Any) -> Tick:
        built["app_name"] = app_name
        built["steps"] = [step.name for step in steps]
        built["ntfy"] = args[2]
        return real_build_tick(app_name, steps, *args, **kwargs)

    monkeypatch.setattr("hive_app.main.build_tick", spy_build_tick)
    started = threading.Event()
    seen: dict[str, Any] = {}

    def run_forever(_tick: Tick, sleep: Any) -> None:
        seen["daemon"] = threading.current_thread().daemon
        seen["sleep"] = sleep
        started.set()

    monkeypatch.setattr(Tick, "run_forever", run_forever)

    # When main() starts and reaches its schedule loop
    with pytest.raises(_StopTheLoop):
        main()

    # Then the Tick is built for hive-app's three weather Steps and its ntfy
    assert built["app_name"] == "hive-app"
    assert built["steps"] == [
        "weather_observation_refresh",
        "weather_forecast_refresh",
        "weather_history_backfill",
    ]
    assert built["ntfy"].topic_url == TOPIC_URL

    # And it runs forever on a daemon thread, sleeping with time.sleep
    assert started.wait(timeout=5)
    assert seen == {"daemon": True, "sleep": time.sleep}

    # And the schedule loop keeps the heating poll (2 minutes) and the
    # 60-second presence and watchdog jobs: no hourly weather job is left on it
    intervals = sorted((job.interval, job.unit) for job in default_scheduler.jobs)
    default_scheduler.clear()
    assert intervals == [(60, "seconds")] * 5 + [(120, "seconds")]
