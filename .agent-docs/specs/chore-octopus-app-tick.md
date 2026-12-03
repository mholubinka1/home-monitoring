# One Tick with a single Worker drives octopus-app's jobs

## Problem Statement

octopus-app runs its jobs from eight separate `schedule` timers. Each timer starts its own
thread and retries with 1/2/4/8-minute sleeps ([ADR-0007](../adr/0007-background-worker-threads-for-retry-backoff.md)).
This causes three problems for the household and the operator:

- **The order between jobs is not guaranteed.** It is written only in comments.
  cost_forecast reads agile_forecast, but the two are separate 1-hour timers, so a cost
  forecast can run on the previous hour's agile rows. The daily consumption refetch and the
  hourly consumption refresh share a cursor and can overlap
  ([ADR-0011](../adr/0011-periodic-consumption-backfill-full-window-reuse.md)).
- **A restart moves the run times.** Each timer counts its interval from when it was
  registered. Before the 2026-12-03 18:20 UTC restart the hourly jobs ran at about :05; after
  it they ran at 19:23. Six startup syncs then re-run work that had already been done that hour.
- **The scheduling rules are hard to test.** They are spread across eight `register_*`
  functions, two thread helpers and the backoff decorator.

Retries are not the problem: 5 failures in 329 hourly cycles over the 14 days to 2026-12-03.

## Solution

One **Tick** fires at :05, :15, :25, :35, :45 and :55 past each hour, by the local wall
clock. At each Tick:

1. It reads the last success of every job from `job_run`.
2. It works out which jobs are due. A job is due at the first Tick at or after its latest
   **Due Time**, unless `job_run` holds a success since then.
3. It hands the ordered list of due jobs to the one **Worker** thread, which runs them top
   to bottom.

A failed job stays due, so the next Tick retries it 10 minutes later. A job whose hard
dependency has not succeeded since its own Due Time records `skipped` and stays due. It
runs in the same pass once the dependency succeeds. If the Worker is still busy when a
Tick fires, that Tick is skipped and logged.

So the hourly jobs run at hh:05 regardless of restarts. A restart re-runs nothing already
done. A failed job recovers within 10 minutes of the cause going away. Every `job_run` name
is unchanged, so run history and the health panel continue.

Recorded in [ADR-0045](../adr/0045-one-tick-with-a-single-worker-drives-octopus-apps-jobs.md),
which supersedes ADR-0007 for octopus-app.

## User Stories

1. As the household, I want the hourly jobs to run at five past each hour whenever the app
   was last restarted, so that dashboards refresh at a predictable time.
2. As the household, I want the cost forecast to run only after this hour's agile forecast
   has succeeded, so that it never uses the previous hour's agile rows.
3. As the operator, I want a restart to run nothing that has already succeeded since its
   Due Time, so that a restart at 18:20 does not repeat the 18:05 runs or the 04:05 daily chain.
4. As the operator, I want a restart to run, at the first Tick, any job whose Due Time
   passed without a success, so that a job that was due while the app was down is not lost
   for a whole interval.
5. As the operator, I want a failed job to be due again at the next Tick, so that an
   Octopus outage is recovered within 10 minutes of it ending.
6. As the operator, I want each failed attempt recorded as a `failure` row with its error,
   so that the health panel shows the outage as it happens.
7. As the operator, I want a job whose hard dependency has not succeeded since its own Due
   Time to record `skipped` at every Tick and stay due, so that the health panel says why it
   is late. It must run in the same pass as soon as the dependency succeeds.
8. As the operator, I want today's dependencies kept. Comfort day, thermal model and room
   forecast need the heating intervals. Heating model and prune need the consumption
   summary. Cost forecast needs agile forecast. The soft orderings are kept too: summary
   after refetch, room forecast after comfort and thermal. So that what each job reads is
   as fresh as today or fresher.
9. As the operator, I want the daily chain to run at the first Tick at or after 04:00
   local, so that it stays clear of Watchtower's 03:00 update window as today.
10. As the operator, I want consumption and pricing to stay on `refresh_interval_hours`,
    counted from local midnight, so that the config keeps its meaning.
11. As the household, I want the Day-Ahead Forecast check to run at every Tick with its own
    00:00–01:00 local rule, recording a run only when it attempted a calculation, so that
    ADR-0044's midnight behaviour is unchanged.
12. As the operator, I want only one job running at a time, so that heavy queries never
    overlap on the Pi's 512 MB MariaDB and the consumption cursor race is gone.
13. As the operator, I want a Tick that finds the Worker busy to be skipped with a WARNING
    log, so that a hang is visible in the logs and never queues up work.
14. As the operator, I want the Tick never to wait for a job, so that ADR-0007's reason
    (the loop never blocks) still holds.
15. As the operator, I want startup to keep only the Startup Backfill, one Day-Ahead
    Forecast check and the yearly-comparison backfill, so that a restart does no redundant
    syncs. The day-ahead check runs first and is waited for, so a restart late in the
    00:00–01:00 window still calculates that night's forecast (ADR-0044); outside the
    window it finds nothing to do. The yearly backfill then runs on the Worker, so on a
    fresh install the first heating fit waits for it. (Day-ahead check added in code
    review.)
16. As the operator, I want the clock changes handled. On the autumn change the repeated
    hour still gets its own hourly run, and on the spring change the skipped hour causes no
    error or double run. So that the room forecast and pricing stay hourly all year.
17. As a developer, I want the Tick, its Due Time rules and the Worker in one tested module
    in `common`, so that hive-app can adopt it at architecture step 7.
18. As a developer, I want octopus-app's `main` to read as one ordered list of steps, so
    that the order between jobs is in code, not comments.

## Implementation Decisions

### New module `common.tick`

- **`Step`**: a frozen value with these fields:
  - `name`: the `job_run` name
  - `due`: a Due Time rule
  - `needs`: names of earlier steps that must have succeeded since this step's own Due Time
  - `run`: a callable that takes no arguments
- **`run` return value.** `run` may return `NOTHING_TO_DO` to say it had nothing to
  attempt. Then no row is recorded (the day-ahead check). Any other return records
  `success`, and an exception records `failure` with `str(e)`.
- **Soft order is list order.** The steps are given as an ordered list, and the Worker runs
  due steps in that order. A soft "after" therefore needs no field. This is a simplification
  of the design's `after=()` with the same behaviour.
- **Due Time rules**, each a function from `now` to the latest Due Time at or before `now`:
  - `hourly()`: the UTC hour floor. Both the repeated autumn hour and the hour after the
    spring gap have their own Due Time.
  - `every_hours(n)`: the latest local-midnight-anchored multiple of `n` hours. With `n=1`
    it equals `hourly()`.
  - `daily_at(time)`: the latest local `time`.
  - `every_tick()`: always due, and never looks at `job_run`.
- **`next_tick_after(now)`** is pure. It returns the next instant whose minute is 5, 15, 25,
  35, 45 or 55 with seconds at 0. The UK offset is a whole hour, so local and UTC minutes
  agree and clock changes need no special case.
- **`Tick(steps, store, clock)`**:
  - `store` is the common MariaDB client. `clock` returns the current aware UTC instant.
  - **`tick(now)` decides and hands over.** It reads the last success per step name with
    one store call, then builds the due list. If the Worker is busy, it logs a WARNING
    (`Tick at <now> skipped: worker still running <step>.`) and returns. Otherwise it hands
    the list to the Worker and returns at once.
  - **The Worker** runs the list in order. Before each step it checks that step's `needs`
    against the successes read at the Tick plus any recorded earlier in this pass. If a
    need has not succeeded since this step's Due Time, it records `skipped` and moves on.
    That Due Time is taken at the instant the step starts, not at the Tick, so a pass
    that crosses an hour boundary does not run a step on its need's previous-hour data.
    (Changed in Copilot review: agile retried 18:55-19:02, then cost ran at 19:02 on
    18:55 agile data and counted as done for 19:00, so it missed the 19:05 agile.)
  - It stamps every `job_run` row it writes with `clock()`, read when the step starts:
    a run that began before a Due Time read data from before it, so it must not count
    as done for that Due Time. (Changed in code review: a retry starting at 18:55 and
    finishing at 19:02 had counted as done for 19:00.)
  - `submit` on a busy Worker logs a WARNING naming the step and returns None.
  - It never raises out of the thread: an unexpected error is logged.
  - **`submit(step)`** hands one step to the Worker outside a Tick. Startup uses it for the
    yearly backfill, recording the outcome the same way.
  - **`run_forever(sleep)`** loops: sleep until `next_tick_after(clock())`, then
    `tick(clock())`. It catches and logs anything a Tick raises.
- **Interface sketch** (not from a prototype; it records the agreed shape):

  ```python
  @dataclass(frozen=True)
  class Step:
      name: str
      due: Callable[[datetime], datetime | None]  # None = every tick
      run: Callable[[], object]                   # NOTHING_TO_DO = record nothing
      needs: tuple[str, ...] = ()
  ```

### Common MariaDB client (`common.mariadb.client`)

- **New read `latest_successes(job_names) -> dict[str, datetime]`.** It returns the newest
  `success` `ran_at` per name, as aware UTC, omitting names with none. It uses the existing
  `(job_name, ran_at)` index. Trivial on the live DB.
- **`record_job_run` gains an optional `ran_at`**, defaulting to now. hive-app's calls are
  unchanged.
- No schema change.

### octopus-app `main`

- **`build_steps(...)`** returns the ordered step list:
  1. `day_ahead_forecast`: `every_tick`. It returns `NOTHING_TO_DO` when
     `refresh_day_ahead()` returns False.
  2. `consumption_refresh`: `every_hours(refresh_interval_hours)`.
  3. `pricing_refresh`: `every_hours(refresh_interval_hours)`.
  4. `agile_forecast_refresh`: `hourly`.
  5. `cost_forecast_refresh`: `hourly`, needs agile.
  6. `heating_hour_refresh`: `hourly`.
  7. `comfort_day_refresh`: `hourly`, needs heating_hour.
  8. `thermal_model_refresh`: `hourly`, needs heating_hour.
  9. `room_forecast_refresh`: `hourly`, needs heating_hour.
  10. `consumption_backfill`: `daily_at(04:00)`, the full-window refetch.
  11. `update_consumption_summary`: `daily_at(04:00)`.
  12. `heating_model_refresh`: `daily_at(04:00)`, needs the summary.
  13. `prune_old_data`: `daily_at(04:00)`, needs the summary.
- **`main()`**:
  1. Loads config and sets the timezone, as today.
  2. Builds `MonitoringClient`.
  3. Runs the Startup Backfill. It is still blocking, because `consumption_refresh` needs
     the cursor it seeds.
  4. Builds the Tick, then `run_startup_steps`: it submits the `day_ahead_forecast` step
     and waits for it, then, if the data gate says so (rule unchanged:
     `run_backfill_at_startup`'s 183 counted days), submits `yearly_comparison_backfill`.
  5. Calls `run_forever(time.sleep)`.
- **`refresh_interval_hours` must be at least 1** (code review): `every_hours(0)` would
  divide by zero at every Tick while the app looked healthy, so a zero now stops startup
  like any other config error. The key and its meaning are unchanged.
- **`MariaDBClientBase.has_successful_job_run` and `latest_job_run_is_successful`** lose
  their last production caller and are deleted with their tests (code review).
- **Deleted from `main`:**
  - `_with_backoff_recording`, `_run_in_background`, `_run_with_backoff_in_background` and
    `_schedule_refresh_job`
  - every `register_*` function and `run_pending_safely`
  - the five `run_initial_*` syncs, including the startup heating fit. On a fresh install
    the first daily run fits the first model, because `heating_model_refresh` is due when
    it has never succeeded.
- **Also deleted:**
  - `retry_with_exponential_backoff` from octopus-app's decorator module (the transport's
    `@retry` stays)
  - `HeatingModelJob.ready_for_first_fit`, now unused
  - `schedule` from octopus-app's dependencies. hive-app keeps its own.
- **Kept.** The job constants keep their names, so `job_run` history continues. `DAILY_JOB_TIME`
  stays at 04:00.

### Docs

- ADR-0045 is added; ADR-0007 is marked superseded for octopus-app.
- Glossary: Tick, Due Time and Worker are added, and Refresh Loop now points at the Tick.
- The Consumption Backfill Job entry is unchanged in meaning.
- README: the scheduling section describes the Tick.

## Testing Decisions

- **Main seam: `Tick.tick(now)`**, against the existing test MariaDB fixture, with fake steps
  that log their calls. Each test:
  1. seeds `job_run` where needed;
  2. calls `tick(fixed instant)` with a clock fixed at that instant;
  3. joins the Worker;
  4. asserts the order of calls and the `job_run` rows.
- **Behaviour covered at that seam:**
  - Due Time (hourly, every n hours, daily 04:00, every tick)
  - "success since Due Time", restart with nothing due, restart with a missed Due Time
  - failure then retry at the next Tick
  - `skipped` dependants and a same-pass run after the dependency succeeds
  - a busy Worker skipping a Tick with a WARNING
  - `NOTHING_TO_DO`
  - `submit`
  - both 2026 clock changes (29 March, 25 October)
- **Small pure seam: `next_tick_after`**, covering alignment, the hour and day rollover, and
  both clock changes.
- **`latest_successes` and `record_job_run(ran_at=)`** get small tests in common's job_run
  test file, beside the existing ones.
- **octopus-app:**
  - one test of `build_steps`: names, order, due rules and needs;
  - two wiring tests through `tick(now)`: cost forecast runs after agile in the same pass,
    and a restart at 18:20 after 18:05 successes runs nothing;
  - the backfill data-gate tests are kept, retargeted at the gate.
- **Deleted, with each rule mapped to its replacement test and shown to the user first:**
  - `test_refresh_scheduling.py` and `test_hourly_heating_chain.py`
  - the `run_initial_heating_model_sync` and `ready_for_first_fit` tests in `test_heating_job.py`
  - the `retry_with_exponential_backoff` tests, if any
- **Prior art:**
  - `test_hourly_heating_chain.py` (chain order and skipped rows)
  - `test_refresh_scheduling.py` (job_run assertions on the test DB)
  - `test_room_forecast_day_ahead_at_midnight.py` (fixed instants around midnight)
  - common's `test_local_day.py` (clock-change instants)
- Good tests check external behaviour: which steps ran, in what order, and what `job_run`
  says. They do not inspect the Worker's thread.

## Out of Scope

- hive-app's timers and its copied helpers. That is architecture step 7.
- The Outage Alert (step 6).
- `cost_forecast.py` internals, which get a separate pass.
- Any schema, table, config key or dashboard change.
- Running the room forecast more often than hourly. That is possible later at no cost, but
  not now.
- Capping retries or an alert on repeated skipped Ticks.
- #859 (the spring-change zero-length slot).

## Further Notes

- **Post-deploy check:**
  - After deploy, hourly jobs show `ran_at` at about hh:05 in `job_run`.
  - A restart between ticks writes no new rows until the next Due Time.
  - The 04:05 daily chain runs once.
  - The midnight `day_ahead_forecast` still lands between 00:05 and 01:00.
  - `docker logs octopus-app | grep "skipped: worker"` stays empty.
- **Deploy.** It changes `common`, so both images rebuild. Only octopus-app's behaviour
  changes. hive-app's only change is `record_job_run`'s optional argument.
- **Repo is public.** Tests use made-up schedules and times, never the real Hive schedule.
