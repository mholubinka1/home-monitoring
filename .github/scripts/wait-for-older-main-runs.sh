#!/usr/bin/env bash
# Waits until no older run of this workflow on main is still unfinished, so main builds
# publish `latest` in merge order. Hosted runners run main builds in parallel; without
# this, an older run whose push is slow could finish last and leave `latest` on the older
# image. See spec chore-ci-hosted-arm-runners.
#
# Needs GH_TOKEN (with actions: read), GITHUB_REPOSITORY, GITHUB_RUN_ID, WORKFLOW_FILE,
# POLL_SECONDS and WAIT_LIMIT_SECONDS. Older means a lower run ID; unfinished means any
# status but `completed`. A failed API call is retried on the next poll. Exits 1 if older
# runs are still unfinished at the limit, so nothing is pushed. Only the newest 100 main
# runs (push or manual) are listed: an unfinished run older than those is not waited for.
set -uo pipefail

runs_url="repos/${GITHUB_REPOSITORY}/actions/workflows/${WORKFLOW_FILE}/runs?branch=main&per_page=100"
deadline=$((SECONDS + WAIT_LIMIT_SECONDS))

while :; do
  if answer=$(gh api "$runs_url"); then
    # -e: an empty answer gives jq no result, which must fail, not read as "none older".
    older=$(jq -er --argjson own "$GITHUB_RUN_ID" \
      '[.workflow_runs[] | select(.id < $own and .status != "completed") | .id] | join(" ")' \
      <<<"$answer") || older="unknown (could not read the API answer)"
    if [ -z "$older" ]; then
      echo "No older main run is unfinished; publishing."
      exit 0
    fi
    echo "Waiting for older main runs to finish: ${older}"
  else
    older="unknown (the GitHub API call failed)"
    echo "::warning::Could not list main runs; trying again in ${POLL_SECONDS}s."
  fi
  if [ "$SECONDS" -ge "$deadline" ]; then
    echo "::error::Older main runs still unfinished after ${WAIT_LIMIT_SECONDS}s: ${older}. Nothing was pushed. Re-run this job once they finish, unless a newer main run has published since: a re-run would push this older image over it."
    exit 1
  fi
  sleep "$POLL_SECONDS"
done
