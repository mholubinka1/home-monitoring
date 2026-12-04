> Work complete — PR ready to merge.

# Issues: feature-hive-app-weather-jobs-on-tick

## Move build_tick into common.outage_alert

**GitHub issue**: #892

**Blocked by**: None

**User stories**: 9, 10

### What to build

A prefactor with no change in behaviour. octopus-app's `build_tick` moves into `common.outage_alert` as `build_tick(app_name, steps, store, clock, ntfy, logger=None)`. With a topic it attaches `OutageAlert(app_name, ...)` as the Tick's `on_tick` hook. Without ntfy, or with an empty topic, it logs that the app will not send an Outage Alert. octopus-app calls it with "octopus-app". Its wiring tests move to libs/common and run for each app name.

### Acceptance criteria

- [x] Given an app name and ntfy with a topic, when a job is Overdue at 12:05, then one push titled '<app>: jobs overdue' goes to the topic (run for octopus-app and hive-app).
- [x] Given no ntfy, or an empty topic, when the Tick is built, then the warning 'ntfy is not configured; <app> will not send an Outage Alert.' is logged and nothing is pushed.
- [x] Given octopus-app, when it starts, then its Tick is built through the shared build_tick and its jobs and pushes are unchanged.

---

## hive-app's weather refreshes run on a Tick with the Outage Alert

**GitHub issue**: #893

**Blocked by**: #892

**User stories**: 1, 2, 3, 4, 8, 9

### What to build

A new `weather_steps(weather, mariadb, clock)` in hive_app.main returns the observation and forecast refreshes as hourly Steps (the backfill Step joins in the next slice). `main()` builds `build_tick("hive-app", ...)` with `settings.ntfy` and starts `run_forever` on a daemon thread before the schedule-library loop. The schedule-library weather registrations and their interval constants go. The heating poll, presence, Comfort Schedule writes and watchdogs stay on the schedule loop. The README's notification table and the hive-app config template's ntfy comment name the hive-app Outage Alert.

### Acceptance criteria

- [x] Given observations last succeeded at 09:05, when Ticks run at 10:05, 11:05 and 12:05, then each refresh runs once an hour at :05, and no Tick in between calls Open-Meteo.
- [x] Given the observation refresh failing at 10:05, when the 10:15 Tick runs, then it is retried, and a success then records one success row.
- [x] Given the observation refresh failing since its 10:00 Due Time, when the 12:05 Tick runs, then one push titled 'hive-app: jobs overdue' lists `weather_observation_refresh: failing (…)`; a reminder follows at 15:05 if it is still failing, and a recovered notice once it succeeds.
- [x] Given the forecast refresh failing since 21:00 with quiet hours 22:00–08:00, when Ticks run overnight, then nothing is pushed before 08:05.
- [x] Given hive-app starting, when main runs, then the Tick's run_forever starts on a daemon thread, and the heating poll, presence and watchdog jobs are still registered on the schedule loop.

---

## The weather history backfill runs at every Tick until history is complete

**GitHub issue**: #894

**Blocked by**: #893

**User stories**: 5, 6, 7

### What to build

`weather_steps` gains a third Step, `weather_history_backfill`, due at every Tick. It applies today's startup gate (a cached location, and stored history for that location reaching `history_start()`), returns `NOTHING_TO_DO` when there is no location or history is complete, and otherwise runs `backfill_and_log`. A failure in the gate's reads is raised again as a `BackfillError` worded by `describe_error`, from None. `run_weather_backfill_at_startup` goes, and the backfill's "next start" wording becomes "next Tick".

### Acceptance criteria

- [x] Given stored history reaching the start date, when a Tick runs, then the backfill makes no archive call and writes no job_run row.
- [x] Given no cached location, when a Tick runs, then nothing is fetched; and when a location is cached before the next Tick, then that Tick backfills and records success.
- [x] Given a backfill that fails at 10:05, when the 10:15 Tick runs, then it runs again, and the failure row holds no coordinates.
- [x] Given history stored only under another location, when a Tick runs, then the backfill runs for the current one.
- [x] Given a database error while checking stored history, when a Tick runs, then a failure is recorded with no SQL or coordinates in job_run or the logs, and the next Tick checks again.
