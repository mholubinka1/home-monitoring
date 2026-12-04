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

from common.tick import Tick
from hive_app.data.mysql.client import MariaDBClient
from hive_app.main import main

CONFIG: dict[str, Any] = {
    "hive": {"username": "someone@example.com", "password": "hunter2"},
    "mariadb": {
        "host": "localhost",
        "port": 1,
        "database": "home_monitoring",
        "username": "test",
        "password": "test",
    },
    # So the Hive data watchdog registers its 60-second job too.
    "ntfy": {"topic_url": "https://ntfy.sh/home-monitoring-hive-main-test"},
}


class _StopTheLoop(Exception):
    """Raised at the first pass of main()'s schedule loop."""


def test_main_runs_the_tick_on_a_daemon_thread_and_keeps_only_the_fast_jobs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mariadb_client: MariaDBClient
) -> None:
    # Given hive-app's config, with Hive and the database stood in for
    config_file = tmp_path / "config.yml"
    config_file.write_text(yaml.safe_dump(CONFIG))
    monkeypatch.setattr(sys, "argv", ["hive-app", "--config-file", str(config_file)])
    monkeypatch.setattr("hive_app.main.MariaDBClient", lambda _settings: mariadb_client)
    monkeypatch.setattr("hive_app.main.HiveApiSource", Mock())
    monkeypatch.setattr("hive_app.main.HiveAuthenticator", Mock())
    default_scheduler.clear()
    monkeypatch.setattr(
        "hive_app.main.run_pending_safely",
        Mock(side_effect=_StopTheLoop),
    )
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

    # Then the Tick runs forever on a daemon thread, sleeping with time.sleep
    assert started.wait(timeout=5)
    assert seen == {"daemon": True, "sleep": time.sleep}

    # And the schedule loop keeps the heating poll (2 minutes) and the Hive data
    # watchdog (60 seconds): no hourly weather job is left on it
    intervals = sorted((job.interval, job.unit) for job in default_scheduler.jobs)
    default_scheduler.clear()
    assert intervals == [(60, "seconds"), (120, "seconds")]
