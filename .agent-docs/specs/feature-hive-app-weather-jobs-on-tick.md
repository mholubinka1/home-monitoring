# hive-app's weather jobs on a Tick, with the Outage Alert

## Problem Statement

hive-app fetches weather observations and the weather forecast from Open-Meteo every hour. The Room Forecast and the Heating Model both read that weather. Nothing watches it: if Open-Meteo changes, the network drops or a deploy breaks the job, the weather tables stop updating and the forecasts go quietly stale, with no push. Failures are rare (2 observation and 3 forecast failures in the 14 days to 2026-12-04, each healed within the hour), which is exactly why a long outage would go unnoticed.

The weather history backfill runs only at startup. If it fails, or no weather location is cached yet, the history stays incomplete until someone restarts hive-app.

hive-app's other jobs are already watched: the heating poll by Hive Data Lost, presence by Presence Signal Lost, and the boiler link by Heating Unreachable.

## Solution

hive-app's weather jobs move onto a hive-app Tick, the same clock octopus-app uses ([ADR-0045](../adr/0045-one-tick-with-a-single-worker-drives-octopus-apps-jobs.md)), and gain the Outage Alert ([ADR-0046](../adr/0046-octopus-app-alerts-once-per-outage-when-a-tick-job-is-more-than-2-hours-overdue.md)):

- The observation and forecast refreshes run hourly at the first Tick after each hour, at :05. A failure is retried at the next Tick, 10 minutes later, with no cap.
- When either is an Overdue Job (its Due Time from 2 hours ago still has no success), a push titled "hive-app: jobs overdue" goes to the same ntfy topic. An observation refresh failing since 10:00 is pushed at 12:05. A reminder follows every 3 hours, and a recovered notice with the outage length when both are on time again. Nothing is sent in quiet hours. The rules are octopus-app's, unchanged.
- The weather history backfill is checked at every Tick. It does nothing once the stored history reaches the history start date. Otherwise it runs, and a failure is retried at the next Tick. It starts by itself once a weather location is first cached. It never sends a push.

Nothing else in hive-app changes: the 2-minute heating poll, presence, Comfort Schedule writes and the four watchdogs keep their own timers and alerts ([ADR-0047](../adr/0047-hive-app-runs-only-its-weather-jobs-on-a-tick.md)).

## User Stories

1. As the household, I want a push when hive-app's weather observations or forecast have had no success for more than 2 hours past their Due Time, so that stale weather doesn't quietly spoil the Room Forecast and Heating Model.
2. As the household, I want the weather push to name hive-app and follow the same open, reminder and recovered rules as octopus-app's, so that every Outage Alert reads and behaves the same.
3. As the household, I want no weather push during quiet hours, with anything held sent at the first Tick after they end, so that a night-time blip doesn't wake anyone.
4. As the operator, I want the weather refreshes to run hourly at :05 and retry 10 minutes after a failure, so that a short outage heals quickly without hive-app's own backoff threads.
5. As the operator, I want the weather history backfill retried at later Ticks after a failure, so that a broken backfill heals without a restart.
6. As the operator, I want the backfill to start by itself once a weather location is cached, so that a fresh install fills its history without a restart.
7. As the operator, I want the backfill to do nothing once history reaches the start date, so that the Tick doesn't call the Open-Meteo archive needlessly.
8. As the operator, I want the heating poll, presence, Comfort Schedule writes and the four watchdogs left exactly as they are, so that this change cannot disturb the heating control.
9. As the operator, I want a warning logged and no push when hive-app has no ntfy topic, as octopus-app does, so that a missing config is visible in the logs.
10. As the maintainer, I want one shared function that builds a Tick with its Outage Alert, used by both apps, so that the alert wiring has one place to change.

## Implementation Decisions

- **common.outage_alert** gains `build_tick(app_name, steps, store, clock, ntfy, logger=None)`, moved from octopus_app.main. With an `NtfySettings` whose `topic_url` is set, it returns a Tick whose `on_tick` hook is `OutageAlert(app_name, NtfyClient(topic_url), quiet_hours).check`. With no ntfy, or an empty topic, it logs the WARNING "ntfy is not configured; `<app_name>` will not send an Outage Alert." and returns a plain Tick.
- **octopus_app.main** calls the shared `build_tick("octopus-app", ...)` and drops its own copy. Its behaviour is unchanged.
- **common.tick** is unchanged. hive-app uses `Step`, `hourly`, `every_tick`, `NOTHING_TO_DO`, `Tick.run_forever` and `Tick.overdue` as they are.
- **hive_app.main**:
  - New `weather_steps(weather, mariadb, clock) -> list[Step]`, in this order:
    1. `Step(WEATHER_OBSERVATION_REFRESH_JOB, hourly(), weather.refresh)`
    2. `Step(WEATHER_FORECAST_REFRESH_JOB, hourly(), weather.refresh_forecast)`
    3. `Step(WEATHER_HISTORY_BACKFILL_JOB, every_tick(), backfill)`. Here `backfill` applies today's startup gate (a cached location, and the oldest stored observation for that location at or before `history_start()`). It returns `NOTHING_TO_DO` when there is no cached location or history is complete, and otherwise runs `backfill_and_log(mariadb, clock)`. A failure in the gate's own reads is raised again as a `BackfillError` worded only by `describe_error` (its type, no SQL or values), `from None` so the Tick's logged traceback carries no raw cause, as `backfill_and_log` already does. So the Tick records a failure and retries, while coordinates stay out of `job_run`, the logs and any push. The backfill's own errors are already `BackfillError`s worded this way.
  - `main()` builds `build_tick("hive-app", weather_steps(...), mariadb, clock, settings.ntfy)` and starts `tick.run_forever(time.sleep)` on a daemon thread before entering the existing schedule-library loop.
  - Removed: `register_weather_observation_refresh_job`, `register_weather_forecast_refresh_job`, `register_weather_jobs`, `run_weather_backfill_at_startup`, and their interval constants. The heating poll keeps `_run_with_backoff_in_background` and `retry_with_exponential_backoff`.
- **hive_app.weather_backfill** wording: messages that say the gap is retried "at the next start" or "until the next restart" now say "at the next Tick". Behaviour is unchanged: newest chunk first, 3 attempts per chunk.
- **job_run**: job names and statuses are unchanged (`success`, `failure`; a Step returning `NOTHING_TO_DO` writes no row), so history from before the change carries over.
- **Schema and config**: no change. hive-app's `ntfy:` section is already read by its watchdogs. The `schedule` dependency stays.
- **Timing**: weather runs at hh:05, the same minute as octopus-app's hourly chain. octopus-app's room forecast at hh:06 may read the previous hour's weather forecast, as it already can.
- **Docs**: the README's notification table gains the hive-app Outage Alert, and the hive-app config template's ntfy comment names it. ADR-0047 and the glossary (Tick, Overdue Job, Outage Alert) are already written.

## Testing Decisions

- Test external behaviour at the highest seam: a real Tick at chosen instants, against `job_run` in the test database, with Open-Meteo and ntfy captured by `responses`. Assert on pushes (titles and bodies), `job_run` rows and Open-Meteo calls, never on Tick internals.
- **Seam 1, hive-app's weather Steps on a real Tick:** `build_tick("hive-app", weather_steps(...), mariadb, clock, ntfy)`. This covers:
  - hourly :05 runs and the 10-minute retry
  - the "hive-app: jobs overdue" push, reminder and recovered notice
  - the backfill gate: no location, complete history, history from another location, incomplete history
  - backfill retries at the next Tick, and a backfill that starts once a location appears
  - no row when there is nothing to do
  - The existing weather scheduling tests and startup-backfill tests (60-minute interval, backoff, "next start") are rewritten onto this seam. Their redaction and logging assertions are kept.
- **Seam 2, the shared `build_tick`:** octopus-app's `test_octopus_outage_alert_wiring.py` cases move to libs/common and run for each app name: a configured topic receives "`<app>`: jobs overdue", and no ntfy or an empty topic logs the warning and sends nothing. octopus-app keeps only its settings-parsing tests.
- **Seam 3, hive-app startup:** one test that `main()` wiring starts the Tick's `run_forever` on a daemon thread, while the schedule-library loop still registers the heating poll, presence and watchdogs.
- Prior art: `libs/common/tests/test_outage_alert.py` (real Tick plus SQLite job_run plus `responses`), `apps/octopus-app/tests/test_octopus_tick_steps.py`, `apps/hive-app/tests/test_weather_backfill_at_startup.py` (archive payloads, redaction).
- Tests run locally on SQLite: `uv run pytest libs/common/tests apps/octopus-app/tests apps/hive-app/tests -q`.

## Out of Scope

- Moving the heating poll, presence, Comfort Schedule writes or the watchdogs onto the Tick ([ADR-0047](../adr/0047-hive-app-runs-only-its-weather-jobs-on-a-tick.md)).
- Alerting on the heating poll through the Outage Alert: Hive Data Lost covers it.
- Changing the Tick's minute (a stagger for hive-app) or any `common.tick` behaviour.
- Removing the `schedule` dependency or `retry_with_exponential_backoff`.
- An alert for the weather backfill: it is every-Tick, so never Overdue.

## Further Notes

- Architecture step 7, the last of the order agreed on 2026-12-02.
- A failing backfill makes at most about 9 archive calls per Tick (3 chunks, 3 attempts each), within Open-Meteo's free limits.
- hive-app's Outage Alert state is in memory and separate from octopus-app's, so each app sends its own pushes.
