# CI runs on GitHub-hosted ARM runners, not the Pi

## Problem Statement

Both CI jobs (Checks, then Tests and images) run on the self-hosted runner, which is the production Pi. The test suite starts capped MariaDB containers and builds two images on the same machine that runs live MariaDB, hive-app, octopus-app, Grafana and Telegraf. That competes for the Pi's RAM and CPU and risks another out-of-memory event like the one on 2026-11-05. It is the first step of the Pi RAM plan after the session-scoped test database.

## Solution

Both jobs run on GitHub-hosted `ubuntu-24.04-arm` runners, which are free for a public repo. Nothing else about CI changes. The trigger stays push-only. The lanes, required checks ("Checks", "Tests and images"), coverage gate and baseline raise are the same. A main push still publishes `mholubinka1/octopus-app:latest` and `mholubinka1/hive-app:latest`, built natively as linux/arm64 like the Pi, and Watchtower on the Pi still pulls them at 03:00 UTC.

The steps that only matter on the Pi stay in: the disk guards, the gitleaks download clear and the leaked test container sweeps. They do nothing on a fresh VM, and keeping them means a return to the Pi needs only `runs-on` changed back and `gh` installed on the Pi for the wait step (it has `jq`; checked 2026-12-07).

## User Stories

1. As the household, I want CI off the Pi, so that tests and image builds never compete with production for memory.
2. As the owner, I want a main push to still publish both arm64 `latest` images, so that Watchtower keeps deploying at 03:00 UTC.
3. As the owner, I want branch pushes to pass the same required checks, lanes, coverage gate and baseline raise, so that nothing about reviewing and merging changes.
4. As the owner, I want CI to stay push-only, so that PRs don't run twice.
5. As the owner, I want the Pi-only housekeeping kept, so that switching back to the Pi stays small.
6. As a maintainer, I want ADR-0012 to say CI is hosted and why push-only stays, so that its security reasoning isn't misread.
7. As the owner, I want a main run to publish only after every older main run has finished, so that two quick merges don't leave `latest` on the older image.

## Implementation Decisions

- **CI workflow.** In both jobs, `runs-on: [self-hosted, linux, ARM64]` becomes `runs-on: ubuntu-24.04-arm`. The comment above the jobs says they run one after the other on fresh hosted VMs, and that the disk guards, the gitleaks clear and the container sweeps are kept for a return to the Pi. Apart from the wait step below, no step is added, removed or reordered.
- **Images.** Unchanged: the same buildx commands, tags and Docker Hub secrets. Hosted ARM runners build native linux/arm64, which matches the Pi's current images (checked 2026-12-07). The Pi no longer holds a locally built copy after a main run. The README already says a hand-deploy needs `docker compose pull`.
- **Main publishes in merge order.** The Pi's single runner used to run main pushes one at a time. Hosted runners run them in parallel, so with two image-changing merges a few minutes apart, the older run's push could finish last and leave `latest` on the older image. Before its first push, a main build that will publish runs a new script, `wait-for-older-main-runs.sh` in `.github/scripts/`. It polls the GitHub API until no older run of this workflow on main is still unfinished, then lets the pushes go ahead. Older means a lower run ID. Unfinished means any status other than `completed`. The script has the same `if` as the push steps. A failed API call is retried on the next poll. If older runs are still unfinished after the wait limit (30 minutes, polling every 20 seconds), the step fails with an error naming them, and nothing is pushed: re-run the job once they finish, unless a newer main run has published since. A re-run keeps its run ID, so it never waits for newer runs: re-running a superseded main run pushes its older image over `latest`, as it would have on the Pi. Then push a new commit instead. The build job gains `actions: read` for the API call. A shared job-level concurrency group was rejected: GitHub keeps only one waiting run per group, so with three quick merges the middle run would be cancelled and its image could be lost, which the existing concurrency test guards against.
- **ADR-0012.** Add a dated note: CI now runs on GitHub-hosted runners. Push-only is kept because a branch push satisfies the required checks without running each PR twice. The fork-code security reason applies again only if CI returns to the Pi.
- **Out of the repo.** The runner stays registered on the Pi for now, as the fallback if a hosted publish fails. Unregistering and removing it is the next step, once the first hosted main run that changes an image input has published and Watchtower has pulled it.

## Testing Decisions

The change is the CI configuration itself, so the branch push is the test:

- actionlint and yamllint pass on the changed workflow (pre-commit and the Checks job).
- On the branch push, both jobs run on `ubuntu-24.04-arm` and go green. The full suite runs, including the MariaDB container tests (passed, not skipped), and the coverage gate passes.
- This change touches no image input, so the classifier skips the image builds on its own branch push. The classifier judges a branch against its merge-base with main, so the builds are proven on a temporary branch with one extra commit that adds a comment line to `.dockerignore`, an image input. Both images must build there without pushing. The temporary branch is deleted afterwards.
- The wait script is tested with a fake `gh` on `PATH`, like the disk guard: no older unfinished run exits at once; an older run that finishes on a later poll waits, then exits 0; an older run still unfinished at the limit fails with its run ID in the message; a failed API call is retried; an API that keeps failing, or answers with something unreadable or empty, stops the publish at the limit; newer and completed runs are ignored. Workflow-structure tests pin `runs-on: ubuntu-24.04-arm` on both jobs, and the wait step before the first push step, with the push steps' `if`, a step timeout, and `actions: read` on the job.
- For the same reason, merging this change publishes no image. The first hosted publish is the next main push that changes an image input. A deploy check follows it: both `latest` images are pushed as linux/arm64, then Watchtower's next 03:00 UTC run recreates the changed apps from them.

## Out of Scope

- Unregistering or uninstalling the runner from the Pi.
- The other three repos' CI.
- The rest of the Pi RAM plan (measuring, zram, InfluxDB and Telegraf limits, container memory limits).
- Adding a `pull_request` trigger or removing the Pi-only housekeeping.

## Further Notes

- Risks to watch on the branch run: the disk guard's 5 GB threshold on the hosted runner's root disk, and a Docker Hub pull limit on `mariadb:latest` for the test container.
