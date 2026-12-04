---
status: accepted
---

# One Tick with a single worker drives octopus-app's jobs; a failed job is retried on the next tick

octopus-app had eight `schedule` timers, each starting its own thread with 1/2/4/8-minute sleeping retries ([ADR-0007](0007-background-worker-threads-for-retry-backoff.md)). The order between jobs was written only in comments, so cost_forecast could read the previous hour's agile_forecast. Every restart also moved the hourly runs: after a restart at 18:20 they ran at about :20 instead of :05. Retries rarely mattered: there were 5 failures in 329 hourly cycles over the 14 days to 2026-12-03.

So one Tick, at :05, :15, :25 and so on each hour, now decides what runs. Each job has a Due Time rule: hourly, every `refresh_interval_hours`, or 04:00 local. A job is due at the first Tick at or after its latest Due Time unless `job_run` holds a success since then. The Tick hands the ordered list of due jobs to one worker thread, which runs them top to bottom. A job whose hard dependency has not succeeded since its own Due Time records `skipped` and stays due. A failed job is simply due again at the next Tick. When the worker is still busy, that Tick is skipped and logged as a WARNING. ADR-0007's reason still holds, because the loop never blocks on a job.

## Considered Options

- **Short jobs inline in the Tick, long ones on the worker.** This was the architecture review's version. Nothing is long on the Pi (the heating chain takes ~7 s, pricing ~40 s, the daily chain ~1 min), and a dependent of a worker job would have waited a whole Tick.
- **Remember successes in memory.** A restart would forget them and run everything again at the first Tick, including the daily chain. Reading `job_run` costs one indexed lookup per job per Tick.
- **Cap the retries for each Due Time.** It is gentler on a dead API, but it needs a failure count. At most six attempts an hour is acceptable, and recovery comes within 10 minutes of an outage ending.
- **Fix only the agile → cost order and pin the hourly jobs with `.at(":05")`.** Less code, but the order would stay spread across `main.py`.

## Consequences

- Supersedes ADR-0007 for octopus-app. hive-app runs only its weather jobs on a Tick and keeps its own timers for the rest ([ADR-0047](0047-hive-app-runs-only-its-weather-jobs-on-a-tick.md)).
- `consumption_refresh` and the daily `consumption_backfill` can no longer overlap, so the cursor race that [ADR-0011](0011-periodic-consumption-backfill-full-window-reuse.md) accepted is gone.
- `job_run` gets one `failure` row per attempt and one `skipped` row per dependent per Tick during an outage.
- Startup keeps only the Startup Backfill, one Day-Ahead Forecast check (so a restart late in the 00:00–01:00 window still calculates that night's forecast, as [ADR-0044](0044-the-day-ahead-forecast-is-calculated-at-midnight-under-the-programmed-schedule.md) needs) and the yearly-comparison backfill. The other startup syncs are gone, because the first Tick catches up whatever is due.
