# One Weekly Schedule module for both apps

## Problem Statement

The Weekly Schedule's midnight model is split between two apps. octopus-app reads Hive's week to forecast the room. It holds the rule that a day keeps the previous day's last target until its first slot starts. hive-app writes the Comfort Schedule into Hive's week. It holds the rules that a slot past midnight closes at 23:59 and that its tail opens the next day at 00:00. The clock-change rule is in neither: a slot inside the hour skipped on the spring change is dropped, and each slot ends where the next begins. That rule sits in the Room Forecast job.

Each half has needed its own midnight and clock-change fixes. Out of 36 commits to the Room Forecast job, 13 mention midnight, clock changes or the opening day. Converting between stored instants (naive UTC) and local wall time is written by hand again and again: private `_local`, `_day_start` and `_naive_utc_start_of` copies in four files, and 63 `replace(tzinfo=…)` calls outside tests.

A maintainer who changes a midnight rule has to find both halves and keep them in step. A test can't check that what hive-app writes is what octopus-app reads back.

## Solution

Both apps read and write the Weekly Schedule through one shared module in the common library. It holds every midnight and clock-change rule. The Local Day module in the common library gains the time conversions those rules need, so callers stop converting by hand.

Nothing changes in behaviour:

- Hive receives byte-for-byte the same weeks.
- octopus-app stores the same `room_forecast_slot` rows.
- Every fingerprint recorded in `heating_control_action` stays the same.

## User Stories

1. As a maintainer, I want the Weekly Schedule's read rules and write rules in one module, so that a midnight rule is changed in one place.
2. As a maintainer, I want one test that writes a Comfort Plan into a week and reads the same slots back, so that the two apps can't drift apart.
3. As a maintainer, I want the clock-change rule (drop a slot in the skipped hour, end each slot at the next one's start) applied inside the module, so that no caller handles clock changes.
4. As a maintainer, I want the module to accept any payload Hive returns without raising, so that hive-app can still fingerprint a malformed week and octopus-app can still skip an unreadable one.
5. As a maintainer, I want a strict validate check before a week is sent, with the same rules and messages as today (seven weekdays, whole minutes 0–1439, distinct starts, half-degree targets), so that a bad week never reaches the thermostat.
6. As the household, I want the days the Comfort Schedule does not replace sent back to Hive exactly as Hive returned them, so that the refactor never changes the real schedule.
7. As the operator, I want every fingerprint to stay the same, so that the Comfort Schedule's confirm and resend logic and the dry-run comparison see no change after deploy.
8. As a maintainer, I want a Plan Slot to be a typed record (opening day, start, end, target) and not a positional tuple, so that hive-app's write code reads by name.
9. As a maintainer, I want the Local Day module to answer a local day's bounds as stored instants, a stored instant as local wall time, minutes past local midnight (rounded up when asked), and a local span as stored instants with clock-change clamping, so that the four private copies can be deleted.
10. As a maintainer, I want the Room Forecast job, Comfort Day job, Heating Interval job and Comfort Schedule builder to use those functions, so that the duplicates are gone from the files that change most.
11. As a maintainer, I want the existing job and HeatingRetriever tests to pass without edits, so that the refactor is proven to change no behaviour.
12. As the operator, I want to check after deploy that the next Comfort Schedule write's fingerprint matches what the next poll reads back, and that `room_forecast_slot` rows are unchanged, so that the live write path is confirmed.

## Implementation Decisions

- **New module: Weekly Schedule (`common.weekly_schedule`).** Defines a `WeeklySchedule` value object built from Hive's raw week payload. It owns:
  - the seven weekday names;
  - the minutes-in-a-day bound;
  - the reading rules taken from octopus-app's room forecast maths: `parse_schedule`, `target_at`, `schedule_slots`;
  - the writing rules taken from hive-app's Comfort Schedule builder: `build_week`, `validate_week`, `fingerprint_week`, the kept-day reasons and `WeekRuleError`;
  - the clock-change rule taken from the Room Forecast job: `_store_slots`, `_instants_of`.
- **Built from any payload, never raises.** The value object says whether the week is readable, under today's `parse_schedule` rules: all seven day names, each with at least one slot, each slot with an integer `start` and a numeric `value.target`.
  - "Target in force at" and "a day's slots" are only asked of a readable week.
  - Fingerprinting works on any week. A malformed week is hashed as it is, as today.
  - Validate is the strict check before sending. It raises `WeekRuleError` with today's messages.
- **It keeps the raw days.** Writing a Comfort Plan into a week returns a new `WeeklySchedule`: today's and tomorrow's days are replaced, and every other day is the raw payload Hive returned, deep-copied. Converting back to a payload gives what is sent to Hive. That keeps untouched days byte-for-byte, so an integer target stays an integer.
- **Time forms at the interface:**
  - "Target in force at" takes a local wall-clock moment. Before a day's first slot, the previous day's last target holds.
  - A local day's slots come out as stored instants (naive UTC). A slot inside a clock change's skipped hour is dropped, and each slot ends at the next one's start. Equal consecutive targets merge, as today.
  - Plan slots go in as stored instants. Converting to minutes past local midnight, and rounding a close up so the Comfort Window is never shortened, happen inside.
- **Plan Slot.** A frozen record (opening day, starts at, ends at, target), defined in the Weekly Schedule module. hive-app's database client returns it from `read_plan_slots` instead of a 4-tuple. Writing a plan into a week takes it.
- **Local Day deepened (`common.local_day`).** The module keeps its name; no new glossary term. It gains:
  - a local day's start as a stored instant: replaces `_day_start` in the Comfort Day job and the Heating Interval job, and `_naive_utc_start_of` in the Room Forecast job;
  - a stored instant as local wall time: replaces `_local` in the Room Forecast job and in the Comfort Schedule builder;
  - minutes past local midnight, optionally rounded up: replaces `_london_minutes`;
  - a local span as stored instants, the end never before the start: replaces `_instants_of`.
- **What stays in the Room Forecast maths.** `schedule_target_at_step` (a slot starting on an odd minute takes effect from the 2-minute step before) is the room model's stepping rule. It asks the `WeeklySchedule` for the target in force. The plan's own `Slot` type and `plan_slots` stay too.
- **What stays in the Room Forecast job.** `_store_plan_slots` still writes `RoomForecastSlotRecord`. It uses the new Local Day span function in place of `_instants_of`. Moving octopus-app's plan storage onto Plan Slot belongs to the Comfort Window work, not this spec.
- **The HiveSource port is unchanged.** `write_comfort_schedule` still takes a week payload (a dict). The Hive client validates it through the Weekly Schedule module before sending.
- **Callers changed:**
  - octopus-app: room forecast maths, Room Forecast job, Comfort Day job, Heating Interval job;
  - hive-app: Comfort Schedule builder (folded into the Weekly Schedule module, so the hive-app module goes away), HeatingRetriever's build, compare and log path, Hive client validation, database client `read_plan_slots`.
  - The other `replace(tzinfo=…)` calls, mostly in the two database clients, move when their files are next touched.
- **No schema change, no config change, no ADR.** This follows ADR-0020 (shared common library). It restates ADR-0041's and ADR-0044's rules without changing them.

## Testing Decisions

- **New tests at the module interfaces.** `libs/common/tests/test_weekly_schedule.py` tests only through `WeeklySchedule`, Plan Slot and the new Local Day functions (Local Day cases go in the existing `test_local_day.py`):
  - **Round trip.** Write a Comfort Plan into a week, convert to a payload, build a new `WeeklySchedule` from it, and read the day's slots back. They match the plan, with the Away Temperature outside it. Use a made-up slot (05:40–06:25 at 19 °C), never the household's real schedule.
  - **Past-midnight tail.** A slot running past midnight closes at 23:59 on its opening day and opens the next day at 00:00 until its close. Read back, it holds across midnight.
  - **Both clock changes.** On the spring change, a slot starting in the skipped hour is dropped, and the slot before it ends where the next begins. On the autumn change, the 25-hour day's slots end at the next midnight.
  - The previous day's last target holds before a day's first slot.
  - An unreadable payload reports itself unreadable and never raises. Each refused shape covered today stays covered.
  - Validate refuses each broken rule with today's message.
  - A fingerprint is unchanged by entry order and int-or-float targets, and a malformed week fingerprints without raising.
  - Days not replaced come back byte-for-byte identical to Hive's payload.
- **Replace, don't layer.** The direct schedule tests in octopus-app's room forecast maths tests (`target_at`, previous-day hold, unreadable payloads) move to the new file, and the originals are deleted. The two odd/even-minute step tests stay with `schedule_target_at_step`. hive-app's `test_comfort_schedule_write.py` only changes its import and the Plan Slot shape where it seeds or reads plan slots directly. Its behaviour assertions stay.
- **Existing tests are frozen.** These pass without edits as the no-behaviour-change proof:
  - the Room Forecast job tests (`test_room_forecast_job*.py`, the day-ahead tests) on the real client over SQLite;
  - HeatingRetriever's Comfort Schedule tests (`test_comfort_schedule_hive_write.py`, `test_comfort_schedule_sent_week.py`, `test_heating_weekly_schedule.py`) with `_FakeHiveSource`;
  - `test_comfort_day_job.py` and the Heating Interval job tests.
  The only allowed edits are imports and the Plan Slot shape.
- **Prior art:** `libs/common/tests/test_local_day.py` for pure Local Day tests; `apps/hive-app/tests/test_comfort_schedule_write.py` for week-building cases; `apps/octopus-app/tests/test_room_forecast.py` for schedule reading.

## Out of Scope

- Any behaviour change. A disagreement or bug found between the halves becomes its own issue.
- Moving octopus-app's plan-slot storage (`_store_plan_slots`, `RoomForecastSlotRecord`) onto Plan Slot, and a Comfort Window module (candidate 3 of the architecture review).
- The other `replace(tzinfo=…)` calls in the database clients and elsewhere.
- The Heating Status poll read model, the Room Forecast job split, the Tick and the Outage Alert (later steps of the architecture review).

## Further Notes

- This is step 1 of the architecture review's order of work (2026-12-02): Weekly Schedule with the core of the Local Clock (now the deepened Local Day), then Comfort Window, Heating Status polls, the Room Forecast split, the octopus-app Tick, Outage Alert and the hive-app Tick.
- Rollout: a normal Watchtower deploy of both apps. hive-app's Comfort Schedule and presence controls are `on`, so after deploy check that:
  - the next Comfort Schedule write is confirmed by the next poll (fingerprints match);
  - no unexpected resend is logged;
  - the `room_forecast_slot` rows for today and tomorrow match the rows before deploy.
- The glossary gains Plan Slot, and the Weekly Schedule entry points at `common.weekly_schedule`.
