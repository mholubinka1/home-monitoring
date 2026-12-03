> Work complete — PR ready to merge.

# Issues: chore-room-forecast-split

## Forecast Inputs: one snapshot of everything the Room Forecast starts from

**GitHub issue**: #870

**Blocked by**: None

**User stories**: 3, 4, 9

### What to build

A Forecast Inputs module reads everything the Room Forecast starts from, once and as at one
instant:

- the thermal model, the newest reading, the weather, boiler power and gas rates
- the weekly schedule, the thermostat's hold and the Comfort Temperature target
- the stored plan slots for today−2 to today+1

When the forecast cannot start, it returns the reason instead. The thermostat's hold
(`_held_target`) moves here. Both of the job's runs build their inputs through it, and the job's
existing tests stay green.

### Acceptance criteria

- [x] Given no usable thermal model, no thermostat reading, a reading over 30 minutes old, or no weather for the first hour, when `as_at` runs, then it returns Unusable with that reason.
- [x] Given a poll in MANUAL with no boost at 16 C, when `as_at` runs, then the hold is 16; given OFF, the hold is NO_TARGET; given a boost or AUTO, the hold is None.
- [x] Given comfort days before today, when `as_at` runs, then the comfort target gives yesterday's value for a window opened yesterday and today's for later days; given none, it is None.
- [x] Given stored plan slots for today−2 to today+1, when `as_at` runs, then the snapshot holds each by day.
- [x] Given the Room Forecast job, when either run builds its inputs, then it uses `as_at` and the 92 existing job tests still pass.

---

## Current scenario: the Hive schedule or the hold, written once

**GitHub issue**: #871

**Blocked by**: #870

**User stories**: 1, 2, 6

### What to build

The Forecast Scenario module's `current` turns a Forecast Inputs snapshot into the Current
scenario's live rows, Day-Ahead Forecast rows and slots, or a Skipped reason. While a hold is in
force, the live line follows it; the day-ahead rows always follow the schedule as programmed.
Both runs handle Current through it. The live run clears on Skipped; the midnight run keeps the
old rows.

### Acceptance criteria

- [x] Given a readable schedule and no hold, when `current` runs, then the live and day-ahead rows both follow the programmed schedule and the slots are today's and tomorrow's schedule slots.
- [x] Given a hold of 16, when `current` runs, then the live line holds 16 and the day-ahead rows follow the schedule.
- [x] Given an unreadable schedule, when `current` runs, then it returns Skipped with warning set.
- [x] Given weather ending before the day-ahead day ends, when `current` runs, then day_ahead is None.
- [x] Given the Room Forecast job, when either run handles Current, then it uses `current` (the live run clears on Skipped, the midnight run keeps rows) and the 92 existing job tests still pass.

---

## Plan scenario: the Comfort Plan and its slots, written once

**GitHub issue**: #872

**Blocked by**: #871

**User stories**: 1, 2, 6

### What to build

The Forecast Scenario module's `plan` turns a snapshot and the Comfort Windows into the Plan
scenario's live rows, Day-Ahead Forecast rows and slots, or a Skipped reason. The slots are
merged with the stored ones from the snapshot: a passed start is kept, and a day with no new
slot keeps its stored one. Both runs handle Plan through it.

### Acceptance criteria

- [x] Given a comfort target, when `plan` runs, then the live and day-ahead rows follow the Comfort Plan.
- [x] Given no comfort target, when `plan` runs, then it returns Skipped without warning.
- [x] Given today's stored slot started at 05:40 before now, when `plan` runs, then today's slot keeps 05:40.
- [x] Given a day whose window has closed, when `plan` runs, then its stored slot is carried over unchanged.
- [x] Given the Room Forecast job, when either run handles Plan, then it uses `plan` and the 92 existing job tests still pass.

---

## Proof and test move: identical rows, smaller suite

**GitHub issue**: #873

**Blocked by**: #872

**User stories**: 5, 7, 8

### What to build

An old-vs-new script shows that the base and the new code store identical rows and slots on
generated scenarios, and that it catches a planted change. Then the old DB job tests whose rules
now have scenario or inputs tests are deleted, by a deletion map agreed with the user. Only the
job's wiring tests stay, and the shared fixtures shrink to what they use.

### Acceptance criteria

- [x] Given the base and new trees, when the old-vs-new script runs on generated scenarios (including a reading just before midnight), then every row and slot matches, the cases reach each changed branch, and a planted mutation is caught.
- [x] Given the agreed deletion map, when old job tests are removed, then each removed rule has a scenario or inputs test, about 40 job tests remain (wiring plus the end-to-end tests spanning both modules), the fixtures shrink, and the suite is green.

### Outcome

- Proof: 800 generated cases on `git archive` trees of the base and the new code, each in its
  own process: 0 mismatches. Line and branch coverage of the three changed modules: 100%.
  Two of three planted mutations were caught. The third (reading stored plan slots from
  today−1 instead of today−2) was missed, and it is not equivalent, as Copilot found on the
  PR. `plan_slots` names every window still open in the forecast's first hour. So a window
  of nearly a day (for example Friday 23:56 to 23:54) can still be open in Saturday's
  23:00 hour at a run just after midnight on Sunday, and only the today−2 read keeps its
  stored start. The generated cases never used such a window. The code reads today−2, and
  two in-repo tests now cover it. `test_the_snapshot_holds_the_stored_plan_slots_from_two_days_ago_to_tomorrow`
  fails under that mutation. `test_a_window_opened_two_days_ago_keeps_its_stored_start_just_after_midnight`
  shows that the plan uses the stored slot.
- Test move: 92 job tests became 40 (12 in the main job file, 9 first-row, 2 slot-clearing,
  6 hourly day-ahead, 11 midnight). The other 52 were either deleted as already covered or
  ported to the Forecast Inputs tests (23 now) and the Forecast Scenario tests (44 now, both
  counts including the tests written in slices 1–3). The ports were checked with planted
  mutations. The emptied
  `test_room_forecast_job_slots.py` is deleted; its first-row test moved to the first-row
  file. The hourly hold day-ahead test was kept as wiring after review: without it, no
  hourly test could tell the stored day-ahead rows from the live line.
- Fixtures: no helper in `room_forecast_fixtures.py` became unused. Each one is still
  needed by a remaining DB test, so the module already holds only what those tests use.
  The dead imports were removed from the test files.

---
