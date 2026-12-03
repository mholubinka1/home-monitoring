# Thermostat Poll read model

## Problem Statement

hive-app stores one Heating Status row every 2 minutes. octopus-app reads those rows through four client methods, which return the same rows in four shapes: a 3-tuple, a 4-tuple, a 5-tuple and a `ThermostatPoll`. Callers index tuples by position (for example `poll[2], poll[3]` in the thermal model, or `status[1]` in the Room Forecast job).

Two rules are worked out from a poll, and each is coded per caller:

- **Heating On** (state ON or boost) lives in Heating Intervals as `poll_is_on`, and again inline in the Comfort module.
- **Evidence** (Hive Online not false) lives in the Comfort module as `_reachable`. hive-app has a different rule under the same "reachable" name.

These rules came out of incidents. "Offline polls are no evidence" has come back more than once as a fix. The architecture review of 2026-12-02 (candidate 4) names this as a source of drift.

The two Heating On meanings really do differ:

- Heating Intervals, the thermal model and the Room Forecast count an offline poll whose state is ON.
- The Comfort rules do not count it.

Today nothing in the code says which meaning a caller uses.

## Solution

One Thermostat Poll value in octopus-app carries the facts worked out from a poll: Heating On, Evidence Poll, and whether it holds a given temperature. The client reads polls through two methods, both returning that value: a window of polls, and the newest poll at or before an instant. Every caller uses the named facts. The Comfort rules spell their stricter rule as "Evidence Poll and Heating On". No stored heating interval, thermal model, Comfort Day row or room forecast row changes.

## User Stories

1. As a maintainer, I want one Thermostat Poll value that every heating_status read returns, so that no caller indexes a tuple by position.
2. As a maintainer, I want Heating On written once on the poll, so that Heating Intervals, the thermal model, the Room Forecast and the Comfort rules share one definition.
3. As a maintainer, I want the Evidence Poll rule written once on the poll, and the Comfort rules' stricter "heating on" spelled as Evidence Poll and Heating On, so that the two meanings are named and not merged by accident.
4. As a maintainer, I want "holds the comfort temperature, in half degrees" on the poll, so that the Comfort rules stop owning a private copy of it.
5. As a maintainer, I want two client reads (a window and the latest at or before an instant) in place of four, so that a new caller has one obvious read.
6. As the household, I want every stored heating interval, thermal model, Comfort Day row and room forecast row to stay exactly as it is, so that the refactor cannot change cost estimates, the comfort steps or what the thermostat receives.
7. As a maintainer, I want evidence that old and new code agree on generated polls (None values, offline, boost with state OFF, half-degree targets), with a planted change caught, so that the refactor is shown to be behaviour-neutral.
8. As the household, I want the thermal job's peak memory to stay close to today's with the wider poll, so that octopus-app is no more likely to run out of memory on the Pi.
9. As a maintainer, I want the glossary to name Thermostat Poll, Heating On, Evidence Poll and hive-app's Hands Off, so that the "reachable" variants are not confused again.

## Implementation Decisions

- **New module `thermostat_poll` in octopus-app's data package.** It holds a frozen, slotted `ThermostatPoll` with `polled_at` (naive UTC), `current_temp`, `target_temp`, `mode`, `state`, `boost_active` and `online`. The value moves here from the data model module.
  - `heating_on`: `state == "ON"` or a truthy `boost_active`. Offline polls count.
  - `is_evidence`: `online is not False`. NULL, from older rows, counts.
  - `holds(temp)`: is evidence, has a target, and the target and `temp` round to the same half degree (`round(x * 2)`), exactly as the Comfort module's `_holds` does today.
- **MariaDB client:**
  - `read_thermostat_polls(start, end)` returns `list[ThermostatPoll]` for [start, end) (naive UTC), ordered by `polled_at`.
  - `read_latest_thermostat_poll(at_or_before=None)` returns the newest `ThermostatPoll` (ordered by `polled_at` then `id`, descending), or None.
  - Both select only the 7 scalar columns, never `schedule`, `weekly_schedule` or `boost_ends_at`. Both keep today's missing-table behaviour: `[]` and None.
  - `read_heating_polls`, `read_comfort_polls`, the tuple-returning `read_thermostat_polls` and `read_latest_heating_status` are deleted. `read_first_heating_poll` is unchanged.
- **Heating Intervals:** `poll_is_on` and the `Poll` tuple alias go. `heating_on_minutes` takes Thermostat Polls and uses `heating_on`.
- **Thermal model:** the `Poll` tuple alias goes. `_Polls`, `build_steps`, `heating_start_times` and `room_at` take Thermostat Polls and use `heating_on` and `current_temp`.
- **Thermal job, Heating Interval job, Comfort Day job:** call `read_thermostat_polls`.
- **Comfort module:**
  - `_reachable` and `_holds` go, replaced by `is_evidence` and `holds(...)`.
  - `is_quiet_day`'s heating check becomes `poll.is_evidence and poll.heating_on`.
  - The `minutes_below` and `_held_before` evidence checks use `is_evidence`.
- **Room Forecast job:**
  - `_inputs` calls `read_latest_thermostat_poll` and reads named fields.
  - The heating-history step uses `read_thermostat_polls` and `heating_on`.
  - `_held_target` stays here, taking the poll's `mode`, `target_temp` and `boost_active` (step 4 decides its home).
- hive-app is unchanged. Its Heating Unreachable SQL and its Hands Off rule (boost, or mode OFF, on the live status) mean something different and keep their code.
- No schema, table, config or API change. No ADR, since the change is easy to reverse.

## Testing Decisions

- **Seam 1, the Thermostat Poll value, in a new `test_thermostat_poll.py`:**
  - `heating_on` for state ON, state OFF with boost, state OFF without boost, and None values;
  - `heating_on` stays true for an offline ON poll;
  - `is_evidence` for online true, false and NULL;
  - `holds` for an exact target, a target rounding to the same half degree, a different half degree, no target, and an offline poll.
- **Seam 2, the client reads against the SQLite fixture, in `test_heating_cross_app_reads.py`:**
  - the window is [start, end), oldest first, with all 7 fields;
  - the latest read returns the newest poll at or before a bound, and the newest overall with no bound;
  - `[]` and None when hive-app's table is missing.
- **Regression net:** the thermal, Heating Interval, Comfort Day and Room Forecast job suites stay unchanged. The three files that build tuple polls or patch the old reads (`test_thermal_steps`, `test_thermal_model_job`, `test_heating_interval_run_power`) are updated mechanically.
- **Behaviour-neutral proof**, a throwaway script in the session scratchpad:
  - It runs main's `heating_on_minutes`, thermal `build_steps`, `heating_start_times` and `room_at`, the Comfort rules (`is_quiet_day`, `held_boost_start`, `minutes_below`, `settle_day`) and the Room Forecast's heating history on generated tuple polls.
  - It runs the new versions on the same polls as Thermostat Polls, and requires zero mismatches.
  - A planted mutation must be caught. Prior art: steps 1 and 2 (#860, #863).
- **Memory:** tracemalloc peak of the thermal job's read plus `build_steps`, main against the branch, over 60 days of generated polls (about 43,000 rows) in a local SQLite throwaway. It is never run on the Pi's MariaDB.

## Out of Scope

- hive-app, including Heating Unreachable and Hands Off (step 7 may revisit them).
- Whether an offline ON poll should count as Heating On for Heating Intervals and the thermal model: both meanings are kept.
- Moving `_held_target` out of the Room Forecast job (step 4).
- Sharing the poll type through libs/common.

## Further Notes

Step 3 of the 2026-12-02 architecture order. It is independent of steps 1 and 2, which are merged but not yet deployed. The public repo rule applies: use only made-up schedule times in tests.
