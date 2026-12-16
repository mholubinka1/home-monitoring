> Work complete — PR ready to merge.

# Issues: chore-octopus-app-tick

## The Tick runs due steps in order and records them

**GitHub issue**: #875

**Blocked by**: None

**User stories**: 1, 3, 4, 5, 6, 9, 10, 11, 14, 16, 17

### What to build

A new module in `common` holds the Tick. It contains:

- `Step`
- the Due Time rules `hourly`, `every_hours(n)`, `daily_at(time)` and `every_tick`
- `NOTHING_TO_DO`
- a Tick whose `tick(now)` reads the last success of every step and hands the ordered due
  list to one Worker thread

The Worker runs the due steps in list order and records `success` or `failure` in `job_run`,
stamped with the Tick's injected clock. The common MariaDB client gains
`latest_successes(job_names)`, and `record_job_run` gains an optional `ran_at`. This slice has
no dependants yet and no loop. It is tested through `tick(now)` against the test MariaDB.

### Acceptance criteria

- [x] Given an hourly step that last succeeded at 18:05, when tick(19:05), then it runs and job_run has a success stamped 19:05.
- [x] Given an hourly step that succeeded at 19:05, when tick(19:15), then it does not run.
- [x] Given an hourly step that failed at 19:05, when tick(19:15), then it runs again.
- [x] Given a daily_at(04:00) step that succeeded at 04:05, when tick(04:25) (a restart), then it does not run; given no success since 04:00, it runs.
- [x] Given every_hours(4) steps, when tick(08:05 local), then they run, and at 09:05 they don't.
- [x] Given an every_tick step returning NOTHING_TO_DO, when tick, then it runs and no row is recorded.
- [x] Given steps A, B, C all due, when tick, then they run in list order.
- [x] Given an hourly step on 25 Oct 2026, when ticks at 01:05 BST and 01:05 GMT, then it runs at both; on 29 Mar 2026, ticks at 00:05 and 02:05 local each run it once.
- [x] Given job names with and without successes in job_run, when latest_successes is read, then it returns the newest success per name and omits the rest.

---

## Dependants, a busy Worker, the startup job and the loop

**GitHub issue**: #876

**Blocked by**: #875

**User stories**: 7, 12, 13, 14, 15

### What to build

This slice adds the rest of the Tick:

- **`needs`.** A step whose need has not succeeded since its own Due Time records `skipped`
  and stays due. It runs in the same pass once the need succeeds.
- **The busy check.** A Tick that finds the Worker running logs a WARNING naming the step,
  and hands nothing over.
- **`submit(step)`**, for the startup job.
- **`next_tick_after(now)`** for the :05/:15 alignment, and **`run_forever(sleep)`**.
- **Resilience.** The Worker thread survives an unexpected error.

### Acceptance criteria

- [x] Given B needs A and A fails at 19:05, when tick(19:05), then B records skipped and stays due.
- [x] Given B needs A and A succeeds at 19:15 after failing at 19:05, when tick(19:15), then B runs in the same pass after A.
- [x] Given B needs A, A succeeded at 19:05 and B failed, when tick(19:15), then only B runs.
- [x] Given the Worker still running a step, when tick, then nothing is handed over and a WARNING names the running step.
- [x] Given submit(step) at startup, when the next tick fires while it runs, then that tick is skipped, and the submitted step's outcome is recorded.
- [x] Given 19:07:12, 19:55:00, 23:58 and instants on both 2026 clock-change nights, when next_tick_after runs, then it returns 19:15:00, 20:05:00, 00:05 the next day and the next :x5 minute respectively.
- [x] Given a Worker pass hits an unexpected error outside a step, when the next tick fires, then the Worker runs that pass.

---

## octopus-app runs on the Tick

**GitHub issue**: #877

**Blocked by**: #876

**User stories**: 2, 8, 15, 18

### What to build

octopus-app's `main` builds its 13 steps in the spec's order with their Due Time rules and
needs. It then runs the Startup Backfill and builds the Tick. When the counted-days gate is
unmet, it submits the yearly-comparison backfill. Then it runs the loop.

The following are deleted:

- the per-job thread and backoff helpers, the `register_*` functions and `run_pending_safely`
- the five startup syncs
- octopus-app's `retry_with_exponential_backoff`
- `ready_for_first_fit`
- the `schedule` dependency

The old scheduling tests go too, each rule mapped to its replacement. The README's
scheduling section describes the Tick.

### Acceptance criteria

- [x] Given build_steps, when it is called, then it lists the 13 jobs in the spec's order, with their due rules and needs.
- [x] Given agile and cost due at 19:05, when tick, then cost runs after agile succeeds in the same pass; if agile fails, cost records skipped.
- [x] Given every job succeeded at 18:05 and 04:05, when tick(18:25), then nothing runs.
- [x] Given the counted-days gate unmet, when main starts, then yearly_comparison_backfill is submitted to the Worker; when met, it is not.
- [x] Given the old helpers, register_* functions, startup syncs, retry_with_exponential_backoff, ready_for_first_fit and the schedule dependency, when the suite runs, then they are gone and the suite passes.
- [ ] Given octopus-app is deployed, when a day has passed, then job_run shows the hourly jobs at about hh:05, the daily chain once after 04:05, day_ahead between 00:05 and 01:00, and no 'skipped: worker' log lines (checked after merge, not in CI).

---
