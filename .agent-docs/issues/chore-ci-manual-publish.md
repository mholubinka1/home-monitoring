> Work complete — PR ready to merge.

# Issues: chore/ci-manual-publish

## CI can be run by hand to publish the images

**GitHub issue**: #913

**Blocked by**: None

**User stories**: 1, 2, 3, 4, 5, 6

### What to build

The CI workflow gets a "Run workflow" button. A manual run always runs every check, the full suite and both image builds; on main it then publishes both `latest` images through the wait-for-older-main-runs step, and on a branch it builds without pushing. Push runs are unchanged. ADR-0012 records why the push-only reasoning holds.

### Acceptance criteria

- [x] Given a manual run on main after a docs-only merge, when the change classifier runs, then it says code lane, images and every Markdown file.
- [x] Given a manual run on a branch with only docs changes, when the change classifier runs, then it says code lane, images and every Markdown file.
- [x] Given the CI workflow, when read, then it triggers on push and workflow_dispatch and not on pull_request.
- [x] Given a manual run on main with images wanted, when the build job runs, then the wait step and both push steps run; on any other branch they don't.
- [x] Given a manual run, when the build job runs, then the coverage baseline raise does not run.
- [x] Given the wait script, when it lists runs, then it lists this workflow's runs on main of every event.
- [x] Given ADR-0012, when read, then it says a manual trigger keeps the push-only reasoning.

---
