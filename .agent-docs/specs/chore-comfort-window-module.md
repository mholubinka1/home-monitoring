# Comfort Window module

## Problem Statement

A Comfort Window belongs to the Local Day it opens on, even when it closes the next morning ([ADR-0041](../adr/0041-comfort-windows-are-set-per-weekday-and-may-run-past-midnight.md)). For example, Friday's 07:30–00:30 window owns Saturday's 00:00–00:30. octopus-app works this rule out in five separate places:

- the Room Forecast's window lookup;
- its held spans, which include yesterday's window when it is still open;
- the Comfort Plan's target, chosen by the day the window opened on;
- the Comfort Day job's "settled from" instant;
- the Comfort Day job's tail and the end of a day's evidence.

The Comfort Day job imports the Room Forecast only to get the window. A midnight fix has to find and change several of these places, and the architecture review of 2026-12-02 (candidate 3) named this as a recurring source of review fixes.

## Solution

One Comfort Window module in octopus-app owns the rule. It answers two questions: what a given Local Day's window is, and which windows are still open at a moment. Each window also gives its span as stored instants and the instant its day is settled from. The Room Forecast and the Comfort Day job become callers of the module. The rule is then written once and tested in one place. No forecast, plan slot, Comfort Day row, settle time or tail changes.

## User Stories

1. As a maintainer, I want one module that says which Local Day a Comfort Window belongs to, so that a midnight fix changes one place.
2. As a maintainer, I want a Local Day's window as one dated value (its day, its local opening and close, its stored span and its settled-from instant), so that callers stop converting window times by hand.
3. As a maintainer, I want the Comfort Day job to stop importing the Room Forecast, so that the two are coupled only through the Comfort Window module.
4. As a maintainer, I want the settled-from instant and the end of a day's evidence to come from one property, so that they cannot drift apart.
5. As the household, I want every forecast, plan slot, Comfort Day row and Comfort Schedule write to stay exactly as it is, so that the refactor cannot change what the thermostat receives.
6. As a maintainer, I want evidence that old and new code agree on every weekday, overnight and same-day windows, 00:00 closes, and both 2026 clock changes, so that the refactor is shown to be behaviour-neutral.

## Implementation Decisions

- **New module `comfort_window` in octopus-app's data package.** It holds a frozen `ComfortWindow` value with these fields:
  - `day`: the Local Day it opens on;
  - `opens` and `closes`: naive local wall times.

  It has two derived properties:
  - `stored_span`: the opening and close as naive UTC, via `local_day.naive_utc_of`;
  - `settled_from`: the later of the next Local Day's start (`local_day.naive_utc_start_of_local_day(day + 1)`) and the stored close.

  Both properties use the existing Local Day conversions, so fall-back and spring-gap times convert exactly as they do today.
- **`of(windows, day)`** returns the day's `ComfortWindow`. The rule is unchanged: a close at or before the opening falls on the next day, and 00:00 is the midnight at the end of the day. A close equal to the opening therefore lasts 24 hours, as now.
- **`open_from(windows, after, through_day)`** returns, in day order, the windows from the day before `after`'s date through `through_day` whose close is later than `after`. `after` is a naive local time. This is the Room Forecast's held-span loop, unchanged.
- **Config rename:** the per-weekday times class `ComfortWindow` becomes `WindowTimes`. `ComfortWindows` keeps its name and its seven weekday fields, and the YAML keys and validation don't change.
- **Room Forecast:** `comfort_window` is removed. `_held_spans` iterates `open_from(...)` and uses each window's `day` as the opening day it already tracks. `plan_slots`, `comfort_plan` and the `Target` callable keep their signatures.
- **Room Forecast job:** no change beyond imports. `_plan_target` keeps choosing the target by opening day, which it receives from the Room Forecast.
- **Comfort Day job:**
  - `_settled_from` becomes `comfort_window.of(...).settled_from`.
  - `_tail_of` takes the close from the window's `stored_span`.
  - `_comfort_day` takes `(opens, closes)` from `stored_span`, and `evidence_end` from `settled_from`.
  - The `room_forecast` import goes.
- **Comfort module unchanged:** `settle_day`, `is_quiet_day`, `held_boost_start`, `minutes_below` and `Tail` keep their plain naive-UTC instants, and the Comfort Day job unpacks the window at that boundary.
- No schema, table, config or API change. No ADR: the change is easy to reverse, and it restates ADR-0041 without altering it.

## Testing Decisions

- **One new seam:** the Comfort Window module's public interface, called directly with a `ComfortWindows` config and dates. Every new red test goes here:
  - `of` for each default weekday, including Friday and Saturday closing at 00:30 the next day;
  - a 00:00 close, and a close equal to the opening;
  - `stored_span` and `settled_from` for an overnight window and a same-day window, in winter and in summer, and on the clock-change days 2026-03-29 and 2026-10-25;
  - `open_from` including yesterday's still-open window, and leaving out one that has closed.
- The default-windows `comfort_window` test in the Room Forecast tests moves to the new module's tests, rewritten against `of` and covering all seven weekdays. The pinned-windows test is dropped: the seven-day test checks every weekday lookup, and the 00:00 close has its own test.
- **Regression net:** the existing Room Forecast, Room Forecast job (including schedule slots and day-ahead) and Comfort Day job tests stay as they are, apart from the mechanical `WindowTimes` rename in fixtures and config tests.
- **Behaviour-neutral proof:** a throwaway script, outside the suite and kept in the session scratchpad, runs the old functions (`comfort_window` plus `naive_utc_of`, `_settled_from`, `evidence_end`, `_tail_of`'s close, `_held_spans`' window selection) and the new module side by side. It covers generated weekday windows (overnight, same-day, 00:00, equal ends) and dates across 2026, including both clock changes, and requires zero mismatches. Prior art: step 1's Weekly Schedule refactor (#860).
- Tests follow the existing style in the Room Forecast tests: plain functions, dates pinned in November with explicit summer and clock-change cases.

## Out of Scope

- #859 (the zero-length current slot on the spring clock change), which is a Weekly Schedule fix.
- The Comfort module's pure functions and their tests.
- hive-app, which does not use Comfort Windows; Plan Slot already crosses the table seam (#858).
- The Local Clock deepening (architecture candidate 2) beyond what this module needs.
- Any change to window configuration, YAML or validation.

## Further Notes

Step 2 of the 2026-12-02 architecture order. Step 3 (the Heating Status poll read model) is independent. The public repo rule applies: use only made-up schedule times in tests.
