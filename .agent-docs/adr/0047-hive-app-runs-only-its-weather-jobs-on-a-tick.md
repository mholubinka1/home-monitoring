---
status: accepted
---

# hive-app runs only its weather jobs on a Tick

hive-app's hourly weather jobs (`weather_observation_refresh`, `weather_forecast_refresh`) and its weather history backfill move onto a hive-app Tick ([ADR-0045](0045-one-tick-with-a-single-worker-drives-octopus-apps-jobs.md)) with the Outage Alert ([ADR-0046](0046-octopus-app-alerts-once-per-outage-when-a-tick-job-is-more-than-2-hours-overdue.md)), so stale weather is pushed under hive-app's name. Weather was the one part of hive-app that nothing watched, and it feeds the Room Forecast and the Heating Model. Everything else stays on hive-app's own fast timers: the 2-minute heating poll, the 60-second presence check, Comfort Schedule writes and the four watchdogs. Those loops are too fast for a 10-minute Tick, no hive-app job depends on another, so the Tick's fixed order gains nothing, and they are already watched by their own alerts (Hive data lost, presence lost, Heating Unreachable). hive-app therefore has two schedulers on purpose: the Tick runs on its own thread, and the main thread keeps the schedule-library loop.

The backfill becomes an every-Tick Step with its own data gate. It does nothing once stored history reaches the start date, and a failed run retries at the next Tick instead of waiting for a restart. Like every every-Tick Step, it is never Overdue, so it never pushes.

## Considered Options

- **Every hive-app job on a faster Tick (for example every minute).** One model for both apps, with the schedule library and the backoff decorator gone. Rejected: the biggest change, it puts the heating poll, Comfort Schedule writes and the watchdogs on one Worker, so a slow Hive call would hold up the watchdogs, and it buys no ordering that hive-app needs.
- **Drop step 7.** Weather failed 5 times in the 14 days to 2026-12-04 and every failure healed. Rejected because a silent weather outage would leave the forecasts stale with no warning.
- **An Outage Alert with no Tick.** Check the weather jobs' `job_run` rows for Overdue from the existing loop. Rejected: Overdue is defined by a Step's due rule, which lives on the Tick.

## Consequences

- The weather jobs run hourly at :05, the same minute as octopus-app's hourly chain, so octopus-app's room forecast may read the previous hour's weather forecast, as it already could.
- A failing weather job retries every 10 minutes with no cap, replacing hive-app's 5 backoff attempts per run.
- The backfill shares the one Worker and runs after the hourly refreshes. A long backfill (after a wiped table, or a slow archive) holds the Worker, so later Ticks are skipped with a warning and the next hourly refreshes wait for it to finish; they become Overdue only if it runs past 2 hours.
- Moving the heating poll onto the Tick later would need its own decision: its 2-minute rhythm and the Hive data lost alert are why it stayed off.
