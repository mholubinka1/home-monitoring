"""Shared fixtures for testing operational scripts against a real, disposable MariaDB.

These tests exercise `scripts/rename_database.sql` through the same seam it actually
operates on -- a live MariaDB instance -- rather than mocking RENAME TABLE semantics.
They're skipped, not failed, when docker isn't available, since the script only ever
runs once, by hand, on the Pi; a missing docker daemon shouldn't break `pytest` for
contributors who don't have it.
"""

import shutil
import subprocess

import pytest

# Must match the password the repo-root conftest.py starts the shared container with
# (duplicated: a conftest is not importable by name under --import-mode=importlib).
_ROOT_PASSWORD = "test-root-password"

# CI runs on the Pi itself, which answers Docker slowly under memory pressure: 10 s
# timed out `docker info` and `docker logs` there and errored the real-database tests.
_DOCKER_COMMAND_TIMEOUT_SECONDS = 60

TABLES = [
    "consumption",
    "agreement",
    "product",
    "product_rate",
    "daily_consumption_summary",
    "agile_forecast",
    "cost_forecast",
    "heating_status",
    "weather_observation",
    "weather_forecast",
    "job_run",
]


def _docker_available() -> bool:
    if shutil.which("docker") is None:
        return False
    result = subprocess.run(
        ["docker", "info"],
        capture_output=True,
        timeout=_DOCKER_COMMAND_TIMEOUT_SECONDS,
        check=False,
    )
    return result.returncode == 0


requires_docker = pytest.mark.skipif(
    not _docker_available(), reason="docker is not available in this environment"
)


def run_sql(
    container_name: str,
    sql_text: str,
    database: str | None = None,
    user: str = "root",
    password: str = _ROOT_PASSWORD,
) -> subprocess.CompletedProcess:
    """Run `sql_text` (via stdin) against `container_name`, connecting as `user`.

    Defaults to the throwaway container's root account. With `database`, the
    connection selects that database first, same as running `mariadb <database>`
    interactively -- the returned output includes a tab-separated header row for
    any `SELECT`.
    """
    argv = [
        "docker",
        "exec",
        "-i",
        container_name,
        "mariadb",
        f"-u{user}",
        f"-p{password}",
    ]
    if database is not None:
        argv.append(database)
    return subprocess.run(
        argv,
        input=sql_text,
        capture_output=True,
        text=True,
        timeout=_DOCKER_COMMAND_TIMEOUT_SECONDS,
        check=False,
    )


@pytest.fixture
def mariadb_container(fresh_mariadb_server):
    """The shared, freshly reset MariaDB container's name."""
    return fresh_mariadb_server.name
