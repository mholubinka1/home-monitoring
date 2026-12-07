# Issues: chore/ci-hosted-arm-runners

## CI runs on GitHub-hosted ARM runners

**GitHub issue**: #911

**Blocked by**: None

**User stories**: 1, 2, 3, 4, 5, 6

### What to build

Both CI jobs move from the self-hosted runner on the Pi to GitHub-hosted `ubuntu-24.04-arm` runners. Steps, trigger, lanes, required checks, coverage gate, baseline raise and image publishing are unchanged. The Pi-only housekeeping stays for a return to the Pi, and ADR-0012 records the move. Post-merge checks (the main run publishes both arm64 images, then Watchtower recreates the apps at 03:00 UTC) are a deploy check, not part of this issue.

### Acceptance criteria

- [ ] Given the changed workflow, when actionlint and yamllint run, then they pass.
- [ ] Given a branch push, when CI runs, then both jobs run on ubuntu-24.04-arm and pass: the full suite runs with the MariaDB container tests passing, not skipped; the coverage gate passes; both images build without pushing.
- [ ] Given the Pi housekeeping steps, when the hosted jobs run, then they pass without changing anything.
- [ ] Given ADR-0012, when read, then it says CI is hosted and why push-only stays.

---
