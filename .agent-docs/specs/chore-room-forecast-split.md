# Room Forecast split: Forecast Inputs and Forecast Scenario

## Problem Statement

octopus-app's Room Forecast job (`room_forecast_job.py`, 549 lines, 19 methods) has two entry
points:

- the hourly live run, `refresh()`
- the midnight run, `refresh_day_ahead()`, from 00:00 to 01:00 local time

Both read the same inputs, but each Forecast Scenario's rules are written once per run. Two
examples:

- An unreadable weekly schedule is checked in `_store_current` (where it logs and clears the
  live line) and again in `_calculate_current_day_ahead` (where it logs and keeps the old rows).
- A missing Comfort Temperature is checked in `_store_plan` and again in
  `_calculate_plan_day_ahead`.

The scenario reads (schedule, comfort days, stored plan slots) happen in the middle of the
logic. So testing any rule means seeding up to six MariaDB tables. There are 92 job tests across
6 files, with 18 seed helpers. ADR-0044's midnight work needed six review-fix commits because the
rules live twice. This is candidate 5 of the architecture review of 2026-12-02.

## Solution

The Room Forecast is built in three parts:

- **Forecast Inputs** reads everything once, as at one instant, into a snapshot. When the
  forecast cannot start, it returns the reason instead.
- **Forecast Scenario** turns a snapshot into one scenario's live rows, Day-Ahead Forecast rows
  and slots, or says why that scenario is skipped. It does no I/O apart from a cached gas-rate
  lookup.
- **The job** keeps only what differs between the two runs: when they run, what a skipped
  scenario does to stored rows, the frozen-day check, and the writes.

Every stored room forecast row and slot stays exactly as it is today.

## User Stories

1. As a maintainer, I want each Forecast Scenario rule (hold or programmed, unreadable schedule,
   no Comfort Temperature, day coverage, plan slot carry-over) written once, so that the live
   and midnight runs cannot drift apart.
2. As a maintainer, I want to test scenario rules from an in-memory snapshot, so that a rule
   test does not seed six tables.
3. As a maintainer, I want one Forecast Inputs builder that returns a snapshot or the reason the
   forecast cannot start, so that both runs share one definition of "usable inputs".
4. As a maintainer, I want the thermostat's hold worked out where the inputs are read, so that
   `_held_target` has a home and the scenarios see only a target.
5. As the household, I want every stored room forecast row (live and day-ahead, current and
   plan) and every slot to stay exactly as it is, so that the dashboards and the Comfort
   Schedule see no change.
6. As the household, I want today's log levels kept (WARNING for an unreadable schedule, INFO
   for the rest), so that any alert or grep on them still matches.
7. As a maintainer, I want evidence that old and new code store identical rows and slots on
   generated scenarios, including a reading just before midnight, with a planted change
   caught, so that the refactor is shown to be behaviour-neutral.
8. As a maintainer, I want the old DB job tests replaced by scenario and inputs tests once they
   pass, each deletion mapped to its replacement and agreed first, so that coverage is kept
   and the suite gets smaller.
9. As a maintainer, I want the glossary to name Forecast Inputs and Forecast Scenario, so that
   the new modules use the domain's words.

## Implementation Decisions

- **New module `forecast_inputs` in octopus-app's data package.**
  - A frozen `ForecastInputs` holds:
    - the room model, start, forecast hours and weather
    - boiler kW and the gas-rate lookup
    - `now`, `computed_at` and the day-ahead day
    - the weekly schedule (possibly unreadable)
    - `hold: float | None`
    - `comfort_target: Target | None` (None = no Comfort Temperature)
    - `stored_plan_slots: dict[date, RoomForecastSlotRecord]`
  - `as_at(mariadb, region_code, now, end, day_ahead_day, computed_at=None)` returns
    `ForecastInputs | Unusable`. It has four reasons, unchanged from today: no usable thermal
    model, no thermostat reading, the newest reading is stale (over 30 minutes), and no weather
    for the first hour.
  - It always reads the schedule, the two comfort days and the stored plan slots, even when a
    run will not use them (agreed: a few tiny extra reads).
  - The stored plan slots cover local days today−2 to today+1. A reading from just before
    midnight is dated yesterday, so `plan_slots` can name the day before it.
  - These move here from the job: `_held_target` (private), `_room_model_of`,
    `_hours_with_weather`, `_recorded_demand`, `_boiler_kw` and the comfort-target construction
    (`_plan_target`).
  - `_UnitRates` stays a lazy, cached reader shared by both scenarios of a run, so DB reads
    are unchanged.
- **New module `forecast_scenario`.**
  - `current(inputs) -> ScenarioForecast | Skipped`
  - `plan(inputs, windows: ComfortWindows) -> ScenarioForecast | Skipped`. ComfortWindows is
    config, so it is an argument, not part of the snapshot.
  - `ScenarioForecast` has three parts:
    - `live`: the live 10-minute rows. For Current while a hold is in force, this is the hold
      line.
    - `day_ahead`: the day-ahead day's rows with `kind=day_ahead`, always the programmed
      schedule for Current, or None when the rows do not cover the whole day.
    - `slots`: the scenario's slot rows.
  - `Skipped(reason, warning=False)`. `warning` is True only for the unreadable schedule.
  - These move here: `_programmed`, `_interval_rows`, `_stored_start_of`, the current slots
    for today and tomorrow, and the plan slot merge. The merge applies two rules: a slot whose
    start has passed keeps its stored start, and a day with no new slot keeps its stored one
    for yesterday, today and tomorrow.
- **`RoomForecastJob` keeps:**
  - `refresh` and `refresh_day_ahead`, with signatures and return values unchanged
  - the 00:00–01:00 gate and `_scenarios_without_midnight_rows`
  - the frozen-day check, the writes, and `DayAheadNotCalculated`
  - **Live run:**
    - On `Unusable`, it logs `Room forecast: <reason>, nothing stored.` and stores nothing.
    - On `Skipped`, it logs the reason at the scenario's level and clears that scenario's live
      rows and slots.
    - Otherwise it writes the slots and live rows, then the day-ahead rows. The day-ahead rows
      are skipped when the day is frozen or `day_ahead` is None.
  - **Midnight run:**
    - On `Unusable`, it raises `DayAheadNotCalculated`.
    - For each missing scenario: on `Skipped` it logs and keeps the old rows. Otherwise it
      writes `day_ahead` unless the day is frozen or `day_ahead` is None.
    - Then it re-checks and raises as today.
- Log wording may merge to one reason per rule, with the run adding "nothing stored" or "at
  midnight". Levels do not change.
- `room_forecast` (the simulation) and `main.py` are unchanged. There is no schema, table,
  config or API change. No ADR, since the change is easy to reverse.

## Testing Decisions

- Tests check behaviour through the three public seams, highest first:
  1. `forecast_scenario.current` and `plan`, in memory. Each test builds a `ForecastInputs`
     with a stub gas-rate reader and asserts the returned rows and slots.
  2. `forecast_inputs.as_at` against the test MariaDB (the `mariadb_client` fixture). It covers
     the four Unusable reasons, the hold from mode and boost, the comfort target, and the
     stored slot days.
  3. `RoomForecastJob.refresh` and `refresh_day_ahead`, existing DB tests. Once the rules move,
     this seam keeps the wiring, plus the end-to-end tests whose rule spans both modules.
- The rewiring happens with all 92 existing job tests untouched and green. After that, each old
  job test whose rule lives in one module is ported to that module's tests and deleted, and the
  11 already covered by new tests are deleted. The list of deletions, each mapped to its
  replacement, is agreed with the user before anything is deleted.
- Job tests that check a path through both modules stay as job tests (agreed 2026-12-03). They
  include the clock-change horizon, the weather radiation pairing, recorded demand, and the
  first row after a reading. Porting them to one seam would mean rebuilding Forecast Inputs'
  weather and local-time logic inside the test builder. About 40 job tests stay in all.
  `room_forecast_fixtures.py` shrinks to what the remaining DB tests use.
- Behaviour-neutral proof, as in step 3:
  - A script runs `git archive` of the base and the new tree into the scratchpad, each in its
    own process, over generated scenarios. These include held MANUAL, OFF, an unreadable
    schedule, no comfort, a weather gap, a frozen day, passed and closed plan slots, and a
    reading just before midnight.
  - It compares every stored row and slot.
  - A planted mutation must be caught.
  - The script must show that the generated cases reach each changed branch.
- Prior art: `test_room_forecast.py` (in-memory simulation tests), `test_room_forecast_job*.py`
  and `room_forecast_fixtures.py`.

## Out of Scope

- Any behaviour change, including making the two runs treat an unreadable schedule the same
  way.
- Reading gas rates eagerly.
- A ThermostatPoll `held_target` property (agreed: the hold stays forecast code).
- The hourly Hive writes caused by pre-heat drift, and `cost_forecast.py`.

## Further Notes

- Deploy: octopus-app only. No dashboard import.
- Post-deploy check: the first hourly run after deploy stores live rows and slots for both
  scenarios. The first midnight run stores both scenarios' day-ahead rows (`computed_at`
  between 00:00 and 01:00 local time). There are no new WARNING lines.
