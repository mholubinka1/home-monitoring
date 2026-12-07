"""The wait before a main build publishes `latest`: hosted runners run main builds in
parallel, so a main run pushes only once every older main run has finished, or two quick
merges could leave `latest` on the older image.

The script runs against a fake `gh` that replays one canned GitHub API answer per call.
"""

import json
import os
import subprocess
from pathlib import Path
from typing import Any

SCRIPT = (
    Path(__file__).resolve().parents[2]
    / ".github"
    / "scripts"
    / "wait-for-older-main-runs.sh"
)
OWN_RUN_ID = 500

FAKE_GH = """#!/usr/bin/env bash
# Replays the next canned answer: answer-1, answer-2, ... ; FAIL makes the call fail.
calls_file="$FAKE_GH_DIR/calls"
n=$(( $(cat "$calls_file" 2>/dev/null || echo 0) + 1 ))
echo "$n" > "$calls_file"
echo "$*" >> "$FAKE_GH_DIR/args"
answer="$FAKE_GH_DIR/answer-$n"
[ -f "$answer" ] || answer=$(ls "$FAKE_GH_DIR"/answer-* | sort -t- -k2 -n | tail -n 1)
if [ "$(cat "$answer")" = FAIL ]; then
  echo "HTTP 502: Bad Gateway" >&2
  exit 1
fi
cat "$answer"
"""


def _runs(*runs: tuple[int, str]) -> str:
    """A GitHub API answer listing workflow runs as (run ID, status)."""
    return json.dumps(
        {"workflow_runs": [{"id": run_id, "status": status} for run_id, status in runs]}
    )


def _wait(tmp_path: Path, *answers: str, limit_seconds: int = 30) -> dict[str, Any]:
    for n, answer in enumerate(answers, start=1):
        (tmp_path / f"answer-{n}").write_text(answer)
    fake = tmp_path / "gh"
    fake.write_text(FAKE_GH)
    fake.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
        "FAKE_GH_DIR": str(tmp_path),
        "GITHUB_REPOSITORY": "owner/repo",
        "GITHUB_RUN_ID": str(OWN_RUN_ID),
        "WORKFLOW_FILE": "ci.yml",
        "POLL_SECONDS": "0",
        "WAIT_LIMIT_SECONDS": str(limit_seconds),
    }
    result = subprocess.run(
        ["bash", str(SCRIPT)],  # as the workflow step runs it
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    calls_file = tmp_path / "calls"
    return {
        "code": result.returncode,
        "output": result.stdout + result.stderr,
        "calls": int(calls_file.read_text()) if calls_file.exists() else 0,
    }


def test_with_no_older_main_run_unfinished_the_publish_goes_ahead_at_once(
    tmp_path: Path,
) -> None:
    # Given only this run and an older finished one
    result = _wait(tmp_path, _runs((OWN_RUN_ID, "in_progress"), (499, "completed")))

    # Then the wait ends after one look
    assert result["code"] == 0, result["output"]
    assert result["calls"] == 1


def test_an_older_main_run_still_running_holds_the_publish_until_it_finishes(
    tmp_path: Path,
) -> None:
    # Given an older main run in progress on the first look and finished on the second
    result = _wait(
        tmp_path,
        _runs((OWN_RUN_ID, "in_progress"), (498, "in_progress")),
        _runs((OWN_RUN_ID, "in_progress"), (498, "completed")),
    )

    # Then it waited for it, then let the publish go ahead
    assert result["code"] == 0, result["output"]
    assert result["calls"] == 2
    assert "498" in result["output"]


def test_an_older_main_run_unfinished_at_the_limit_stops_the_publish(
    tmp_path: Path,
) -> None:
    # Given an older main run that is still queued when the wait runs out
    result = _wait(
        tmp_path,
        _runs((OWN_RUN_ID, "in_progress"), (497, "queued")),
        limit_seconds=0,
    )

    # Then the step fails, naming that run, so nothing is pushed
    assert result["code"] == 1, result["output"]
    assert "::error::" in result["output"]
    assert "497" in result["output"]


def test_a_failed_api_call_is_retried_on_the_next_poll(tmp_path: Path) -> None:
    # Given the first API call fails and the second finds nothing older unfinished
    result = _wait(tmp_path, "FAIL", _runs((OWN_RUN_ID, "in_progress")))

    # Then it warned, tried again and let the publish go ahead
    assert result["code"] == 0, result["output"]
    assert result["calls"] == 2
    assert "::warning::" in result["output"]


def test_a_newer_main_run_does_not_hold_the_publish(tmp_path: Path) -> None:
    # Given a newer main run still in progress and an older one waiting for approval
    result = _wait(
        tmp_path,
        _runs((501, "in_progress"), (OWN_RUN_ID, "in_progress"), (496, "waiting")),
        _runs((501, "in_progress"), (OWN_RUN_ID, "in_progress"), (496, "completed")),
    )

    # Then only the older one was waited for
    assert result["code"] == 0, result["output"]
    assert result["calls"] == 2
    assert "501" not in result["output"]


def test_it_lists_every_run_of_this_workflow_on_main_push_or_manual(
    tmp_path: Path,
) -> None:
    _wait(tmp_path, _runs((OWN_RUN_ID, "in_progress")))

    asked = (tmp_path / "args").read_text()
    assert "repos/owner/repo/actions/workflows/ci.yml/runs" in asked
    assert "branch=main" in asked
    assert "event=" not in asked, "a manual main run publishes too"


def test_an_api_that_keeps_failing_stops_the_publish_at_the_limit(
    tmp_path: Path,
) -> None:
    # Given every API call fails, so it never learns whether older runs finished
    result = _wait(tmp_path, "FAIL", limit_seconds=0)

    # Then it does not take silence for "all clear": nothing is pushed
    assert result["code"] == 1, result["output"]
    assert "API call failed" in result["output"]


def test_an_unreadable_api_answer_stops_the_publish_at_the_limit(
    tmp_path: Path,
) -> None:
    # Given the API answers with something that is not a list of runs
    result = _wait(tmp_path, "<html>rate limited</html>", limit_seconds=0)

    # Then it does not take it for "all clear": nothing is pushed
    assert result["code"] == 1, result["output"]
    assert "could not read" in result["output"]


def test_an_empty_api_answer_stops_the_publish_at_the_limit(tmp_path: Path) -> None:
    # Given the API call succeeds but answers with nothing at all
    result = _wait(tmp_path, "", limit_seconds=0)

    # Then it does not take the silence for "all clear": nothing is pushed
    assert result["code"] == 1, result["output"]
    assert "could not read" in result["output"]
