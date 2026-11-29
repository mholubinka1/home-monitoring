# One MariaDB test container per test run

## Problem Statement

The tests that need a real database start a fresh MariaDB container for every test:
69 starts per run, from two fixtures (libs/common and scripts). CI runs on the
production Pi, and its test step takes 17 to 22 minutes, most of it likely those
starts. Each container also runs with MariaDB's default memory settings and no memory
cap, on a Pi where CI is already the memory peak (worst seen: 237 MB free).

## Solution

A whole pytest run starts one MariaDB container and shares it across every test that
needs a real database. Before each such test, the server is reset to empty, so no test
can see what an earlier one left. The container gets the same memory settings as the
production database: a 512 MB cap with no swap, `MALLOC_ARENA_MAX=2`, and the
production `memory.cnf`.

## User Stories

1. As the operator of the Pi, I want a test run to start at most one MariaDB container,
   and never two at once, so that CI uses less memory and the test step gets faster.
2. As a developer, I want every real-database test to start from an empty server (no
   databases, users, procedures or connections left by an earlier test), so that tests
   stay independent while they share a server.
3. As the operator, I want the test container capped at 512 MB with no swap, with
   `MALLOC_ARENA_MAX=2` and production's `memory.cnf`, so that it cannot take more of
   the Pi's memory than the production database can.
4. As the operator, I want a cancelled or failed run still to leave no test container
   behind, so that the existing leaked-container sweep and fixture cleanup keep
   protecting the Pi.
5. As a contributor without docker, I want the real-database tests still to skip
   rather than fail.

## Implementation Decisions

- **Root conftest, new.** A repo-root `conftest.py` owns the one test server. pytest
  loads it for every test package, so libs/common and scripts share one container. It
  has a session-scoped fixture that skips when docker is not available. Otherwise it
  starts one container, named `mariadb-test-<8 hex>`, and always removes it with its
  volume (`docker rm -fv`) at session end. The removal also runs when `docker run`
  fails or times out after the container was created.
- **Container settings.** It runs `mariadb:latest` with `--rm`, a hard-coded test root
  password, its port published to `127.0.0.1` (needed for a real pymysql connection;
  the scripts tests keep using `docker exec`), `--memory 512m --memory-swap 512m`,
  `-e MALLOC_ARENA_MAX=2`, and `data/mariadb/memory.cnf` mounted read-only at
  `/etc/mysql/conf.d/memory.cnf`. These are the production database's settings. The
  readiness wait (second "ready for connections" plus `SELECT 1`) moves here unchanged.
- **Per-test reset.** A function-scoped fixture in the root conftest takes the session
  server and resets it before yielding. It kills every other connection, which also
  clears pooled connections that earlier tests' clients still hold. It drops every
  database except the system ones (`information_schema`, `mysql`,
  `performance_schema`, `sys`). It drops every user except the image's own defaults
  (`root`, `mariadb.sys`, `healthcheck`, and any other user that exists right after
  the server starts, recorded once at startup). It drops
  `mysql.rename_database_guard` if a failed run of the rename script left it. The
  reset runs before each test, not after, so a test that fails halfway still cannot
  dirty the next one.
- **Package conftests.** libs/common's and scripts' `mariadb_container` fixtures stay
  per-test and yield exactly what they yield today: a `MariaDBContainer` (name and
  port) in libs/common, the container name in scripts. They now take the reset server
  from the root conftest instead of starting their own. No test module changes. Both
  package conftests lose their own container start, readiness wait and teardown.
  libs/common keeps its SQL helpers. scripts keeps `run_sql`, `TABLES` and
  `requires_docker`.
- **Cleanup tests merged.** The two duplicated docker-free modules
  (`libs/common/tests/test_container_cleanup.py` and
  `scripts/tests/test_container_cleanup.py`) become one module in scripts/tests that
  drives the root conftest. It checks the removal command through the fake docker's
  log, so both packages' `remove_mariadb_container` fixtures go.
- **Bandit.** The pre-commit bandit hook already skips test code under `tests/`; its
  exclude also names the repo-root `conftest.py`, which is test code too.
- **Leaked-container sweep.** The composite action's name pattern becomes
  `^mariadb-test-[0-9a-f]{8}$`. The build job's disk-guard hint names the new prefix.
  The sweep test reads the generated name from the root conftest instead of the two
  package conftests.

## Testing Decisions

- Test what a run does, not the fixture's internals.
- **Fake-docker seam (no real database).** A child pytest runs on the real root
  conftest with a fake `docker` on PATH (prior art: the current
  `test_container_cleanup.py`). Three probe tests that each take the per-test fixture
  must produce exactly one `docker run`. That run carries `--memory 512m`,
  `--memory-swap 512m`, `MALLOC_ARENA_MAX=2` and the `memory.cnf` mount. The run ends
  with exactly one `docker rm -fv` of that container. A `docker run` that exits
  non-zero, or times out, still leads to removal, and the probe test fails in setup.
- **Real-container seam, inside the normal suite.** A fixture leaves a database, a
  user, open connections (as root and as that user) and the guard procedure on the
  shared server before the per-test reset runs; the test it is applied to asserts the
  server has none of them, so it can run on its own. A second test checks `docker
  inspect` (memory limit and memory+swap both 512 MB, `MALLOC_ARENA_MAX=2` in the
  env) and that `@@key_buffer_size` is 8 MB, which proves `memory.cnf` was read. On a
  kernel without the memory cgroup docker discards the cap, so that one assertion
  skips there, saying why; the env and `memory.cnf` checks still run.
- The 65 existing real-database tests are unchanged and are the regression check.
- The existing sweep tests (`test_leaked_container_cleanup.py`) and workflow
  structure tests (`test_ci_workflows.py`) keep passing with the new name.

## Out of Scope

- The rest of the Pi RAM plan: moving CI to hosted ARM runners, zram, memory limits on
  other containers.
- Running tests in parallel (pytest-xdist); the shared server assumes one test at a
  time.
- Changing what any real-database test asserts.

## Further Notes

- The memory cap only takes effect if the kernel has the memory cgroup enabled.
  Without it, docker warns and runs the container uncapped, the same as production
  (see `chore-reduce-mariadb-memory.md`).
- The sweep still assumes one job at a time on the single runner and nobody running
  the MariaDB tests by hand on the host while a job starts or ends.
