# Outage Alert for octopus-app's overdue Tick jobs

## Problem Statement

Since the Tick ([ADR-0045](../adr/0045-one-tick-with-a-single-worker-drives-octopus-apps-jobs.md)), a failing octopus-app job is retried at every Tick without a cap, and the jobs that need it are recorded as `skipped`. Nothing tells the household. When the Octopus API changes, a deploy breaks a job, or the Worker hangs, the dashboards go quietly stale for days until someone happens to notice. Failures are rare (5 in the 14 days to 2026-12-04, each healed by the next retry), which is exactly why a silent long outage would go unnoticed.

Separately, hive-app's alerts repeat every hour while an outage lasts, which the household finds too often. Heating Unreachable doesn't repeat at all.

## Solution

octopus-app sends an **Outage Alert** by ntfy when any of its Tick jobs is an **Overdue Job**: the Due Time it had 2 hours ago still has no success. For example, an hourly job failing since its 10:00 Due Time is Overdue at the 12:05 Tick, and the 04:00 daily chain at 06:05. One outage is one incident:

- one push when it opens, listing every Overdue Job as failing, skipped or not run, with the latest error
- a reminder at least 3 hours after the last push, listing the jobs Overdue at that moment, including any that joined since
- one recovered notice, with the outage length, once no job is Overdue

Nothing is sent during the shared quiet hours (22:00 to 08:00 local by default). What is held goes out at the first Tick after they end. An outage that opens and heals inside quiet hours sends nothing.

The Day-Ahead Forecast becomes due at 00:00 local. A missed night sends the push, and later the recovered notice, but it never triggers a reminder on its own, because nothing can redo it before the next midnight.

Every alert in both apps now repeats every 3 hours: Hive Data Lost, Presence Signal Lost, the Outage Alert, and Heating Unreachable, which gains a reminder it did not have before.

## User Stories

1. As the household, I want a push when an octopus-app job has had no success for more than 2 hours past its Due Time, so that a dead API or a broken deploy doesn't leave the dashboards stale for days.
2. As the household, I want one push per outage that lists every Overdue Job, so that one cause breaking six jobs sends one message, not six.
3. As the household, I want each listed job marked as failing, skipped or not run, with its latest error, so that I can tell the cause from its knock-on effects without opening the logs.
4. As the household, I want jobs that go Overdue during an open outage to appear in the next reminder, so that the reminder reflects the current state without sending extra pushes.
5. As the household, I want a reminder every 3 hours while the outage lasts, so that I don't forget it, without the hourly nagging.
6. As the household, I want one recovered notice with the outage length when nothing is Overdue any more, so that I know it healed and for how long the data was missing.
7. As the household, I want nothing sent between 22:00 and 08:00, with held messages sent when that window ends and nothing at all for an outage that opens and heals inside it, so that alerts don't wake anyone.
8. As the household, I want a missed Day-Ahead Forecast pushed once and never reminded on its own, so that I hear about it without being nagged all day over something that can't be fixed before midnight.
9. As the household, I want a hung Worker to show up as an outage, with its jobs marked as not run, so that octopus-app silently doing nothing is caught too.
10. As the household, I want a failed push retried at the next Tick, so that a brief ntfy or network failure doesn't lose the alert.
11. As the household, I want Hive Data Lost and Presence Signal Lost to repeat every 3 hours instead of every hour, so that the apps have one reminder rule.
12. As the household, I want Heating Unreachable to repeat every 3 hours while it lasts, so that a long spell of Hive offline or OFF isn't announced once and then forgotten.
13. As the operator, I want octopus-app's ntfy settings optional, with a warning logged and no alert when they are missing, so that an install without ntfy still runs.
14. As the operator, I want hive-app's existing `ntfy:` YAML to keep working unchanged, so that moving the shared code needs no config edit on the Pi.

## Implementation Decisions

- **Overdue rule, in the shared Tick module (`common.tick`).**
  - `Step` gains `remind: bool = True`.
  - A new `Tick.overdue(now)` returns the Overdue Jobs at `now`, using each Step's own due rule: its Due Time as at `now - OVERDUE_AFTER` (2 hours, a constant) has no success at or after it in `latest_successes`. That Due Time is the one reported, and the earliest of them is when the outage began.
  - Each Overdue Job carries its name, its Due Time, its `remind` flag, and the status of its latest `job_run` row since the Due Time (`failure`, `skipped`, or `not run` when there is none, as with a hung Worker), plus that row's error, for a failure.
  - Steps with no Due Time (`every_tick()`) are never Overdue.
- **The `on_tick` hook.**
  - `Tick` takes an optional `on_tick: Callable[[datetime, list[OverdueJob]], None]`. At the start of every `tick(now)`, before the busy check, the Tick works out `overdue(now)` and calls it with the result, so it still runs while the Worker hangs. Without a hook the Tick does no extra reads.
  - An exception from it is logged and never stops the Tick.
- **Shared store read.**
  - `MariaDBClientBase` gains a read of the latest `job_run` row (status, error) for one job since a given instant.
  - It is called only for Overdue Jobs (at most 13, and only during an outage), as an indexed lookup.
- **Outage Alert, a new shared module (`common.outage_alert`).**
  - `OutageAlert(app_name, client, quiet_hours)`, where `client` is the shared ntfy client, holds the outage state in memory, like [ADR-0031](../adr/0031-hive-data-lost-alert-replaces-the-reauth-alert.md).
  - Its `check(now, overdue)` is octopus-app's `on_tick`. It runs at every Tick, quiet hours included, so its state always follows the data, and only the sends are held back:
    - **No outage open, Overdue Jobs present:** the outage opens, and `began` is the earliest of their Due Times. The open push is sent at once, or at the first check after quiet hours if it is still open by then.
    - **Outage open and pushed:** a reminder is sent when at least `REMIND_EVERY` (3 h) has passed since the last push, at least one Overdue Job has `remind` set, and it is not quiet. It lists the jobs Overdue at that moment.
    - **Outage open, nothing Overdue:** the outage ends at this check's `now`. If the open push was sent, a recovered notice with the length `ended - began` goes out now, or at the first check after quiet hours. If the open push was never sent (opened and healed inside quiet hours), nothing is sent.
    - **A new outage while a recovered notice is still held:** the new outage is tracked from its own Due Time at once, but nothing about it is sent until the held notice has gone out, so it is reported as new and its length is true.
    - **A failed POST:** it is logged, the state is not advanced, and the next check retries it.
  - Push wording:
    - Titles: `<app>: jobs overdue`, `<app>: jobs still overdue`, `<app>: jobs recovered`.
    - The body lists each job as `name: failing (error)`, `name: skipped` or `name: not run`, with any http(s) URL in the error, and the path after "url:" in a connection error, replaced by `<url>` and each error then cut to 200 characters. Octopus request URLs carry meter identifiers (MPAN, MPRN, serial), and the topic is readable by anyone with its GUID; the full error stays in `job_run`. A failure with no message is listed as `name: failing`.
    - The recovered body uses `describe_duration`.
    - Open and reminder pushes are high priority with the `warning` tag. The recovered notice has default priority and the `white_check_mark` tag.
- **Shared ntfy code (`common.ntfy`), moved from hive-app:**
  - the ntfy POST (plain-text body, ASCII headers, 10 s timeout) as a small client
  - `describe_duration`
  - `QuietHours` and its quoted-"HH:MM" validation
  - `NtfySettings` (topic_url, quiet_hours)
  - `is_quiet`
  - `REMIND_EVERY = 3 hours`

  `libs/common` gains a `requests` dependency. hive-app keeps its message wording in `NtfyDataNotifier`, built on the shared client. hive-app's config keeps its `ntfy:` section unchanged and imports the shared models.
- **hive-app watchdogs.**
  - Hive Data Lost and Presence Signal Lost use the shared `REMIND_EVERY`, so they now repeat every 3 hours. Their "still lost" wording is unchanged.
  - Heating Unreachable sends a reminder ("still unreachable") every 3 hours while its spell lasts, then its reachable notice as now.
- **octopus-app.**
  - Settings gain an optional `ntfy:` section using the shared `NtfySettings`, and `config.yml.template` documents it. When it is missing, startup logs a warning that no Outage Alert will be sent, and the Tick gets no `on_tick`.
  - The Day-Ahead Forecast Step's due rule changes from `every_tick()` to `daily_at(00:00)` local, with `remind=False`. Its run is unchanged. Startup's one Day-Ahead Forecast check uses `submit`, which ignores the due rule, so [ADR-0044](../adr/0044-the-day-ahead-forecast-is-calculated-at-midnight-under-the-programmed-schedule.md) still holds.
- **No schema change.**
- **Decision record:** [ADR-0046](../adr/0046-octopus-app-alerts-once-per-outage-when-a-tick-job-is-more-than-2-hours-overdue.md).

## Testing Decisions

- Tests check behaviour that can be seen from outside: the ntfy pushes sent (by `responses`) and the Steps that run. They never inspect the alert's private state.
- **Main seam, in `libs/common`:**
  - Setup:
    - a real `Tick` driven at chosen instants by a fake clock
    - `job_run` seeded in the SQLite test database
    - an `OutageAlert` whose `check` is the Tick's `on_tick`
    - ntfy captured by `responses`
  - Covers:
    - no push before 2 hours, then the open push at the first Tick after
    - failing, skipped and not run marked in the list, with the error truncated
    - a job that joins appears only in the next reminder
    - a reminder at 3 hours
    - a Day-Ahead-only outage that never reminds
    - quiet hours holding the open push and the recovered notice, and dropping an outage that opened and healed inside them
    - the recovered length
    - a failed POST retried at the next Tick
    - a hung Worker
    - a failing `on_tick` that doesn't stop the Tick
    - a Due Time on each clock change
  - Prior art: `libs/common/tests/test_tick.py` and `apps/hive-app/tests/test_hive_data_watchdog.py`.
- **hive-app seam:** the existing watchdog tests (`check(now)` plus `responses`), changed so reminders fall due at 3 hours, with a new reminder test for Heating Unreachable. The notifier and config tests follow the moved code.
- **octopus-app seam:** the `build_steps` tests (`test_octopus_tick_steps.py`) cover the Day-Ahead Forecast running from 00:00 local and its `remind=False`. The config tests cover the optional `ntfy:` section.
- No real network and no real clock. Tests run on SQLite locally, and CI also runs MariaDB.

## Out of Scope

- hive-app's own jobs (weather, the Comfort Schedule writer). They join at architecture step 7, the hive-app Tick.
- Alerting when octopus-app itself is stopped, crash-looping or has a dead Tick loop. This is accepted in ADR-0046.
- Any change to Tick retries or to the order of jobs.
- Persisting the outage state across restarts. A restart mid-outage may send one extra push.
- Dashboard changes.

## Further Notes

- The 2 hours comes from 14 days of `job_run`: every octopus-app failure healed on the next retry, 10 minutes later.
- The repo is public: tests and docs use made-up topic URLs and no real schedule.
