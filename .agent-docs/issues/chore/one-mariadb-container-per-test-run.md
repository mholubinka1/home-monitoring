> Work complete — PR ready to merge.

# Issues: chore/one-mariadb-container-per-test-run

## One shared, reset-per-test MariaDB server

**GitHub issue**: #847

**Blocked by**: None

**User stories**: 1, 2, 4, 5

### What to build

A repo-root conftest starts one MariaDB container for the whole test run and always
removes it with its volume. A per-test fixture resets the server to empty before each
real-database test. libs/common's and scripts' `mariadb_container` fixtures use the
shared server and yield what they yield today, so no test module changes. The two
duplicated docker-free cleanup modules become one, driving the root conftest. The
leaked-container sweep's name pattern and the build job's disk-guard hint use the new
container name.

### Acceptance criteria

- [x] Given three tests that take the per-test fixture, when the run finishes, then docker was asked to start exactly one container and to remove it, with its volume, exactly once.
- [x] Given `docker run` exits non-zero or times out after creating the container, when a test takes the fixture, then that test fails in setup and the container is still removed with its volume.
- [x] Given a test left a database, a user, an open connection and the rename guard procedure behind, when the next real-database test starts, then the server has none of them.
- [x] Given docker is not available, when the real-database tests run, then they are skipped, not failed.
- [x] Given the container name the root conftest generates, when the leaked-container sweep runs, then it removes that container and the disk-guard hint names its prefix.

---

## Production memory settings on the test server

**GitHub issue**: #848

**Blocked by**: #847

**User stories**: 3

### What to build

The shared test server runs with the production database's memory settings: a 512 MB
cap with no swap, `MALLOC_ARENA_MAX=2`, and production's `memory.cnf` mounted
read-only.

### Acceptance criteria

- [x] Given the test run starts its server, when docker is asked to run it, then the command carries `--memory 512m`, `--memory-swap 512m`, `MALLOC_ARENA_MAX=2` and the read-only memory.cnf mount.
- [x] Given the real test server is running, when it is inspected, then its memory limit and memory+swap limit are both 512 MB, its env has `MALLOC_ARENA_MAX=2`, and `@@key_buffer_size` is 8 MB.

---
