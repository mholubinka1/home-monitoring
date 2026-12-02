> Work complete — PR ready to merge.

# Issues: bugfix-day-ahead-forecast-at-midnight

## Day-ahead current follows the programmed schedule

**GitHub issue**: #852

**Blocked by**: None

**User stories**: 2, 3, 6

### What to build

The hourly Room Forecast run keeps writing tomorrow's Day-Ahead Forecast (the fallback), but the current scenario's day-ahead rows now always follow the Hive schedule as programmed. A held target (OFF, or MANUAL without a boost) is ignored for them. When a hold is in force, the run makes a second current-scenario forecast that is used only for the day-ahead rows. The live current rows keep honouring the hold.

### Acceptance criteria

- [x] Given MANUAL at the Away temperature is in force at 22:00, when the hourly run stores tomorrow's day-ahead rows, then the current day-ahead rows follow the programmed schedule while the live current rows follow the hold.
- [x] Given OFF is in force, when the hourly run runs, then tomorrow's current day-ahead rows still demand heating in the schedule's slot.
- [x] Given SCHEDULE mode, when the hourly run runs, then the day-ahead rows match the live rows for tomorrow, as before.

---

## Midnight calculation and its 10-minute job

**GitHub issue**: #853

**Blocked by**: #852

**User stories**: 1, 2, 4, 5, 7, 13

### What to build

A new Room Forecast job method calculates each local day's Day-Ahead Forecast as at that day's midnight. It starts from the newest thermostat reading at or before midnight (at most 30 minutes old) and stores only that day's day-ahead rows, with no live rows and no slots. It runs only between 00:00 and 01:00 local, and only for scenarios that do not yet have rows calculated at or after that midnight. It returns whether it attempted a calculation. A new `day_ahead_forecast` job in octopus-app calls it every 10 minutes and records a job run only for an attempt. The hourly run never replaces a day's rows calculated at or after its midnight. The MariaDB client gains an "at or before" bound on the newest reading and a read of the newest day-ahead `computed_at` for a range.

### Acceptance criteria

- [x] Given a fresh reading at 23:58, when the check runs at 00:00, then both scenarios get day-ahead rows for every 10 minutes of the new day, with computed_at at or after midnight, and no live rows or slots change.
- [x] Given a hold at midnight, when the check runs, then current follows the programmed schedule.
- [x] Given 14:00, or a day already calculated, when the check runs, then nothing is attempted, it returns false, and no job run is recorded.
- [x] Given the newest reading at or before midnight is stale, when the check runs at 00:00, then the fallback rows stay. Given a later tick and a reading at or before midnight now present, when it runs again, then it succeeds. A reading after midnight is never used.
- [x] Given rows calculated at midnight, when an hourly run that started at 23:59 stores its rows, then it doesn't replace them. Given a day with only fallback rows, when an hourly run stores, then it still writes that day.
- [x] Given no comfort temperature, when the check runs, then the plan's fallback rows remain and current is calculated. Given a weather gap, when the check runs, then that scenario stores nothing.
- [x] Given the app, when it starts, then `day_ahead_forecast` is registered every 10 minutes. Given an attempt, when it ends, then a success or failure job run is recorded.

---

## Panel shows today's estimate, stamped at midnight

**GitHub issue**: #854

**Blocked by**: None

**User stories**: 8, 9, 10, 11, 12

### What to build

The "Daily Cost: Schedules vs Actual" panel's window runs to London midnight tomorrow, so today's estimates appear. Each day's points are stamped at the day's London midnight instead of noon, and the 31-day axis stays. Actual is still limited to completed days by the existing complete-day rule. The panel description and the queries doc section explain the midnight rule, the fallback, today's points, and that days up to 2 December 2026 follow the old rule.

### Acceptance criteria

- [x] Given the panel SQL, when it is read, then the window runs to London midnight tomorrow, and `time` is the day's London midnight.
- [x] Given today, when the panel queries, then today's estimates are included, and today's Actual is left out by the complete-day rule.
- [x] Given the description and queries doc, when they are read, then they state the midnight rule, the fallback, today's points and the cut-off for old days.

---
