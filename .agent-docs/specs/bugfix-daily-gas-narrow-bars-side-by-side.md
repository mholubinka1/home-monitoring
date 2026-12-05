# Daily Gas: actual and estimate stand side by side inside their day

## Problem Statement

On the heating dashboard's Daily Gas and Outdoor Temperature panel, each day is meant to show two columns: the actual gas in the first half of the day and the estimate (a Locked Gas Prediction for past days, the heating model's current estimate from today on) in the second half. On 5 December the user saw no estimate for today and read the panel as one column per day.

The render (screenshot, 5 December 13:22) shows today's estimate is drawn, but in the wrong place to the eye. Grafana 10.4 makes each bar 60 % of the gap between that series' own points. The points are 24 hours apart, so every bar is about 14.4 hours wide. Today's estimate, stamped at 12:00, runs to about 02:30 on the 6th and sits against the "12/06" axis label, so it reads as the 6th's bar and today looks empty. Once a day has both, the actual bar (00:00 to 14:24) and the estimate (12:00 to 02:24 the next day) would overlap instead of standing side by side. No day has had both yet (the first lock is 5 December, its gas is due about 7 December), so the overlap has not been seen.

The user also asked for 4 December to show its estimate. It has none: locks began on 5 December and the rolling forecast row for 4 December was overwritten that morning. The user chose to keep the "no backfill, no fallback" decision of `bugfix-daily-gas-dashed-forecast-line`: 4 December stays empty until its gas arrives.

## Solution

Every bar is narrowed to about 7 hours, so each day's pair sits inside the day: actual from 00:00 to about 07:12, estimate from 12:00 to about 19:12, with an even gap of about 4.8 hours between all columns and never a bar across midnight. Today's estimate then sits plainly between the 12/05 and 12/06 ticks. A day with only one figure keeps its own half, so the columns line up day by day.

## User Stories

1. As the householder, I want today's estimate to sit clearly inside today, so that I can see today has an estimate.
2. As the householder, I want every day's actual bar in the morning half and its estimate in the afternoon half, each about 7 hours wide, so that once both exist they stand as two separate columns side by side.
3. As the householder, I want no bar to cross midnight, so that every bar is read against the right day.
4. As the householder, I want a past day whose gas has not arrived to show its locked estimate alone in its afternoon half, and today and the next 6 days to show their estimates alone, so that the panel has no gap where an estimate exists.
5. As the householder, I want the pounds view to behave the same way, with its stacked unit-cost and standing-charge bars, so that switching the unit changes only the figures.
6. As the householder, I accept that 4 December shows nothing until its gas arrives, so that every estimate on the panel is a real morning prediction (no backfill, as decided in `bugfix-daily-gas-dashed-forecast-line`).

## Implementation Decisions

- **Width comes from point spacing.** Grafana 10.4.2 (the Pi's version) has no bar width setting; a bar is 60 % of the smallest gap between that series' own drawn points, and a missing point from another query does not count, but a kept null does. Each bar field gets one null 12 hours after each of its points, so its gap is 12 hours and its bar about 7.2 hours.
- **Panel config only.** In the Daily Gas panel's field overrides, the six bar fields (`gas_kwh`, `unit_cost_gbp`, `standing_charge_gbp`, `expected_kwh`, `expected_unit_cost_gbp`, `expected_standing_charge_gbp`) each gain `custom.insertNulls` = 43200000 (12 hours) and `custom.spanNulls` = false. The panel default `spanNulls: true` would drop the nulls, so the override turns it off for these fields. The outdoor mean and forecast lines keep their own settings.
- **Anchors and alignment unchanged.** Actual stays at local midnight, estimates at local midnight plus 12 hours, bars drawn after their time (`barAlignment: 1`). No query changes, so the queries document's SQL is untouched; its sentence about the halves of the day gains the bar width.
- **Panel description** names the narrower bars: actual in the morning, estimate in the afternoon.
- **Supersedes** the bar placement sentence of `feature-gas-electricity-dashboard-review` only in width; its anchoring stands.
- **Modules touched:** the heating dashboard (`gas-heating-dashboard.json`, Daily Gas panel overrides and description) and the Grafana queries document (Daily Gas section prose). No octopus-app code, no schema change, no deploy: importing the dashboard is enough.

## Testing Decisions

- **The seam is the dashboard JSON**, read the way the existing Daily Gas tests read it. The test asserts the panel's contract: each of the six bar fields inserts a null 12 hours after each point and keeps it; actual stays at midnight and estimates at +12 hours with after-alignment; the outdoor lines are not given the bar settings.
- **Module tested:** `test_grafana_daily_gas_predictions`. The queries-document tests keep checking that every panel query is documented verbatim.
- **Prior art:** the structural tests in `test_grafana_daily_gas_predictions`. The repo has no harness that renders Grafana.
- **Render check after import (by the user):** 5 December's light bar sits about 12:00 to 19:00, about 7 hours wide, clear of the 12/06 tick; actual bars sit about 00:00 to 07:00. If the bars do not narrow, the fallback is explicit NULL rows in the four bar queries, decided then.

## Out of Scope

- Any backfill or fallback estimate for 4 December or earlier days.
- What the queries select, the lock writer, and both outdoor lines (they stay at local midnight).
- Recentring the pair on the day (06:00 and 18:00 anchors) and per-day axis labels.

## Further Notes

- Measured 5 December 13:10 UTC: query D returns 5 to 11 December at 12:00 London, 5 December 21.146 kWh; the screenshot places its bar 1.5 days after the 12/04 tick, about 14 hours wide.
- The narrowing relies on Grafana 10.4's null handling as read from its source; it has not been rendered before import because there is no local Grafana and the Pi's Grafana was not reachable to the agent.
