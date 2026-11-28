"""Every real-database test starts from an empty server, though the run shares one.

The two tests below run in file order: the first leaves everything a test can leave
behind on the shared server, the second checks that none of it reached it."""

from sqlalchemy import Connection, create_engine, text
from sqlalchemy.pool import NullPool

from .conftest import MariaDBContainer

_LEFTOVER_DATABASE = "leftover_database"
_LEFTOVER_USER = "leftover_user"

# Held across tests on purpose: a client that never closes its connection, as a pooled
# client from an earlier test does.
_LINGERING: list[Connection] = []


def _connect(container: MariaDBContainer) -> Connection:
    settings = container.settings_for("mysql")
    engine = create_engine(
        f"mysql+pymysql://{settings.username}:{settings.password}"
        f"@{settings.host}:{settings.port}/",
        poolclass=NullPool,
    )
    return engine.connect()


def test_a_test_leaves_a_database_a_user_a_procedure_and_a_connection_behind(
    mariadb_container: MariaDBContainer,
) -> None:
    mariadb_container.run_sql(
        f"CREATE DATABASE {_LEFTOVER_DATABASE};"
        f"CREATE USER '{_LEFTOVER_USER}'@'%' IDENTIFIED BY 'leftover';"
        "CREATE PROCEDURE mysql.rename_database_guard() BEGIN END;"
    )
    _LINGERING.append(_connect(mariadb_container))


def test_the_next_test_finds_none_of_it(mariadb_container: MariaDBContainer) -> None:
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
                "WHERE user = 'root' AND id <> CONNECTION_ID()"
            )
        ).scalar_one()

    assert databases == {"information_schema", "mysql", "performance_schema", "sys"}
    assert _LEFTOVER_USER not in users
    assert procedures == 0, "the rename script's guard procedure was left behind"
    assert other_connections == 0, "an earlier test's connection is still open"
