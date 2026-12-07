"""The structure the CI workflows must keep, pinned because GitHub Actions behaviour cannot
be exercised locally. Each rule exists because of a real incident on the single
self-hosted ARM64 runner (which is also the production Pi):

- superseded runs of one branch queued for 30+ minutes, while `main` builds publish the
  `latest` image that gets deployed and must never be cancelled;
- the runner's root disk filled up and CI reported "MariaDB container ... never became
  ready" instead of "disk full";
- a push during a run made the coverage-baseline bot push fail a build whose tests had
  all passed."""

import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

WORKFLOWS_DIR = Path(__file__).resolve().parents[2] / ".github" / "workflows"
WORKFLOW_FILES = ["ci.yml"]


def _without_outer_git() -> dict[str, str]:
    """The environment minus git's GIT_* variables: a commit hook sets them, and
    in a worktree GIT_INDEX_FILE is absolute, so a test repository's git
    commands would otherwise write to the outer repository's index."""
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def _workflow(name: str) -> dict[str, Any]:
    return yaml.safe_load((WORKFLOWS_DIR / name).read_text(encoding="utf-8"))


@pytest.mark.parametrize("workflow_file", WORKFLOW_FILES)
def test_superseded_branch_runs_are_cancelled_but_main_runs_never_are(
    workflow_file: str,
) -> None:
    concurrency = _workflow(workflow_file).get("concurrency")

    assert concurrency, f"{workflow_file} declares no concurrency, so old runs pile up"
    cancel = str(concurrency["cancel-in-progress"])
    group = str(concurrency["group"])
    assert (
        "refs/heads/main" in cancel and "!=" in cancel
    ), f"cancel-in-progress must be false on main and true elsewhere, got {cancel!r}"
    assert "github.sha" in group and "refs/heads/main" in group, (
        "a main run's group must include the commit SHA, otherwise a newer pending "
        f"main run replaces an older pending one and skips its image build: {group!r}"
    )
    assert "github.workflow" in group, (
        "the group must include the workflow name, otherwise any other workflow on the "
        f"same ref would cancel this one: {group!r}"
    )


SELF_HOSTED_JOBS = [
    ("ci.yml", "checks"),
    ("ci.yml", "build"),
]


def _steps(workflow_file: str, job: str) -> list[dict[str, Any]]:
    return _workflow(workflow_file)["jobs"][job]["steps"]


@pytest.mark.parametrize(("workflow_file", "job"), SELF_HOSTED_JOBS)
def test_the_first_step_of_a_self_hosted_job_fails_fast_on_a_nearly_full_disk(
    workflow_file: str, job: str
) -> None:
    guard = _steps(workflow_file, job)[0]
    script = guard["run"]

    assert "MIN_FREE_GB" in guard.get(
        "env", {}
    ), "the threshold must be a named variable"
    for expected in ("exit 1", "df -h /", "docker system df"):
        assert expected in script, f"the guard must contain {expected!r}"
    for forbidden in ("rm ", "prune"):
        assert (
            forbidden not in script
        ), f"the guard must delete nothing, found {forbidden!r}"


FAKE_DF = """#!/bin/sh
case "$*" in
  *--output*) echo Avail; echo "$FAKE_AVAIL_KB" ;;
  *) echo "fake df $*" ;;
esac
"""
FAKE_DOCKER = """#!/bin/sh
echo "fake docker $*"
[ -n "$FAKE_DOCKER_FAIL" ] && exit 1
exit 0
"""


def _run_guard(
    workflow_file: str,
    job: str,
    tmp_path: Path,
    free_gb: float,
    docker_fails: bool = False,
) -> "subprocess.CompletedProcess[str]":
    guard = _steps(workflow_file, job)[0]
    for name, body in (("df", FAKE_DF), ("docker", FAKE_DOCKER)):
        fake = tmp_path / name
        fake.write_text(body)
        fake.chmod(0o755)
    env = {
        **os.environ,
        **{key: str(value) for key, value in guard["env"].items()},
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        "FAKE_AVAIL_KB": str(int(free_gb * 1024 * 1024)),
    }
    if docker_fails:
        env["FAKE_DOCKER_FAIL"] = "1"
    return subprocess.run(
        # -eo pipefail: as the Actions runner runs `shell: bash`
        ["bash", "-eo", "pipefail", "-c", guard["run"]],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize(("workflow_file", "job"), SELF_HOSTED_JOBS)
def test_the_disk_guard_fails_with_a_clear_message_below_the_threshold(
    workflow_file: str, job: str, tmp_path: Path
) -> None:
    result = _run_guard(workflow_file, job, tmp_path, free_gb=0.1)

    assert result.returncode == 1, result.stdout + result.stderr
    output = result.stdout + result.stderr
    assert "nearly full" in output
    assert "fake df -h /" in output
    assert "fake docker system df" in output
    assert "dangling=true" in output
    assert "builder du" in output


@pytest.mark.parametrize(("workflow_file", "job"), SELF_HOSTED_JOBS)
def test_the_disk_guard_passes_with_enough_free_space(
    workflow_file: str, job: str, tmp_path: Path
) -> None:
    result = _run_guard(workflow_file, job, tmp_path, free_gb=50)

    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize(("workflow_file", "job"), SELF_HOSTED_JOBS)
def test_the_disk_guard_still_explains_itself_when_docker_is_down(
    workflow_file: str, job: str, tmp_path: Path
) -> None:
    # With the daemon unreachable `docker system df` fails; under `bash -e` that must
    # not cut the message short -- the operator still needs to see what to look at.
    result = _run_guard(workflow_file, job, tmp_path, free_gb=0.1, docker_fails=True)

    assert result.returncode == 1, result.stdout + result.stderr
    output = result.stdout + result.stderr
    assert "nearly full" in output
    assert "dangling=true" in output
    assert "builder du" in output


def _baseline_script() -> str:
    steps = _steps("ci.yml", "build")
    (step,) = [s for s in steps if s.get("name") == "Raise coverage baseline"]
    assert (
        step["if"]
        == "success() && github.event_name == 'push' && needs.checks.outputs.lane == 'code'"
    )
    return str(step["run"])


def test_the_baseline_step_fetches_the_branch_and_compares_it_with_the_tested_sha() -> (
    None
):
    script = _baseline_script()

    assert "git fetch origin" in script
    assert "GITHUB_SHA" in script
    assert "::warning::" in script, "a rejected push must be a warning, not a failure"
    assert "Raise coverage baseline to ${ACTUAL}% [skip ci]" in script


class _BaselineRepo:
    """A throwaway clone of a bare `origin` holding the baseline file, on branch `feature`."""

    BRANCH = "feature"

    def __init__(self, root: Path) -> None:
        self.root = root
        self.origin = root / "origin.git"
        self.work = root / "work"
        self._git(root, "init", "--bare", "-b", self.BRANCH, str(self.origin))
        self.work.mkdir()
        self._git(self.work, "init", "-b", self.BRANCH)
        self._git(self.work, "remote", "add", "origin", str(self.origin))
        (self.work / ".github").mkdir()
        (self.work / ".github" / "coverage-baseline.txt").write_text("80\n")
        self._git(self.work, "add", ".")
        self._git(self.work, "commit", "-m", "tested commit")
        self._git(self.work, "push", "origin", self.BRANCH)
        fake_uv = root / "bin" / "uv"
        fake_uv.parent.mkdir()
        fake_uv.write_text('#!/bin/sh\necho "$FAKE_ACTUAL"\n')
        fake_uv.chmod(0o755)

    @staticmethod
    def _git(cwd: Path, *args: str) -> str:
        identity = {
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.com",
        }
        return subprocess.run(
            ["git", *args],
            cwd=cwd,
            env={**_without_outer_git(), **identity},
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()

    def tested_sha(self) -> str:
        return self._git(self.work, "rev-parse", "HEAD")

    def origin_tip(self) -> str:
        return self._git(self.origin, "rev-parse", self.BRANCH)

    def someone_else_pushes(self) -> None:
        other = self.root / "other"
        self._git(self.root, "clone", "-b", self.BRANCH, str(self.origin), str(other))
        (other / "new.txt").write_text("x")
        self._git(other, "add", ".")
        self._git(other, "commit", "-m", "pushed during the run")
        self._git(other, "push", "origin", self.BRANCH)

    def reject_commits(self) -> None:
        hook = self.work / ".git" / "hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)

    def remove_baseline_file(self) -> None:
        (self.work / ".github" / "coverage-baseline.txt").unlink()

    def reject_all_pushes(self) -> None:
        hook = self.origin / "hooks" / "pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)

    def make_origin_unreachable(self) -> None:
        self._git(
            self.work,
            "remote",
            "set-url",
            "origin",
            str(self.root / "no-such-remote.git"),
        )

    def run_step(
        self, actual: int, tested_sha: str
    ) -> "subprocess.CompletedProcess[str]":
        env = {
            **_without_outer_git(),
            "PATH": f"{self.root / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "FAKE_ACTUAL": str(actual),
            "GITHUB_REF_NAME": self.BRANCH,
            "GITHUB_SHA": tested_sha,
            "GIT_CONFIG_GLOBAL": os.devnull,
        }
        return subprocess.run(
            [
                "bash",
                "-e",
                "-c",
                _baseline_script(),
            ],  # -e: as the Actions runner runs `shell: bash`
            cwd=self.work,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )


def test_a_risen_coverage_on_an_unmoved_branch_pushes_the_baseline_commit(
    tmp_path: Path,
) -> None:
    repo = _BaselineRepo(tmp_path)
    tested = repo.tested_sha()

    result = repo.run_step(actual=85, tested_sha=tested)

    assert result.returncode == 0, result.stdout + result.stderr
    assert repo.origin_tip() != tested, "the baseline commit was not pushed"
    subject = repo._git(repo.origin, "log", "-1", "--format=%s", repo.BRANCH)
    assert subject == "Raise coverage baseline to 85% [skip ci]"


def test_a_risen_coverage_on_a_moved_branch_skips_the_raise_without_failing(
    tmp_path: Path,
) -> None:
    repo = _BaselineRepo(tmp_path)
    tested = repo.tested_sha()
    repo.someone_else_pushes()
    moved_tip = repo.origin_tip()

    result = repo.run_step(actual=85, tested_sha=tested)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "branch moved" in result.stdout.lower()
    assert repo.origin_tip() == moved_tip, "must not push when the branch has moved"
    assert repo.tested_sha() == tested, "must not leave a stray local commit"


def test_a_commit_that_fails_is_a_warning_not_a_failure(tmp_path: Path) -> None:
    # Not only the push: every command on the raise path runs under the runner's
    # fail-fast bash, so each one needs its own guard.
    repo = _BaselineRepo(tmp_path)
    tested = repo.tested_sha()
    repo.reject_commits()

    result = repo.run_step(actual=85, tested_sha=tested)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "::warning::" in result.stdout
    assert repo.origin_tip() == tested, "nothing may be pushed when the commit failed"


def test_an_unreadable_baseline_file_is_a_warning_not_a_failure(tmp_path: Path) -> None:
    repo = _BaselineRepo(tmp_path)
    tested = repo.tested_sha()
    repo.remove_baseline_file()

    result = repo.run_step(actual=85, tested_sha=tested)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "::warning::" in result.stdout


def test_the_baseline_step_is_also_marked_continue_on_error_as_a_backstop() -> None:
    steps = _steps("ci.yml", "build")
    (step,) = [s for s in steps if s.get("name") == "Raise coverage baseline"]

    assert step.get("continue-on-error") is True, (
        "raising the baseline is a nicety, never a gate: anything the explicit "
        "guards miss must still not fail the job"
    )


def test_a_push_that_is_still_rejected_is_a_warning_not_a_failure(
    tmp_path: Path,
) -> None:
    repo = _BaselineRepo(tmp_path)
    tested = repo.tested_sha()
    repo.reject_all_pushes()

    result = repo.run_step(actual=85, tested_sha=tested)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "::warning::" in result.stdout


def test_an_unreachable_origin_skips_the_raise_without_failing(tmp_path: Path) -> None:
    # A failed fetch is a different trigger from a moved branch (same fallback, so it
    # needs its own test): the step cannot tell whether the branch moved, so it must
    # skip rather than risk pushing, and still never fail the build.
    repo = _BaselineRepo(tmp_path)
    tested = repo.tested_sha()
    repo.make_origin_unreachable()

    result = repo.run_step(actual=85, tested_sha=tested)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "skipping the baseline raise" in result.stdout.lower()
    assert repo.tested_sha() == tested, "must not leave a stray local commit"


def test_coverage_that_has_not_risen_makes_no_commit(tmp_path: Path) -> None:
    repo = _BaselineRepo(tmp_path)
    tested = repo.tested_sha()

    result = repo.run_step(actual=80, tested_sha=tested)

    assert result.returncode == 0, result.stdout + result.stderr
    assert repo.tested_sha() == tested
    assert repo.origin_tip() == tested


SWEEP_ACTION = "./.github/actions/remove-leaked-test-containers"
BUILD_FILE, BUILD_JOB = "ci.yml", "build"


def _index_of(steps: list[dict[str, Any]], name: str) -> int:
    matches = [i for i, step in enumerate(steps) if step.get("name") == name]
    assert len(matches) == 1, f"expected exactly one step named {name!r}, got {matches}"
    return matches[0]


def test_the_build_job_sweeps_leaked_test_containers_after_checkout_and_before_the_tests() -> (
    None
):
    # A cancelled run is killed mid-pytest and leaks its MariaDB test container; see
    # test_leaked_container_cleanup.py for the script's behaviour.
    steps = _steps(BUILD_FILE, BUILD_JOB)
    sweeps = [i for i, step in enumerate(steps) if step.get("uses") == SWEEP_ACTION]

    assert len(sweeps) == 2, f"expected a start and an end sweep, got steps {sweeps}"
    start = sweeps[0]
    assert start > _index_of(steps, "Checkout"), (
        "a local action only exists once the repo is checked out, so the sweep "
        "must come after the Checkout step"
    )
    assert start < _index_of(
        steps, "Run tests"
    ), "the start-of-job sweep must run before the tests that create containers"
    assert "if" not in steps[start], (
        "the start-of-job sweep takes the implicit success(): it runs once the disk "
        "guard and Checkout passed, and the final always() sweep covers failure/cancel"
    )
    assert (
        steps[start].get("continue-on-error") is True
    ), "housekeeping must never fail the build"
    assert steps[start].get("timeout-minutes"), (
        "a hung docker call must not hold the single runner for the default six hours: "
        "bound the sweep with timeout-minutes"
    )


def test_the_build_job_sweeps_again_at_the_end_even_when_cancelled() -> None:
    last = _steps(BUILD_FILE, BUILD_JOB)[-1]

    assert last.get("uses") == SWEEP_ACTION, f"the last step must be the sweep: {last}"
    assert (
        last.get("if") == "always()"
    ), "the final sweep must use always() so it still runs when the job is cancelled"
    assert last.get("continue-on-error") is True, (
        "the final sweep must never change the job result "
        "(for example if the job failed before Checkout and the action is missing)"
    )
    assert last.get(
        "timeout-minutes"
    ), "the final sweep must be bounded by timeout-minutes so a hung docker cannot hold the runner"


def test_the_checks_job_needs_no_sweep_because_it_never_runs_pytest() -> None:
    # Only the build job runs pytest, so only it can leak MariaDB test containers. If
    # the checks job ever runs pytest, it needs the same sweep. This only inspects the
    # job's `run:` scripts; a third-party action that runs pytest internally would not
    # be caught.
    commands = [
        str(step["run"]) for step in _steps("ci.yml", "checks") if "run" in step
    ]

    assert not any(
        "pytest" in command for command in commands
    ), "the checks job now runs pytest: add the leaked-container sweep to it as well"


def test_the_tests_and_images_wait_for_the_checks_to_pass() -> None:
    # A lint failure must stop the run before the much longer test suite takes the
    # single runner.
    build = _workflow("ci.yml")["jobs"]["build"]

    assert build.get("needs") == "checks"


def test_the_tests_run_under_the_cheap_coverage_tracer() -> None:
    steps = _steps(BUILD_FILE, BUILD_JOB)
    run_tests = steps[_index_of(steps, "Run tests")]

    assert run_tests.get("env", {}).get("COVERAGE_CORE") == "sysmon", (
        "without sys.monitoring, coverage makes the CPU-bound tests several times slower "
        "on the runner"
    )


# The lanes. The classifier (see test_classify_changes.py) says what kind of change a
# push is; these pin which steps each kind runs.
PYTHON_CHECKS = [
    "Verify uv.lock is consistent with pyproject.toml",
    "Install project dependencies",
    "Validate pyproject.toml",
    "Audit dependencies for known vulnerabilities",
    "Type check with mypy",
    "Check import ordering with isort",
    "Check code formatting with black",
    "Check linting with ruff",
    "Check linting with pylint",
    "Security analysis with bandit",
]
ALWAYS_CHECKS = [
    "Check YAML style with yamllint",
    "Lint GitHub Actions workflows with actionlint",
    "Lint shell scripts with shellcheck",
    "Check spelling with codespell",
    "Check markdown style",
    "Scan for secrets with gitleaks",
]


def _step(workflow_file: str, job: str, name: str) -> dict[str, Any]:
    steps = _steps(workflow_file, job)
    return steps[_index_of(steps, name)]


def test_the_checks_job_classifies_the_change_right_after_checkout() -> None:
    checks = _workflow("ci.yml")["jobs"]["checks"]
    steps = checks["steps"]
    classify = _index_of(steps, "Classify the change")

    assert classify == _index_of(steps, "Checkout repository") + 1
    assert steps[classify]["id"] == "classify"
    assert ".github/scripts/classify-changes.sh" in steps[classify]["run"]
    for output in ("lane", "images"):
        assert (
            checks["outputs"][output] == f"${{{{ steps.classify.outputs.{output} }}}}"
        )


@pytest.mark.parametrize("name", PYTHON_CHECKS)
def test_the_python_checks_run_only_for_code(name: str) -> None:
    assert (
        _step("ci.yml", "checks", name).get("if")
        == "steps.classify.outputs.lane == 'code'"
    )


@pytest.mark.parametrize("name", ALWAYS_CHECKS)
def test_the_cheap_lints_run_for_every_change(name: str) -> None:
    assert "if" not in _step("ci.yml", "checks", name)


def test_the_link_check_runs_only_on_the_markdown_files_that_changed() -> None:
    step = _step("ci.yml", "checks", "Check markdown links")

    assert step.get("if") == "steps.classify.outputs.changed_md != ''"
    assert step["env"]["CHANGED_MD"] == "${{ steps.classify.outputs.changed_md }}"
    assert "find ." not in step["run"], "the link check must not walk every file"


def test_docs_only_changes_skip_the_tests_and_images_job() -> None:
    assert (
        _workflow("ci.yml")["jobs"]["build"].get("if")
        == "needs.checks.outputs.lane != 'docs'"
    )


def test_grafana_changes_run_only_the_dashboard_tests() -> None:
    # Dashboard tests live in more than one package (scripts/tests and the octopus-app
    # tests), so they are picked by name rather than by directory.
    step = _step(BUILD_FILE, BUILD_JOB, "Run the dashboard tests")

    assert step.get("if") == "success() && needs.checks.outputs.lane == 'grafana'"
    assert step["run"] == "uv run pytest -k grafana"


def test_every_test_that_reads_the_grafana_files_has_grafana_in_its_name() -> None:
    # Otherwise a Grafana-only change would skip it.
    tests_root = WORKFLOWS_DIR.parents[1]
    grafana_dir = '/ "data" / "grafana"'
    readers = [
        path
        for package in ("apps", "libs", "scripts")
        for path in (tests_root / package).rglob("test_*.py")
        if grafana_dir in path.read_text(encoding="utf-8")
        and path != Path(__file__).resolve()
    ]

    assert readers, "expected at least one dashboard test"
    for path in readers:
        assert (
            "grafana" in path.name
        ), f"{path} reads the Grafana files but -k grafana misses it"


def test_code_changes_run_the_full_test_suite() -> None:
    step = _step(BUILD_FILE, BUILD_JOB, "Run tests")

    assert step.get("if") == "success() && needs.checks.outputs.lane == 'code'"


ON_MAIN = "github.ref == 'refs/heads/main'"
IMAGES_CHANGED = "needs.checks.outputs.images == 'true'"
PUSH_STEPS = ["Push the octopus-app image", "Push the hive-app image"]
# A push, or a run started by hand ("Run workflow"), publishes from main.
PUBLISHING_EVENT = (
    "(github.event_name == 'push' || github.event_name == 'workflow_dispatch')"
)


def test_ci_runs_on_push_or_by_hand_but_never_for_pull_requests() -> None:
    # PyYAML reads the bare key `on` as True.
    triggers = _workflow(BUILD_FILE)[True]

    assert set(triggers) == {"push", "workflow_dispatch"}
    assert triggers["workflow_dispatch"] is None, "the manual run takes no inputs"


def test_branches_build_both_images_without_logging_in_or_pushing() -> None:
    step = _step(BUILD_FILE, BUILD_JOB, "Build the images without pushing")

    assert (
        step.get("if")
        == f"success() && {IMAGES_CHANGED} && github.ref != 'refs/heads/main'"
    )
    script = str(step["run"])
    assert "deployments/octopus-app/Dockerfile" in script
    assert "deployments/hive-app/Dockerfile" in script
    assert "--push" not in script and "docker login" not in script


@pytest.mark.parametrize("name", PUSH_STEPS)
def test_only_main_pushes_the_latest_image_and_only_when_an_image_input_changed(
    name: str,
) -> None:
    step = _step(BUILD_FILE, BUILD_JOB, name)

    assert step.get("if") == (
        f"success() && {IMAGES_CHANGED} && {ON_MAIN} && {PUBLISHING_EVENT}"
    )
    assert step["env"]["TAG"].endswith(
        ":latest"
    ), "branches no longer publish a dev tag"


@pytest.mark.parametrize("job", ["checks", "build"])
def test_ci_runs_on_github_hosted_arm_runners_not_the_pi(job: str) -> None:
    # The Pi is production: CI next to live MariaDB risks running it out of memory.
    # Hosted ARM builds the same linux/arm64 images the Pi runs.
    assert _workflow(BUILD_FILE)["jobs"][job]["runs-on"] == "ubuntu-24.04-arm"


WAIT_STEP = "Wait for older main runs to finish"


def test_main_waits_for_older_main_runs_before_its_first_push() -> None:
    # Hosted runners run main builds in parallel: an older run's slow push must not
    # land after a newer one and leave `latest` on the older image.
    steps = _steps(BUILD_FILE, BUILD_JOB)
    wait = steps[_index_of(steps, WAIT_STEP)]

    assert _index_of(steps, WAIT_STEP) < min(_index_of(steps, n) for n in PUSH_STEPS)
    assert wait.get("if") == (
        f"success() && {IMAGES_CHANGED} && {ON_MAIN} && {PUBLISHING_EVENT}"
    ), "wait exactly when the push steps will run"
    assert "wait-for-older-main-runs.sh" in wait["run"]
    assert wait["env"]["GH_TOKEN"] == "${{ github.token }}"
    assert (
        int(wait["env"]["WAIT_LIMIT_SECONDS"]) < int(wait["timeout-minutes"]) * 60
    ), "the step timeout must outlast the script's own limit"
    permissions = _workflow(BUILD_FILE)["jobs"][BUILD_JOB]["permissions"]
    assert permissions.get("actions") == "read", "listing runs needs actions: read"


def test_no_other_step_touches_docker_hub() -> None:
    steps = _steps(BUILD_FILE, BUILD_JOB)
    pushing = [
        step["name"]
        for step in steps
        if "docker login" in str(step.get("with", {}).get("command", ""))
        or "docker login" in str(step.get("run", ""))
    ]

    assert sorted(pushing) == sorted(PUSH_STEPS)


def test_dependabot_opens_routine_update_prs_weekly() -> None:
    # Each update PR costs a full CI run on the single runner. Security updates are
    # not tied to this schedule.
    config = yaml.safe_load(
        (WORKFLOWS_DIR.parent / "dependabot.yml").read_text(encoding="utf-8")
    )
    (uv,) = [u for u in config["updates"] if u["package-ecosystem"] == "uv"]

    assert uv["schedule"]["interval"] == "weekly"
    assert uv["groups"]["python-packages"]["patterns"] == ["*"]


def test_the_classifier_sees_where_main_was_before_the_push() -> None:
    # A push to main can carry several commits; judging only the last one could miss
    # code or image changes in the earlier ones.
    step = _step("ci.yml", "checks", "Classify the change")

    assert step["env"]["PUSH_BEFORE"] == "${{ github.event.before }}"
