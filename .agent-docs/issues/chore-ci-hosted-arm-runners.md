> Work complete — PR ready to merge.

# Issues: chore/ci-hosted-arm-runners

## CI runs on GitHub-hosted ARM runners

**GitHub issue**: #911

**Blocked by**: None

**User stories**: 1, 2, 3, 4, 5, 6, 7

### What to build

Both CI jobs move from the self-hosted runner on the Pi to GitHub-hosted `ubuntu-24.04-arm` runners. Steps, trigger, lanes, required checks, coverage gate, baseline raise and image publishing are unchanged. The Pi-only housekeeping stays for a return to the Pi, and ADR-0012 records the move. The image builds are proven on a temporary branch, because this change touches no image input. The first hosted publish (on the next main push that changes an image input) and Watchtower's pull of it are a deploy check, not part of this issue.

### Acceptance criteria

- [x] Given the changed workflow, when actionlint and yamllint run, then they pass.
- [x] Given a branch push, when CI runs, then both jobs run on ubuntu-24.04-arm and pass: the full suite runs with the MariaDB container tests passing, not skipped; the coverage gate passes; both images build without pushing.
- [x] Given the Pi housekeeping steps, when the hosted jobs run, then they pass without changing anything.
- [x] Given ADR-0012, when read, then it says CI is hosted and why push-only stays.
- [x] Given a main build that will publish and no older main run unfinished, when the wait step runs, then it exits at once and the pushes go ahead.
- [x] Given an older main run still unfinished, when the wait step runs, then it polls until that run completes and only then lets the pushes go ahead.
- [x] Given an older main run still unfinished at the wait limit, when the wait step runs, then it fails naming that run and nothing is pushed.
- [x] Given the GitHub API call fails, when the wait step polls, then it retries on the next poll instead of failing.
- [x] Given the CI workflow, when read, then the wait step sits before the first push step with the push steps' condition and a timeout, and the build job can read Actions runs.

---
