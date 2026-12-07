"""One MariaDB container per test run, shared by every test package.

Stdlib and pytest only, so the fake-docker tests can run a copy of it on its own. A
real container also needs data/mariadb/memory.cnf beside it; without it docker would
silently mount an empty directory, which test_shared_test_server.py catches.
`mariadb_server` starts the container once; `fresh_mariadb_server` resets it before each
test that takes it."""

import shutil
import subprocess
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import pytest

# Non-secret and hardcoded: the container is throwaway, `--rm`, and uniquely named.
_ROOT_PASSWORD = "test-root-password"

# Headroom for a slow Docker daemon: CI used to run on the Pi, which answered slowly
# under memory pressure, and the tests also run there by hand.
_DOCKER_COMMAND_TIMEOUT_SECONDS = 60

_MEMORY_CNF = Path(__file__).resolve().parent / "data" / "mariadb" / "memory.cnf"

_SYSTEM_DATABASES = {"information_schema", "mysql", "performance_schema", "sys"}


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


def _remove_container(name: str) -> None:
    """Force-remove the container and its volumes: the mariadb image declares an
    anonymous /var/lib/mysql volume that a bare `rm -f` (even with `--rm`) leaks."""
    subprocess.run(["docker", "rm", "-fv", name], capture_output=True, check=False)


def _run_sql(
    container_name: str,
    sql_text: str,
    force: bool = False,
) -> subprocess.CompletedProcess:
    argv = [
        "docker",
        "exec",
        "-i",
        container_name,
        "mariadb",
        "-uroot",
        f"-p{_ROOT_PASSWORD}",
    ]
    if force:
        argv.append("--force")
    return subprocess.run(
        argv,
        input=sql_text,
        capture_output=True,
        text=True,
        timeout=_DOCKER_COMMAND_TIMEOUT_SECONDS,
        check=False,
    )


def _query_column(container_name: str, sql_text: str) -> list[str]:
    """First column of each row; the output is tab-separated with one header row, and
    is empty when there is nothing to report."""
    result = _run_sql(container_name, sql_text)
    assert result.returncode == 0, result.stderr
    return result.stdout.splitlines()[1:]


def _wait_for_real_server(container_name: str, timeout_seconds: float = 60) -> None:
    """mariadb:latest's entrypoint briefly starts an internal setup server before
    the real one -- "ready for connections" appears in the container's logs
    twice. A bare connectivity check alone can catch the setup server's brief
    window; the log-count check disambiguates which "ready" this is."""
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        logs = subprocess.run(
            ["docker", "logs", container_name],
            capture_output=True,
            text=True,
            timeout=_DOCKER_COMMAND_TIMEOUT_SECONDS,
            check=False,
        )
        ready_count = logs.stdout.count("ready for connections") + logs.stderr.count(
            "ready for connections"
        )
        if ready_count >= 2 and _run_sql(container_name, "SELECT 1;").returncode == 0:
            return
        time.sleep(1)
    raise RuntimeError(f"MariaDB container {container_name} never became ready")


def _published_port(container_name: str) -> int:
    result = subprocess.run(
        ["docker", "port", container_name, "3306/tcp"],
        capture_output=True,
        text=True,
        timeout=_DOCKER_COMMAND_TIMEOUT_SECONDS,
        check=True,
    )
    # e.g. "0.0.0.0:54321\n" -- take the last line in case IPv4 and IPv6 both print.
    return int(result.stdout.strip().splitlines()[-1].rsplit(":", 1)[-1])


@dataclass
class MariaDBServer:
    name: str
    port: int
    initial_users: set[str] = field(default_factory=set)


@pytest.fixture(scope="session")
def mariadb_server() -> Iterator[MariaDBServer]:
    """Start one throwaway MariaDB container for the whole run and always remove it.
    Skips when docker isn't available."""
    if not _docker_available():
        pytest.skip("docker is not available in this environment")
    name = f"mariadb-test-{uuid.uuid4().hex[:8]}"
    # `docker run` is inside the try: if it times out or errors after the daemon has
    # created the container, teardown must still remove it (and its anonymous volume).
    try:
        subprocess.run(
            [
                "docker",
                "run",
                "-d",
                "--rm",
                "--name",
                name,
                "-e",
                f"MARIADB_ROOT_PASSWORD={_ROOT_PASSWORD}",
                # The production database's limits, as in deployments/mariadb/docker-compose.yml.
                "--memory",
                "512m",
                "--memory-swap",
                "512m",
                "-e",
                "MALLOC_ARENA_MAX=2",
                "-v",
                f"{_MEMORY_CNF}:/etc/mysql/conf.d/memory.cnf:ro",
                "-p",
                "127.0.0.1::3306",
                "mariadb:latest",
            ],
            capture_output=True,
            check=True,
            timeout=_DOCKER_COMMAND_TIMEOUT_SECONDS,
        )
        _wait_for_real_server(name)
        yield MariaDBServer(
            name=name,
            port=_published_port(name),
            initial_users=set(
                _query_column(name, "SELECT CONCAT(user, '@', host) FROM mysql.user;")
            ),
        )
    finally:
        _remove_container(name)


@pytest.fixture
def fresh_mariadb_server(  # pylint: disable=redefined-outer-name
    mariadb_server: MariaDBServer,
) -> MariaDBServer:
    """The shared server with earlier tests' connections, databases, users and the
    rename script's guard procedure removed. It does not undo `SET GLOBAL` or other
    server-wide settings: a test that changes one must put it back. Runs before the
    test, not after, so a test that fails halfway cannot dirty the next one."""
    name = mariadb_server.name
    connection_ids = _query_column(
        name,
        "SELECT id FROM information_schema.processlist "
        # Every client, whichever user it logged in as; never the server's own threads.
        "WHERE id <> CONNECTION_ID() "
        "AND user NOT IN ('system user', 'event_scheduler');",
    )
    # A connection can end between the query and its KILL; --force keeps the client going
    # past that "Unknown thread id" error, which is the only failure ignored here.
    if connection_ids:
        _run_sql(name, "".join(f"KILL {i};" for i in connection_ids), force=True)
    statements = []
    for database in _query_column(name, "SHOW DATABASES;"):
        if database not in _SYSTEM_DATABASES:
            statements.append(f"DROP DATABASE `{database}`;")
    for user in _query_column(name, "SELECT CONCAT(user, '@', host) FROM mysql.user;"):
        if user not in mariadb_server.initial_users:
            account, host = user.rsplit("@", 1)
            statements.append(f"DROP USER '{account}'@'{host}';")
    statements.append("DROP PROCEDURE IF EXISTS mysql.rename_database_guard;")
    result = _run_sql(name, "".join(statements))
    assert result.returncode == 0, result.stderr
    return mariadb_server
