# Day-Ahead Forecast calculated at midnight under the programmed schedule

## Problem Statement

The "Daily Cost: Schedules vs Actual" panel is meant to show the household what each day's heating was expected to cost when the day began, next to what it really cost, so they can understand the difference. Today the two estimated lines are whatever the last hourly forecast run before midnight left behind. That run lands anywhere from early evening to just before midnight (18:13 to 23:57 so far). It also carries the thermostat's state at that moment: if an Away Override or OFF is in force, the Current Schedule estimate forecasts the whole next day at that hold and shows £0. This happened on 21 November, 1 December and 2 December. On 1 December the heating actually cost £0.94. So the estimate reflects what the heating happened to be doing late the night before, not what the programmed schedule was expected to cost.

## Solution

Each local day's Day-Ahead Forecast is calculated as at that day's midnight, from the room as it was at midnight. Current Schedule (estimated) always follows the Hive schedule as programmed, whatever hold or OFF is in force. Comfort Schedule (estimated) follows the Comfort Plan as before. If the midnight calculation cannot run, it is retried until 01:00. After that, the last forecast made before midnight stands in, and it also follows the programmed schedule. The panel now stamps each day's points at local midnight and shows today's estimates from midnight. Actual still appears only for completed days. Days stored before the change are left as they are ([ADR-0044](../adr/0044-the-day-ahead-forecast-is-calculated-at-midnight-under-the-programmed-schedule.md)).

## User Stories

1. As the household, I want each day's estimated cost calculated at that day's local midnight from the room as it then was, so that the estimate is what the day was expected to cost when it began.
2. As the household, I want the Current Schedule estimate to follow the Hive schedule as programmed even when an Away Override, a hand-set MANUAL target or OFF is in force at midnight, so that an evening hold never turns a day's estimate into £0.
3. As the household, I want the live Room Forecast to keep honouring a hold, so that the "rest of today" view still shows what the thermostat will really do.
4. As the household, I want the midnight calculation retried until 01:00 when it cannot run (stale reading, Pi or app down, weather gap), still forecasting from midnight, so that a brief outage does not cost the day its estimate.
5. As the household, I want the last forecast made before midnight to stand in when no midnight calculation succeeds by 01:00, so that a day still has an estimate rather than a gap.
6. As the household, I want that fallback forecast also to follow the programmed schedule, so that the fallback never brings the hold back in.
7. As the household, I want a calculation finished at midnight never to be replaced by an hourly run that started before midnight and finished after it, so that the midnight figure is the one kept.
8. As the household, I want today's estimated points shown from midnight, so that I can see what today is expected to cost while it happens.
9. As the household, I want each day's points stamped at that day's local midnight, so that today's point is on the panel's 31-day axis all day.
10. As the household, I want Actual shown only for completed days, so that a day in progress never looks cheap.
11. As the household, I want the estimates stored before this change left as they are, and the panel description to say from which day the estimates are calculated at midnight, so that I know which points follow the old rule.
12. As the household, I want both estimated lines kept, so that they split apart visibly if the Comfort Schedule is ever off or fails to write.
13. As a maintainer, I want the midnight check to be cheap on the Pi outside 00:00 to 01:00 and to record a job run only when it actually attempts a calculation, so that it adds no load and no noise to the run history.

## Implementation Decisions

**Room forecast job (octopus-app `room_forecast_job`).**

- A new public method calculates the Day-Ahead Forecast as at midnight. It takes the current time and returns whether it attempted a calculation. It does nothing and returns false outside 00:00 to 01:00 local time. It also does nothing when every scenario already has that day's rows calculated at or after that day's midnight. Otherwise it attempts each scenario that still lacks them.
- An attempt forecasts from the newest thermostat reading at or before that day's midnight. A reading more than 30 minutes before midnight counts as stale, as in the hourly run, and that attempt stores nothing for the day. The attempt reads the stored thermal model, weather forecast, schedule, comfort days, gas unit rates and the boiler kW learned from the 28 days before midnight, and it uses midnight as its "now". The forecast runs to the end of that local day. Only the rows in [that day's midnight, the next midnight) are stored, as `kind = 'day_ahead'` rows, and only when they cover every minute of the day (1,380, 1,440 or 1,500 across clock changes). Each row's `computed_at` is the real time of the attempt, which is always at or after that midnight. The attempt writes no live rows and no slots. An attempt that leaves any scenario without its midnight rows (stale reading, weather gap, unreadable schedule, no comfort temperature) raises an error naming those scenarios after storing what it could, so the job records a failure and the next tick retries.
- The current scenario of every Day-Ahead Forecast, both at midnight and from the hourly fallback, follows the Hive schedule as programmed. A held target (OFF, or MANUAL without a boost) is ignored. In an hourly run with a hold in force, this means a second current-scenario forecast, used only for tomorrow's day-ahead rows. The live current rows keep honouring the hold, as now. A missing or unreadable schedule stores no current day-ahead rows, as now.
- The plan scenario of the midnight calculation follows the Comfort Plan with the same comfort-temperature rules the hourly run uses, with midnight as "today". No comfort temperature means no plan rows for that day, so that scenario keeps its fallback.
- The hourly run keeps writing tomorrow's day-ahead rows until midnight as the fallback. It never replaces a day's stored day-ahead rows of a scenario whose `computed_at` is at or after that day's midnight. This guards a run that starts before midnight and finishes after it.
- Days stored before this change are not touched. Day-ahead rows are not backfilled.

**MariaDB client (octopus-app `mysql.client`).** The newest-thermostat-reading read gains an optional "at or before" instant (naive UTC), defaulting to no bound so existing callers are unchanged. A small read returns the newest `computed_at` of a scenario's day-ahead rows in a [start, end) range, or none. No schema change: `room_forecast_interval` already carries `kind`, `scenario`, `starts_at`, `ends_at` and `computed_at`.

**Scheduler (octopus-app `main`).** A new job, `day_ahead_forecast`, runs every 10 minutes in a background worker (skipped while the previous one is still running) and calls the new method with the current time. It records a job run, success or failure with the error, only when the method attempted a calculation. A tick outside the window, or on an already-calculated day, records nothing. Its retry is the next tick: up to six ticks fall between 00:00 and 01:00, and a restart during that hour is covered. It does not use the retry-with-backoff decorator. It is independent of the hourly heating chain and reads only the rows that chain has already stored.

**Dashboard (`data/grafana/gas-heating-dashboard.json`, panel "Daily Cost: Schedules vs Actual").**

- The query window's upper bound moves from London midnight today to London midnight tomorrow, so today's estimates are included. The lower bound (London midnight 30 days ago) is unchanged.
- The `time` column becomes the day's London midnight in UTC: `CONVERT_TZ(CAST(day AS DATETIME), '${timezone}', 'UTC')` instead of noon. The oldest day's midnight is less than 31 days before now, so the 31-day relative time override is kept. The exception is the last hour of the day during the month after the October clock change, when that midnight was still on BST and the oldest point briefly drops off the axis; this is accepted as cosmetic.
- Actual needs no extra rule. The complete-day rule (priced minutes equal to the minutes in the day) already leaves out today's unfinished Actual.
- `insertNulls` stays at 26 hours: neighbouring midnights are 23 to 25 hours apart, and a missing day makes the gap 47 to 49.
- The description says each estimate is the Day-Ahead Forecast calculated at that day's midnight under the Hive schedule as programmed (a hold or OFF ignored) and the Comfort Plan. It says the last forecast before midnight stands in when midnight fails, that points sit at midnight, that today's estimates show from midnight while Actual shows only for completed days, and that days up to 2 December 2026 follow the old rule (frozen at the last evening run, which can carry a hold).

**Docs.** `data/grafana/mariadb/gas-heating-queries.md` updates the panel's section (SQL, window, midnight stamp, today's points, fallback, old days). `.agent-docs/context.md` already has the revised **Day-Ahead Forecast** definition. ADR-0044 records the decision and supersedes ADR-0035's freeze rule.

**Deploy.** octopus-app must be deployed (by Watchtower at 03:00 UTC or by hand) before the dashboard import. The first midnight calculation is the first local midnight after the deploy. The panel SQL is checked once, read-only, on a throwaway copy of the database, never on the live MariaDB (512 MB cap).

## Testing Decisions

Good tests drive the job through its public methods with an injected time against the SQLite test database. They assert on the stored `room_forecast_interval` rows, never on private helpers. Scheduling tests assert that a job is registered and records its outcome. Dashboard tests assert on the panel JSON and its SQL text, because the MariaDB SQL cannot run on SQLite.

Seams:

1. `RoomForecastJob` against the SQLite test database (extending `test_room_forecast_day_ahead.py`, with the fixtures in `room_forecast_fixtures.py`). Scenarios:
   - At 00:00 with a fresh reading just before midnight, both scenarios get day-ahead rows for every 10 minutes of the new day, with `computed_at` at or after midnight, and no live rows or slots change.
   - At midnight with MANUAL at the Away temperature (or OFF) in force, the current day-ahead rows follow the programmed schedule (heating demanded in the schedule's slot), not the hold.
   - An hourly run with a hold in force stores live current rows that follow the hold, and tomorrow's day-ahead current rows that follow the programmed schedule.
   - Outside 00:00 to 01:00 nothing is attempted, and the method returns false.
   - A day already calculated at midnight is not recalculated at 00:20, and the method returns false.
   - A reading more than 30 minutes before midnight stores nothing, so the fallback rows remain. A later tick with a newer reading at or before midnight succeeds.
   - A reading after midnight is never used. The forecast starts from the newest reading at or before midnight.
   - An hourly run that started before midnight never replaces rows calculated at or after that midnight. It still writes a day that has only fallback rows.
   - No comfort temperature leaves that day's plan fallback rows in place while current is calculated.
   - A weather gap that leaves part of the day uncovered stores nothing for that scenario.
2. `main` job registration (`test_refresh_scheduling.py` style): the `day_ahead_forecast` job is registered every 10 minutes. An attempt records a success or failure job run, and a non-attempt records none.
3. Dashboard JSON (`test_grafana_dashboards.py`, `test_grafana_queries_document.py`): the panel's SQL bounds run to London midnight tomorrow, the `time` column is the day's London midnight, the description states the midnight rule, today's points and the old-rule cut-off, and the queries doc matches. The existing test that today is excluded changes to assert that only today's Actual is left out, through the complete-day rule.

Prior art: `test_once_midnight_passes_that_days_day_ahead_rows_stay_frozen`, `test_a_run_cut_short_by_a_weather_gap_leaves_the_day_ahead_whole`, `test_manual_at_the_away_temperature_holds_it_over_a_schedule_that_asks_for_more`, `test_cost_forecast_refresh_job_is_registered_hourly`, and the existing Daily Cost panel tests in `test_grafana_dashboards.py`.

## Out of Scope

- What "Current Schedule" should mean now that the Comfort Schedule writes the Comfort Plan into Hive (the two lines are usually the same).
- Marking on the panel which days used the fallback.
- Recalculating or deleting days stored before this change, including the £0 days.
- Savings totals, differences between lines, or a fourth line.
- Any change to hive-app, the schema, the live Room Forecast lines or the schedule table panel.

## Further Notes

- The panel's original spec (`feature-cost-comparison-panel.md`) and ADR-0035 described the old freeze rule. This spec and ADR-0044 replace that part.
- Until the Comfort Schedule stops writing to Hive, a hold is the main thing that made the two estimated lines differ from each other. After this change they will usually match exactly.
- Observed old freeze times (UTC): 2026-11-18 18:13, 2026-12-01 22:11, most others 23:03 to 23:57.
