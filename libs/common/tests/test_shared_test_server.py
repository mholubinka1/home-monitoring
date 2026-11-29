"""The shared test server: empty for every test, and set up like production.

A fixture dirties the shared server the way an earlier test could, and the first test
checks none of it survives the per-test reset; the second checks the server runs with
the production database's memory settings."""

import contextlib
import json
import subprocess
from collections.abc import Iterator

import pytest
from sqlalchemy import Connection, create_engine, text
from sqlalchemy.pool import NullPool

from .conftest import MariaDBContainer

_LEFTOVER_DATABASE = "leftover_database"
_LEFTOVER_USER = "leftover_user"
_LEFTOVER_PASSWORD = "leftover"


def _connect(
    container: MariaDBContainer,
    user: str | None = None,
    password: str | None = None,
) -> Connection:
    settings = container.settings_for("mysql")
    engine = create_engine(
        f"mysql+pymysql://{user or settings.username}:{password or settings.password}"
        f"@{settings.host}:{settings.port}/",
        poolclass=NullPool,
    )
    return engine.connect()


@pytest.fixture
def an_earlier_test_left_things_behind(mariadb_server) -> Iterator[None]:
    """Dirties the shared server directly, before the per-test reset: a database, a
    user, the rename script's guard procedure, and clients that never close their
    connections (as a pooled client does), one as root and one as that user."""
    server = MariaDBContainer(name=mariadb_server.name, port=mariadb_server.port)
    server.run_sql(
        f"CREATE DATABASE {_LEFTOVER_DATABASE};"
        f"CREATE USER '{_LEFTOVER_USER}'@'%' IDENTIFIED BY '{_LEFTOVER_PASSWORD}';"
        "CREATE PROCEDURE mysql.rename_database_guard() BEGIN END;"
    )
    lingering = [_connect(server), _connect(server, _LEFTOVER_USER, _LEFTOVER_PASSWORD)]
    yield
    for connection in lingering:
        # The reset has killed these; closing a dead connection may raise.
        with contextlib.suppress(Exception):
            connection.close()


# pytest sets up usefixtures fixtures before a test's own arguments, so the server is
# dirtied before mariadb_container's reset runs.
@pytest.mark.usefixtures("an_earlier_test_left_things_behind")
def test_a_test_finds_nothing_an_earlier_test_left_behind(
    mariadb_container: MariaDBContainer,
) -> None:
    with _connect(mariadb_container) as connection:
        databases = set(connection.execute(text("SHOW DATABASES")).scalars())
        users = set(connection.execute(text("SELECT user FROM mysql.user")).scalars())
        procedures = connection.execute(
            text(
                "SELECT COUNT(*) FROM information_schema.routines "
                "WHERE routine_schema = 'mysql' "
                "AND routine_name = 'rename_database_guard'"
            )
        ).scalar_one()
        other_connections = connection.execute(
            text(
                "SELECT COUNT(*) FROM information_schema.processlist "
                "WHERE id <> CONNECTION_ID() "
                "AND user NOT IN ('system user', 'event_scheduler')"
            )
        ).scalar_one()

    assert databases == {"information_schema", "mysql", "performance_schema", "sys"}
    assert _LEFTOVER_USER not in users
    assert procedures == 0, "the rename script's guard procedure was left behind"
    assert other_connections == 0, "an earlier test's connection is still open"


_512_MB = 512 * 1024 * 1024
_8_MB = 8 * 1024 * 1024


def _docker(*args: str) -> str:
    return subprocess.run(
        ["docker", *args], capture_output=True, text=True, check=True, timeout=60
    ).stdout.strip()


def test_the_shared_server_runs_with_the_production_database_memory_settings(
    mariadb_container: MariaDBContainer,
) -> None:
    env = json.loads(
        _docker("inspect", "-f", "{{json .Config.Env}}", mariadb_container.name)
    )
    with _connect(mariadb_container) as connection:
        key_buffer_size = connection.execute(
            text("SELECT @@key_buffer_size")
        ).scalar_one()
    assert "MALLOC_ARENA_MAX=2" in env
    assert key_buffer_size == _8_MB, "production memory.cnf was not read"

    memory, memory_swap = _docker(
        "inspect",
        "-f",
        "{{.HostConfig.Memory}} {{.HostConfig.MemorySwap}}",
        mariadb_container.name,
    ).split()
    if memory == "0" and _docker("info", "-f", "{{.MemoryLimit}}") == "false":
        pytest.skip(
            "this kernel has no memory cgroup, so docker discards the 512 MB cap "
            "(as it does for the production database)"
        )
    assert (int(memory), int(memory_swap)) == (_512_MB, _512_MB)
