import logging
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass

import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from common.config import MariaDBSettings
from common.local_day import DEFAULT_TIMEZONE, set_local_timezone
from common.mariadb.client import MariaDBClientBase
from common.mariadb.model import SQLBase


@pytest.fixture(autouse=True)
def _reset_local_timezone() -> Iterator[None]:
    """The active zone is process-wide state: put it back after every test."""
    yield
    set_local_timezone(DEFAULT_TIMEZONE)


# Must match the password the repo-root conftest.py starts the shared container with.
# Duplicated rather than imported: under --import-mode=importlib a conftest is not
# importable by name, and the root conftest must also work when copied alone.
_ROOT_PASSWORD = "test-root-password"

_DOCKER_COMMAND_TIMEOUT_SECONDS = 60


def _run_sql(
    container_name: str,
    sql_text: str,
    database: str | None = None,
    user: str = "root",
    password: str = _ROOT_PASSWORD,
) -> subprocess.CompletedProcess:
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


@dataclass
class MariaDBContainer:
    name: str
    port: int

    def run_sql(self, sql_text: str, database: str | None = None) -> None:
        result = _run_sql(self.name, sql_text, database=database)
        assert result.returncode == 0, result.stderr

    def kill_other_connections(self) -> int:
        """Drop every other client connection to the server, as a server restart
        does to a pooled client. Returns how many were dropped."""
        listed = _run_sql(
            self.name,
            "SELECT id FROM information_schema.processlist "
            "WHERE user = 'root' AND id <> CONNECTION_ID();",
        )
        assert listed.returncode == 0, listed.stderr
        # Tab-separated, one header row then one connection id per line.
        connection_ids = listed.stdout.split()[1:]
        if connection_ids:
            self.run_sql(
                "".join(f"KILL {connection_id};" for connection_id in connection_ids)
            )
        return len(connection_ids)

    def table_names(self, database: str) -> set[str]:
        result = _run_sql(self.name, "SHOW TABLES;", database=database)
        assert result.returncode == 0, result.stderr
        # Tab-separated, one header row ("Tables_in_<database>") then one table
        # name per line -- empty when the database has no tables at all.
        lines = result.stdout.strip().splitlines()
        return set(lines[1:])

    def column_names(self, table: str, database: str) -> set[str]:
        result = _run_sql(self.name, f"SHOW COLUMNS FROM {table};", database=database)
        assert result.returncode == 0, result.stderr
        # First tab-separated field of each row after the header is the
        # column name (Field | Type | Null | Key | Default | Extra).
        lines = result.stdout.strip().splitlines()
        return {line.split("\t")[0] for line in lines[1:]}

    def index_names(self, table: str, database: str) -> set[str]:
        result = _run_sql(self.name, f"SHOW INDEX FROM {table};", database=database)
        assert result.returncode == 0, result.stderr
        lines = result.stdout.strip().splitlines()
        key_name_column = lines[0].split("\t").index("Key_name")
        return {line.split("\t")[key_name_column] for line in lines[1:]}

    def settings_for(self, database: str) -> MariaDBSettings:
        return MariaDBSettings(
            host="127.0.0.1",
            port=self.port,
            database=database,
            username="root",
            password=_ROOT_PASSWORD,
        )


@pytest.fixture
def mariadb_container(fresh_mariadb_server) -> MariaDBContainer:
    """The shared, freshly reset MariaDB server, as the container helper."""
    return MariaDBContainer(
        name=fresh_mariadb_server.name, port=fresh_mariadb_server.port
    )


# The database these container-backed tests configure MariaDBClientBase
# against -- deliberately not "octopus", so a pass can only mean
# schema_translate_map is doing its job rather than every model's literal
# schema="octopus" happening to line up with the configured database by
# coincidence.
CONFIGURED_DATABASE = "home_monitoring_test"


@pytest.fixture
def configured_client(  # pylint: disable=redefined-outer-name
    mariadb_container: MariaDBContainer,
) -> MariaDBClientBase:
    """A MariaDBClientBase built against CONFIGURED_DATABASE (not "octopus")
    on the real mariadb_container, with Schema Sync already run.

    The disable above is pytest's standard fixture-requests-fixture pattern --
    pylint has no notion of pytest's fixture injection, so a fixture
    parameter named after another fixture defined earlier in the same file
    reads as shadowing to it, not a dependency declaration.
    """
    mariadb_container.run_sql(f"CREATE DATABASE {CONFIGURED_DATABASE};")
    settings = mariadb_container.settings_for(CONFIGURED_DATABASE)
    return MariaDBClientBase(
        settings, declarative_base=SQLBase, logger=logging.getLogger("test")
    )


@pytest.fixture
def mariadb_client(monkeypatch: pytest.MonkeyPatch) -> MariaDBClientBase:
    """A MariaDBClientBase backed by an in-memory SQLite database.

    database="main" below is what SessionBuilder's own schema_translate_map
    resolves "octopus" to -- see ADR-0025.
    """
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    monkeypatch.setattr(
        "common.mariadb.client.create_engine",
        lambda *args, **kwargs: engine,
    )

    settings = MariaDBSettings(
        host="localhost",
        port=3306,
        database="main",
        username="test",
        password="test",
    )
    return MariaDBClientBase(
        settings, declarative_base=SQLBase, logger=logging.getLogger("test")
    )
