"""A test run shares one MariaDB container, and never leaves it behind.

The real-database tests used to start a container each (69 per run) on the production Pi,
where CI runs. The repo-root conftest now starts one per run and resets it before every
test that takes it. These tests need no docker: they run the real root conftest in a
child pytest with a fake `docker` on PATH and read back what it was asked to do.

The mariadb image declares an anonymous data volume, which a bare `docker rm -f` leaves
behind; a few hundred runs once filled the Pi's disk. So every removal must also take
the volume."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
ROOT_CONFTEST = ROOT / "conftest.py"

# Records every call. Plays a server that starts and becomes ready at once, unless
# $FAKE_RUN_FAILS is set, in which case `docker run` fails the way a daemon error does --
# after the container name has been claimed. $FAKE_DOCKER_DOWN makes `docker info` fail,
# as it does when no daemon is running.
_FAKE_DOCKER = """#!/bin/sh
echo "$*" >> "$FAKE_DOCKER_LOG"
case "$1" in
  info) [ -n "$FAKE_DOCKER_DOWN" ] && exit 1 ;;
  run) [ -n "$FAKE_RUN_FAILS" ] && exit 1; echo 0123456789ab ;;
  logs) echo "ready for connections"; echo "ready for connections" ;;
  port) echo "127.0.0.1:54321" ;;
esac
exit 0
"""

# Printed by a probe test only if its body runs, i.e. if the fixture did NOT fail in setup.
_PROBE_RAN_MARKER = "probe test body ran"

_THREE_PROBES = """
def test_first(fresh_mariadb_server):
    pass


def test_second(fresh_mariadb_server):
    pass


def test_third(fresh_mariadb_server):
    pass
"""

_FAILING_START_PROBE = f"""
def test_probe(fresh_mariadb_server):
    raise AssertionError("{_PROBE_RAN_MARKER}")
"""

# A real `docker run` timeout would make the test wait it out, so `docker run` (still
# logged by the fake docker) raises TimeoutExpired straight away. Patched when the module
# is imported: the server fixture is session-scoped, so it is set up before any
# function-scoped fixture could patch it.
_TIMED_OUT_START_PROBE = """
import subprocess

_real_run = subprocess.run


def _run(argv, **kwargs):
    if argv[:2] == ["docker", "run"]:
        _real_run(argv, **{**kwargs, "check": False})
        raise subprocess.TimeoutExpired(argv, kwargs.get("timeout"))
    return _real_run(argv, **kwargs)


subprocess.run = _run
""" + _FAILING_START_PROBE

# Generous: the child normally finishes in about a second. If a regression made it wait
# (for example on the readiness check), the test should fail rather than hang.
_CHILD_TIMEOUT_SECONDS = 120


def _run_against_fake_docker(
    tmp_path: Path,
    probes: str,
    run_fails: bool = False,
    extra_files: dict[str, str] | None = None,
    docker_down: bool = False,
) -> tuple[subprocess.CompletedProcess[str], list[list[str]]]:
    """Run `probes` in a child pytest on the real root conftest, with a fake `docker` on
    PATH, plus any `extra_files` (relative path -> text). Returns the child's result and
    every docker call it made, split into words."""
    assert ROOT_CONFTEST.exists(), "the repo-root conftest owns the test server"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "docker"
    fake.write_text(_FAKE_DOCKER)
    fake.chmod(0o755)
    project = tmp_path / "project"
    project.mkdir()
    (project / "conftest.py").write_text(ROOT_CONFTEST.read_text(encoding="utf-8"))
    (project / "test_probe.py").write_text(probes)
    for relative_path, text in (extra_files or {}).items():
        (project / relative_path).parent.mkdir(parents=True, exist_ok=True)
        (project / relative_path).write_text(text)
    log = tmp_path / "docker.log"
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "FAKE_DOCKER_LOG": str(log),
        "PYTHONPATH": os.pathsep.join(sys.path),
    }
    if run_fails:
        env["FAKE_RUN_FAILS"] = "1"
    if docker_down:
        env["FAKE_DOCKER_DOWN"] = "1"

    child = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "-q",
            # As the repo runs: the two package conftests share a basename.
            "--import-mode=importlib",
        ],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=_CHILD_TIMEOUT_SECONDS,
    )
    calls = (
        [line.split() for line in log.read_text().splitlines()] if log.exists() else []
    )
    return child, calls


def _started_containers(calls: list[list[str]]) -> list[str]:
    """Names passed to `docker run --name`."""
    return [words[words.index("--name") + 1] for words in calls if words[:1] == ["run"]]


def _removals_of(calls: list[list[str]], name: str) -> list[list[str]]:
    """`docker rm [options] <name>` calls with exactly `name` as the last argument."""
    return [words for words in calls if words[:1] == ["rm"] and words[-1] == name]


def _assert_forced_with_volumes(removal: list[str]) -> None:
    """`removal` is a `rm [options] <name>` call, as the fake docker logged it."""
    options = removal[1:-1]
    short_flags = "".join(
        arg[1:] for arg in options if arg.startswith("-") and not arg.startswith("--")
    )
    assert (
        "f" in short_flags or "--force" in options
    ), f"container must be force-removed, got {removal}"
    assert (
        "v" in short_flags or "--volumes" in options
    ), f"anonymous volumes must be removed, got {removal}"


def test_three_tests_share_one_container_that_is_removed_once_with_its_volume(
    tmp_path: Path,
) -> None:
    child, calls = _run_against_fake_docker(tmp_path, _THREE_PROBES)

    output = child.stdout + child.stderr
    assert child.returncode == 0, f"the three probe tests must pass:\n{output}"
    started = _started_containers(calls)
    assert len(started) == 1, f"expected one docker run for the whole run, got {calls}"
    removals = _removals_of(calls, started[0])
    assert len(removals) == 1, f"expected the container removed once, got {calls}"
    _assert_forced_with_volumes(removals[0])


@pytest.mark.parametrize(
    ("probes", "run_fails"),
    [(_FAILING_START_PROBE, True), (_TIMED_OUT_START_PROBE, False)],
    ids=["exits nonzero", "times out"],
)
def test_a_container_that_fails_to_start_fails_the_test_and_is_still_removed(
    tmp_path: Path, probes: str, run_fails: bool
) -> None:
    child, calls = _run_against_fake_docker(tmp_path, probes, run_fails=run_fails)

    output = child.stdout + child.stderr
    assert (
        child.returncode != 0 and _PROBE_RAN_MARKER not in child.stdout
    ), f"the server fixture must fail the probe test in setup, not let it run:\n{output}"
    started = _started_containers(calls)
    assert len(started) == 1, f"expected one docker run, got {calls}"
    removals = _removals_of(calls, started[0])
    assert (
        removals
    ), f"a container whose start failed must still be removed, got {calls}"
    _assert_forced_with_volumes(removals[0])


_PACKAGE_CONFTESTS = {
    "common_tests": ROOT / "libs" / "common" / "tests" / "conftest.py",
    "scripts_tests": ROOT / "scripts" / "tests" / "conftest.py",
}

_TWO_PACKAGE_PROBES = """
def test_first(mariadb_container):
    pass


def test_second(mariadb_container):
    pass
"""


def test_both_test_packages_share_the_one_container(tmp_path: Path) -> None:
    # The libs/common and scripts conftests each lay their own `mariadb_container`
    # fixture over the root conftest's server; a run of both must still start one.
    package_files = {
        f"{package}/{file}": text
        for package, conftest in _PACKAGE_CONFTESTS.items()
        for file, text in [
            ("conftest.py", conftest.read_text(encoding="utf-8")),
            ("test_probe.py", _TWO_PACKAGE_PROBES),
        ]
    }

    child, calls = _run_against_fake_docker(tmp_path, "", extra_files=package_files)

    output = child.stdout + child.stderr
    assert (
        child.returncode == 0
    ), f"the probe tests in both packages must pass:\n{output}"
    assert "4 passed" in child.stdout, f"expected all four probes to run:\n{output}"
    started = _started_containers(calls)
    assert len(started) == 1, f"expected one docker run for both packages, got {calls}"
    assert (
        len(_removals_of(calls, started[0])) == 1
    ), f"expected one removal, got {calls}"


def test_without_docker_the_real_database_tests_are_skipped_not_failed(
    tmp_path: Path,
) -> None:
    child, calls = _run_against_fake_docker(tmp_path, _THREE_PROBES, docker_down=True)

    output = child.stdout + child.stderr
    assert child.returncode == 0, f"a run without docker must not fail:\n{output}"
    assert "3 skipped" in child.stdout, f"expected the three probes skipped:\n{output}"
    assert not _started_containers(calls), f"nothing may be started, got {calls}"


def _option_values(words: list[str], option: str) -> list[str]:
    """Every value given for `option`, as `--opt value` or `--opt=value`."""
    values = [words[i + 1] for i, word in enumerate(words[:-1]) if word == option]
    values += [word.split("=", 1)[1] for word in words if word.startswith(f"{option}=")]
    return values


def test_the_test_server_runs_with_the_production_database_memory_settings(
    tmp_path: Path,
) -> None:
    _, calls = _run_against_fake_docker(tmp_path, _THREE_PROBES)

    runs = [words for words in calls if words[:1] == ["run"]]
    assert len(runs) == 1, f"expected one docker run, got {calls}"
    run = runs[0]
    assert _option_values(run, "--memory") == ["512m"], f"512 MB cap missing: {run}"
    assert _option_values(run, "--memory-swap") == [
        "512m"
    ], f"no-swap cap missing: {run}"
    env = _option_values(run, "-e") + _option_values(run, "--env")
    assert "MALLOC_ARENA_MAX=2" in env, f"MALLOC_ARENA_MAX=2 missing: {run}"
    mounts = _option_values(run, "-v") + _option_values(run, "--volume")
    assert any(
        mount.endswith("/data/mariadb/memory.cnf:/etc/mysql/conf.d/memory.cnf:ro")
        for mount in mounts
    ), f"production memory.cnf must be mounted read-only into conf.d: {run}"
