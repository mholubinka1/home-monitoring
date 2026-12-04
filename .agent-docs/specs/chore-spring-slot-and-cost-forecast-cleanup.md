# Spring-change zero-length slot (#859) and a cost forecast cleanup

## Problem Statement

Two unrelated loose ends sit in the octopus-app and the shared Weekly Schedule.

On the spring clock change, the Weekly Schedule can hand back a schedule slot with no length. Take a made-up Sunday 2026-03-29 with 7 C at 00:00, 12 C at 01:00, 19 C at 01:30 and 16 C at 02:00. Local 01:00 to 02:00 never happens, so the 19 C entry is dropped, but the 12 C slot before it is then clamped to end where 16 C begins, which is also where it starts. A zero-length 12 C slot reaches the Room Forecast's stored slots and the gas dashboard's schedule table.

The cost forecast is the file with the highest review-fix ratio in the repo (22 of 35 commits). Its rate arithmetic for one day is spread over six helpers, the rule "midday is 12 hours after the local day starts" is written out four times, the agreement lookup is spread over five methods with the meter lookup copied three times, and many comments retell review history rather than explain the code. Every change there costs a long review.

## Solution

The Weekly Schedule never returns a slot with no length: on the spring change the 12 C and 19 C entries, neither of which is ever in force, both vanish and 7 C runs straight into 16 C.

The cost forecast is restructured with no change in behaviour. One object prices a day's published rates, one object picks a meter's agreement, and the comments say only what the code needs. Every projected and to-date cost, every error and every log line stays exactly as it is.

## User Stories

1. As a household member reading the gas dashboard, I want the spring clock change to show only slots that are in force, so that the schedule table never lists a zero-minute slot.
2. As a Room Forecast consumer, I want the stored current-scenario slots on the spring change to join up with no zero-length row, so that every stored slot covers real time.
3. As the maintainer, I want one object to own one local day's rate arithmetic (midday cover, full cover, average unit rate, standing charge, variable cost), so that a change to how a day is priced is made in one place.
4. As the maintainer, I want the local-midday rule written once, so that the standing-charge instant and the agreement-for-a-day instant cannot drift apart.
5. As the maintainer, I want one object to pick a meter's agreement (covering an instant, for a slot, where the current tariff's usage began), so that agreement rules are not spread across the cost forecast.
6. As the maintainer, I want the cost forecast's comments to give reasons, not review history, so that the file reads quickly.
7. As the household, I want the cost forecast's numbers unchanged by the cleanup, so that the dashboard's projected and to-date costs do not move by a penny.
8. As an operator reading logs, I want every cost-forecast error message and log line kept word for word, so that alerts and searches I rely on still match.

## Implementation Decisions

- **Weekly Schedule (`common.weekly_schedule`), `WeeklySchedule.day_slots`.** After clamping each kept span's end to the next kept span's start, slots with no length are dropped again. The slot before a dropped one already ends where the next begins, so the day's slots stay contiguous. Neighbouring slots with equal targets are not merged. The docstring is updated to match.
- **Rate segments module (`octopus_app.data.rate_segments`).** Gains `local_midday(day)`: the instant 12 hours after the local day starts (13:00 local on a spring-forward day). Gains a `DayRates` object built from a day's rates and the local date. It holds the day's start, end and non-overlapping segments (from the existing `day_segments`) and offers:
  - `covers_midday()`: some segment contains local midday.
  - `fully_covered()`: the segments cover the whole local day with no hole.
  - `has_rates()`: at least one segment.
  - `average_unit_rate()`: the unit rate averaged over the published segments, weighted by duration.
  - `standing_charge()`: the standing charge of the segment containing local midday; the caller checks `covers_midday()` first.
  - `variable_cost(kwh)`: the day's kWh spread evenly over the local day's 24 hours, priced segment by segment; hours no segment covers are priced at the day's own `average_unit_rate()`. Requires `has_rates()`.
  `day_segments` and `segments_fully_cover_day` keep their signatures, because the slot rates module also uses them.
- **Meter agreements module (new, `octopus_app.data.meter_agreements`).** A `MeterAgreements` object built from one meter's list of agreements. It offers:
  - `covering(instant)`: the agreement whose `[valid_from, valid_to)` contains the instant (`valid_to` None is unbounded), first in list order, else None.
  - `for_slot(slot)`: the covering agreement; in a gap or past the last one, the latest agreement of non-zero width that had begun by then; before the first began, the earliest.
  - `usage_since(agreement)`: where the agreement's tariff began, walking back through earlier non-zero-width agreements on the same product until one on a different product.
- **Cost forecast (`octopus_app.data.cost_forecast`), `CostForecastRetriever`.** An `_agreements(energy)` helper finds the meter for the energy and returns its `MeterAgreements`, raising the existing "No {energy} meter found -- cannot compute a cost forecast." error. `_current_agreement` and `_agreement_for_day` stay in the retriever with their existing error texts; `_agreement_for_day` reads the agreement at `local_midday(day)`. `_price_gap_day` and `_nearest_earlier_full_day` use `DayRates`; the six static rate helpers go. The rate-estimate cap, the missing-midday error, the no-fully-published-day error, the estimated-rates warning and every info log keep their exact text. The time-of-use projection keeps receiving an agreement-for-slot callable, now backed by `MeterAgreements.for_slot`.
- **Comments.** Each comment in the cost forecast keeps only a reason a reader needs (e.g. why the as-of day is excluded from averages, why today is priced standing-charge-only); phrases like "as before", "the pre-existing convention" and "see spec for this fix" go. ADR references stay.
- No schema, API, configuration or dashboard changes.

## Testing Decisions

- A good test drives behaviour through a public seam and states the expected result in domain values (dates, targets, pence), never by reaching into private methods.
- **Weekly Schedule:** the pinned spring-change test in the Weekly Schedule tests is renamed `test_on_the_spring_change_no_slot_inside_the_skipped_hour_is_kept` and updated to expect two slots, 7 C from 00:00 to 01:00 UTC and 16 C from 01:00 to 23:00 UTC. The other spring and autumn tests stay as they are.
- **Cost forecast:** the 85 tests across the `test_cost_forecast_*` files are frozen; they drive `CostForecastRetriever.refresh()` with a fake client and pin every number and error text. They must pass unchanged.
- **DayRates:** new unit tests in a rate segments test file, using made-up rates: midday cover on a normal and a spring-forward day, full cover, a published-hours average, the standing charge at midday, a fully covered day's variable cost, and a half-published day whose uncovered hours are priced at that half's average.
- **MeterAgreements:** new unit tests on made-up agreements: covering with a bounded and an unbounded agreement, `for_slot` in a gap, after the last and before the first, and `usage_since` across a same-product renewal and a product change.
- Prior art: the existing `test_weekly_schedule.py` for the Weekly Schedule, `test_cost_forecast_gap_pricing.py` and `test_cost_forecast_agreement_selection.py` for rate and agreement cases.

## Out of Scope

- Dashboard imports.
- The live presence Away check: verified from the Pi's data on 2026-12-04 (Away applied 12-01 and 12-02) and closed with no code.
- Any change to cost-forecast numbers, error or log texts.
- Merging equal neighbouring schedule slots after a drop.
- Refactoring the slot rates or time-of-use modules beyond the agreement-for-slot callable they already take.

## Further Notes

- Closes #859.
- The repo is public: tests use made-up schedules and rates only.
