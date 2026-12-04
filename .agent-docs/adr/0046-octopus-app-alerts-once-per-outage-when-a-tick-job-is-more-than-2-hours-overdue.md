---
status: accepted
---

# octopus-app alerts once per outage when a Tick job is more than 2 hours overdue

Since [ADR-0045](0045-one-tick-with-a-single-worker-drives-octopus-apps-jobs.md) a failing octopus-app job is retried at every Tick without a cap, and its dependants are recorded as `skipped`. Nothing tells anyone, so a dead API or a bad deploy leaves the dashboards quietly stale for days. octopus-app now sends an Outage Alert by ntfy when any Tick job is an Overdue Job: the Due Time it had 2 hours ago still has no success, so an hourly job failing since 10:00 alerts at 12:05. As with [ADR-0031](0031-hive-data-lost-alert-replaces-the-reauth-alert.md), we alert on the symptom, so any cause is covered: failures, skips, or a hung Worker that no longer runs anything. The check runs on the Tick loop at every Tick, not on the Worker, and reuses each Step's due rule, so "overdue" cannot drift from "due".

An outage is one open incident. Its first push lists every Overdue Job as failing, skipped or not run, with the latest error. Jobs that become Overdue later appear in the next reminder. Reminders come at least 3 hours after the last push, and only while a Step that reminds is Overdue. One recovered notice ends the outage. The Day-Ahead Forecast is due at 00:00 local and does not remind: a missed night cannot be redone before the next midnight. The shared quiet hours apply.

The 2 hours comes from the data: in the 14 days to 2026-12-04 octopus-app had 5 failures, and each one healed on the next retry, 10 minutes later.

## Considered Options

- **hive-app watches octopus-app's `job_run`.** It would also catch octopus-app stopped or crash-looping. The owner chose to keep the check inside octopus-app, next to its Tick, and accept that blind spot.
- **One push per job.** One cause, such as the Octopus API failing, makes six or more jobs Overdue at once and would send six pushes and six recovered notices.
- **Count failures per job.** It misses skipped dependants and a hung Worker, which records no failures at all.
- **1 hour, or one missed Due Time.** One hour would page for a short API blip. "One missed Due Time" scales with the cadence, so the daily chain would alert a day late.

## Consequences

- The alert cannot fire while octopus-app itself is stopped, crash-looping, or has a dead Tick loop, nor while MariaDB is unreachable (the check reads `job_run`; the failure is logged).
- The outage state is in memory, so a restart in the middle of an outage may send one extra push.
- With no `ntfy:` section configured, octopus-app logs a warning and sends nothing.
- The ntfy client, quiet hours and the reminder interval move to `libs/common`. The reminder interval becomes 3 hours for every alert in both apps: this amends ADR-0031's hourly repeat, and Heating Unreachable gains a reminder it did not have.
- The Day-Ahead Forecast Step's due rule changes from every Tick to 00:00 local. After that night's success it is no longer called for the rest of the day.
- hive-app's weather jobs join at architecture step 7, on a hive-app Tick that reuses `Tick.overdue` and the Outage Alert ([ADR-0047](0047-hive-app-runs-only-its-weather-jobs-on-a-tick.md)).
