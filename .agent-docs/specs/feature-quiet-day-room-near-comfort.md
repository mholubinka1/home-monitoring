# A Quiet Day needs the room near the Comfort Temperature

## Problem Statement

A Quiet Day is meant to show that the household lived at the Comfort Temperature and did not boost, and 3 of them step the value down half a degree. Today a day counts as quiet when Hive held the Comfort Temperature for 2 hours of the Comfort Window with someone home, nobody boosted, and the heating was on for at least one poll. The room temperature is never looked at. A single 2-minute poll calling for heat is enough. So a warm day with the room at 21 °C against a 17.0 target, and one cool dip at 06:00, counts as quiet. Through summer and the shoulder seasons that would slide the Comfort Temperature towards the 16 °C floor. The household never felt 17.0 on those days, and there are no Held Boosts in summer to push the value back.

## Solution

A held minute at home counts towards a Quiet Day only while the room reads no more than 0.5 °C above the Comfort Temperature. At 17.0, a room at 17.5 or below counts and one at 17.6 does not. There is no lower bound: a room at 16.2 that the heating cannot lift, with nobody boosting, counts. A poll with no room reading does not count. The condition that the heating ran at some point in the window is dropped, because the room reading now does that job directly: on a mild day the room can hold the target with the heating barely running, and that is still a Quiet Day.

Everything else is unchanged: Held Boosts, the 0.5 °C steps, 3 Quiet Days per step, the 16 °C floor, minutes below comfort and the Comfort Plan. Quiet Days already counted under the old rule stay as they are.

## User Stories

1. As the household, I want time with the room more than half a degree above the comfort temperature not to count towards a Quiet Day, so that warm and summer days do not step the temperature down.
2. As the household, I want time with the room at or within half a degree above the comfort temperature to count, so that a day spent at the target without boosting is still evidence that it is warm enough.
3. As the household, I want time with the room below the comfort temperature to count, so that putting up with a colder room without boosting is taken as evidence that the target is warm enough.
4. As the household, I want a day held near the target to count as quiet even when the heating barely or never ran, so that a mild day is not thrown away.
5. As the household, I want a poll with no room reading not to count, so that a missing reading is never taken as evidence.
6. As the household, I want Held Boosts, the step sizes, the count of 3, the floor, minutes below comfort and the plan unchanged, so that only the Quiet Day evidence changes.
7. As the household, I want Quiet Days already counted to stay as they are, so that settled history is not rewritten.
8. As a maintainer, I want the staircase spec, the glossary, ADR-0040 and the explainer to state the new rule, so that they match the code.

## Implementation Decisions

- **Comfort module (octopus-app `data/comfort`).** In `is_quiet_day`, a poll in the Comfort Window counts towards the held minutes when Hive holds the Comfort Temperature, it is outside a No One Is Home period, and its room reading is present and `<= comfort_temp + HELD_MARGIN`. The `any(poll.is_evidence and poll.heating_on ...)` condition is deleted. The rule that no Boost Start falls in the window is unchanged. The docstring is reworded to match.
- **One margin.** `HELD_MARGIN` (0.5) gains a third use, as ADR-0040's 2026-11-26 note set out, so there's no new constant. Its comment in the comfort module and in the staircase spec's constant list gains the Quiet Day use.
- **No other code change.** That covers `settle_day`, the Comfort Day job, minutes below comfort, the plan, hive-app, Grafana and the schema. Nothing outside `is_quiet_day` implements the Quiet Day rule.
- **History.** A settled `comfort_day` row is never rewritten, so past Quiet Days stay. Today's provisional row is rewritten on the next hourly run and settles under the new rule.
- **Docs.** The glossary's Quiet Day entry and a dated note on ADR-0040 are written with this spec. Also update `feature-comfort-temperature-half-degree-steps.md` where it defines a Quiet Day (Solution, story 6, the Quiet Day rule, and the test list), and the quiet-day bullet in `docs/heating-model.md`.
- **Deploy.** octopus-app only; Watchtower deploys it at 03:00 UTC.

## Testing Decisions

One seam, `ComfortDayJob.refresh(now)`, in `tests/test_comfort_day_job.py`, through the test MariaDB like every staircase test. Each test seeds `heating_status` polls (via `_seed_quiet_day` / `_seed_polls`) and reads back the day's `day_kind` and `quiet_count`.

- Replace `test_a_day_with_the_heating_never_on_in_the_window_is_not_quiet`: 2 hours held at home with the room at the Comfort Temperature and the heating never on is quiet.
- Delete `test_heating_on_only_while_offline_does_not_make_a_quiet_day`: it pins the dropped "heating ran" condition. Offline held time is still pinned by `test_polls_while_the_thermostat_is_offline_do_not_make_a_quiet_day`.
- New: 2 hours held at home with the room at 17.6 against 17.0 is not quiet, and the count is unchanged.
- New: the room at 17.5 against 17.0 is quiet (the boundary counts).
- New: the room at 16.2 against 17.0 is quiet (no lower bound).
- New: 2 hours held at home with no room reading is not quiet.
- New: an hour at 17.0 plus an hour at 17.6 is not quiet (only the near-target minutes count).
- The existing Quiet Day, presence, offline and floor tests stay and must still pass. `_seed_quiet_day` seeds the room at the Comfort Temperature, so they keep their meaning.

## Out of Scope

- Changing `HELD_MARGIN`, `QUIET_MINUTES`, `QUIET_DAYS_PER_STEP`, the floor, or the Held Boost rule.
- A season, month or outdoor-temperature gate, or a minimum number of heating minutes.
- Re-settling Quiet Days counted under the old rule.
- Dashboard changes.

## Further Notes

- The thermostat reads one room, so the rule judges comfort from that room alone, like the rest of the comfort model.
- A cool summer evening spent at the target still counts as quiet. That is real evidence that the target was warm enough.
