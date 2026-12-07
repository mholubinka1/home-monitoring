# CI can be run by hand to publish the images

## Problem Statement

CI publishes the `latest` images only when a main push changes an image input. There is no way to publish without a code change. After CI moved to GitHub-hosted runners (chore-ci-hosted-arm-runners), the first hosted-built image would have to wait for the next app change. The same gap applies whenever the images need rebuilding without a code change, for example to pick up a patched base image after an incident. Proving the image builds on a branch that changes no image input also needs a throwaway branch with a dummy commit.

## Solution

The CI workflow gets GitHub's "Run workflow" button (`workflow_dispatch`, no inputs). A manual run always does everything: every check, the full test suite and both image builds. On main it then publishes both `latest` images through the same wait-for-older-main-runs step as a push. On any other branch it builds both images without pushing. Push runs are unchanged.

## User Stories

1. As the owner, I want to start CI by hand on main, so that I can publish fresh images without a code change.
2. As the owner, I want a manual main run to pass every check and the full test suite before it publishes, so that nothing untested reaches `latest`.
3. As the owner, I want a manual run on a branch to build both images without pushing, so that I can prove the images build without a throwaway commit.
4. As the owner, I want a manual main run to wait for older main runs, and newer main runs to wait for it, so that publishes stay in order.
5. As the owner, I want push runs to behave exactly as before, including the baseline raise staying push-only, so that nothing about everyday CI changes.
6. As a maintainer, I want ADR-0012 to say why a manual trigger keeps the push-only reasoning, so that it isn't read as reopening fork runs.

## Implementation Decisions

- **CI workflow.** `on:` gains `workflow_dispatch:` with no inputs. `pull_request` stays absent. The two push steps and the wait step change `github.event_name == 'push'` to push or workflow_dispatch, and stay main-only and images-only. The branch image build already runs off main whenever images are wanted, so a manual branch run builds without pushing. The coverage baseline raise stays `github.event_name == 'push'`.
- **Change classifier (`classify-changes.sh`).** When `GITHUB_EVENT_NAME` is `workflow_dispatch`, it skips the diff and writes the full run (`lane=code`, `images=true`, every Markdown file) with a notice that this is a manual run. It does not use the existing "could not work out what changed" warning, which would read as a fault. Push runs are classified as before.
- **Wait script (`wait-for-older-main-runs.sh`).** It lists every run of the workflow on main, not only push events. On main only push and manual runs occur, and both can publish.
- **Unchanged.** Concurrency: a manual main run shares its commit's group, and main runs are never cancelled. A manual branch run cancels that branch's older run, as a push does. Required checks and permissions are also unchanged.
- **ADR-0012.** Add a dated note: only someone with write access can start a manual run, and it runs the repo's own code from the chosen branch, never a fork's. The push-only reasoning therefore holds.
- **After merge.** Start a manual run on main (`gh workflow run ci.yml --ref main`). Check both images are pushed as arm64, then recreate octopus-app and hive-app on the Pi from them and check they run cleanly.

## Testing Decisions

The repo's existing seams for CI behaviour:

- **Classifier** (`test_classify_changes.py`, a throwaway repo): a manual run on main runs everything even when the last merge was docs-only; a manual run on a branch with only docs changes also runs everything; a push run with the same change still gets its normal lane.
- **Workflow structure** (`test_ci_workflows.py`): the trigger has `push` and `workflow_dispatch` and still no `pull_request`; the push steps and the wait step run on main for push or workflow_dispatch when images changed; the baseline raise stays push-only.
- **Wait script** (`test_wait_for_older_main_runs.py`): the query lists this workflow's runs on main without an event filter.
- The branch push of this change runs the new CI. After merge, a manual run on main proves the trigger end to end.

## Out of Scope

- Inputs or options on the manual trigger, such as publishing only one image.
- A publish-only run that skips the tests.
- Other repos.

## Further Notes

- A manual run on a superseded commit is not possible: GitHub runs the branch's current tip.
