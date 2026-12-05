# Gas and electricity dashboard review

## Problem Statement

The final dashboard review finds panels that answer the wrong question or show the wrong span:

- The Local Petrol Price gauge sits on a fixed 100–200 p/L dial, so it says nothing about whether today's price is high or low for recent months, and the price chart has no reference for that either.
- Daily Gas shows a predicted bar only from today on. Octopus's gas arrives about two days late, and the rolling heating forecast is rewritten by the daily 04:00 heating model run, so yesterday's prediction is gone before its actual arrives: the panel shows a gap (nothing for 3 December on the 4th), and a prediction is never seen next to the gas it predicted. It also has no outdoor forecast, unlike the temperatures panel above it.
- Minutes Below Comfort follows the dashboard's 14 days back and 7 ahead, so it shows a week of empty future.
- Daily Cost's Actual line silently changes: a finished day is first estimated from heating-on minutes, then replaced by measured gas, with nothing to tell the two apart.
- Daily Outdoor Temperature Band shows only the dashboard's 3 weeks, too short to see a season.
- The repo's heating dashboard has a different uid from the one imported on the Pi, so importing it would create a second dashboard, and the electricity dashboard on the Pi has hand edits the repo lacks.

## Solution

- The petrol gauge's dial runs from the lowest to the highest price seen in the last 3 months, and the petrol price chart draws that low and high as dashed flat lines.
- octopus-app keeps each day's Locked Gas Prediction: the Heating Model's expected gas for a Local Day as the first successful forecast run of that day left it. Daily Gas draws, for every day, the actual bar and the predicted bar side by side, two thin bars in the day; days whose gas has not arrived show the predicted bar alone. A dashed green line continues the outdoor mean as a forecast for the next 7 days.
- Minutes Below Comfort shows the last 30 days, with no future.
- Daily Cost's Actual is dashed while any of a day's half-hours is still estimated from heating-on minutes, and solid once all are measured.
- Daily Outdoor Temperature Band shows the last 365 days.
- The repo's heating dashboard takes the Pi's uid and title; the electricity dashboard takes the Pi's hand edits. Every panel's SQL is measured on a throwaway copy of the database, then both dashboards are imported once and every panel checked.

## User Stories

1. As the householder, I want the petrol gauge's dial to span the lowest and highest price of the last 3 months, so that the needle shows whether today's price is cheap or dear for the season.
2. As the householder, I want the petrol price chart to draw the 3-month low and high as flat lines, so that I can see each price against that range over time.
3. As the householder, I want each day's gas prediction kept as the first forecast run of that day made it, so that I can judge how good the day's prediction was.
4. As the householder, I want Daily Gas to show a day's predicted gas beside its actual gas as two thin bars, so that I can compare them at a glance, in kWh or pounds.
5. As the householder, I want a day whose gas has not arrived yet to show its predicted bar, so that the panel has no gap between the last actual day and today.
6. As the householder, I want Daily Gas to show the outdoor mean forecast for the next 7 days as a dotted line, like the temperatures panel, so that I can see why the predicted gas rises or falls.
7. As the householder, I want Minutes Below Comfort to show only the last 30 days, so that the panel is not half empty future.
8. As the householder, I want Daily Cost's Actual dashed while it is estimated and solid once measured, so that I know which days' cost may still change.
9. As the householder, I want Daily Outdoor Temperature Band to show the last 365 days, so that I can see the season's shape.
10. As the householder, I want importing the repo's dashboards to update the ones I already have, keeping their links and my hand edits, so that nothing is duplicated or lost.
11. As the householder, I want every panel's SQL measured on a throwaway copy and every panel checked after one import, so that the review neither crashes the Pi's database nor leaves a broken panel.
12. As the maintainer, I want #755 closed, since its panel read a table that no longer exists and the panel was replaced.

## Implementation Decisions

- **Locked Gas Prediction store (octopus-app).** A new table `heating_forecast_lock`, created by Schema Sync: `date` (primary key, Local Day), `model_id`, `forecast_mean`, `effective_temp`, `expected_gas`, `locked_at` (UTC). The mysql client gains `lock_heating_forecast_day(model_id, row, locked_at)`, which inserts the row only when its date has none (a second call for the same date changes nothing), and a reader for tests.
- **When it is written.** In the heating model job, after a successful forecast rewrite, the row for the run's own Local Day (the job's `inputs.today`) is locked if the forecast holds one. The heating model runs once a day at 04:00 local (after the consumption summary), so the 04:00 run locks the day, the same prediction Daily Gas and the Cost Forecast show for today; a failed 04:00 run is covered by its retry at a later Tick that day. The prediction standing at midnight (the previous day's run) is deliberately not the one kept. A run that writes no forecast (no baseload, no weather forecast, no gas days, no usable model) locks nothing. When the forecast it writes has no row for today (the weather forecast for today has not arrived), `refresh` reports it and the Tick step returns NOTHING_TO_DO, so no job_run row is written and the job stays due: each later Tick that day runs it again until the forecast arrives and the day is locked. If that takes past the Overdue threshold the Outage Alert names the job, which is wanted: Daily Gas has no prediction for the day. This covers no weather forecast at all as well as one that starts after today. No baseload, no gas days and no usable model cannot be fixed by a retry that day, so those runs record success as before. `heating_forecast_day`, its replace-all rewrite and its readers (the Cost Forecast) are unchanged. Nothing is backfilled: kept predictions start from the deploy.
- **Daily Gas (gas dashboard, panel 2).**
  - Actual series unchanged, at each day's local midnight.
  - Predicted series (kWh and pounds) read `heating_forecast_lock` for days before today and `heating_forecast_day` for today on, and sit at local midnight plus 12 hours, so with the panel's after-aligned bars actual fills the first half of the day and predicted the second.
  - Pounds mode prices the locked days exactly as it prices today's forecast (agreement and product rate in force on the day, standing charge stacked).
  - A new outdoor forecast series: the latest `weather_forecast` mean per target date, from today for 7 days, at local midnight, green and dashed like the temperatures panel's, on the right axis with the observed outdoor mean.
- **Minutes Below Comfort (panel 4).** Panel time `30d` (last 30 days to now). The query is unchanged.
- **Daily Outdoor Temperature Band (panel 5).** Panel time `365d`. Grafana ends a panel time at now, so the two forecast queries (dotted minimum and maximum from today on) would draw only today; they are removed, with their overrides and the description's sentence about them (decided 2026-12-05). The week ahead shows on Daily Gas's outdoor forecast line and the temperatures panel. The observed query is unchanged and measured over 365 days.
- **Daily Cost: Schedules vs Actual (panel 9).** The actual branch carries each half-hour's `source`; per day, `actual_cost` when every half-hour is `measured`, `actual_estimated_cost` when any is `estimated`, never both. `actual_estimated_cost` is drawn in Actual's colour, dashed, named "Actual (estimated)". The panel description says so.
- **Local Petrol Price (electricity, panel 20).** The query also returns the minimum and maximum `fuel_price_pence_per_litre` over the last 3 months; a "Config from query results" transformation applies them as the gauge's Min and Max. With no price in the window the dial falls back to its current 100–200.
- **Petrol Price vs. Car Charging Price Threshold (panel 21).** A second query returns the 3-month low and high at the panel's start and end times, drawn as two dashed flat lines in the petrol colour on the p/L axis.
- **Dashboard identity.** The gas dashboard file's uid becomes `heating-monitoring` and its title `pi-desktop: heating-monitoring`, matching the Pi. The electricity file takes the Pi's top-row layout and the title "Current Tariff Prices: Today/Tomorrow/Future" for panel 23.
- **Docs.** Both queries documents (`gas-heating-queries.md`, `electricity-queries.md`) carry every changed query and its measured result; the gas schema block lists `heating_forecast_lock`; the glossary gains Locked Gas Prediction (already written).
- **Deploy order.** octopus-app first (Schema Sync creates the table; the next 04:00 run locks the first day), then one import of both dashboards.
- **#755.** Closed as superseded: `heating_hour` was dropped on 2026-11-16 and panel 3 is now Heating Cost per Half-Hour.

## Testing Decisions

- Tests check external behaviour: rows written to the test database, and the dashboard JSON as Grafana reads it.
- **Seam 1, `HeatingModelJob.refresh(now)` against the test database** (prior art: `test_heating_job.py`): the first run of a day locks that day's prediction; a later run that day leaves it, even with a different forecast; the next day's first run locks the next day; a run with no weather forecast for today locks nothing and reports it, and a later run that day locks it; the rolling forecast is still rewritten. The Tick steps test (prior art: the day-ahead step's NOTHING_TO_DO tests) covers a no-forecast run recording no job_run row and the next Tick running it again.
- **Seam 2, dashboard JSON tests** (prior art: `test_grafana_cost_comparison_panel.py`, `test_grafana_dashboards.py`, `scripts/tests/test_grafana_fuel_threshold_panels.py`, `test_grafana_queries_document.py`): the gauge's min/max mapping and fallback; the chart's low and high series; Daily Gas's predicted series reading both tables at +12 hours and the dashed forecast series; the 30d and 365d panel times; Daily Cost's split Actual; the uid and title; each changed query present in its queries document.
- **Seam 3, by hand:** each panel's SQL run read-only on a throwaway copy of the database on the Pi (never the live MariaDB, 512 MB cap), recording rows and peak memory; after the import, every panel of both dashboards checked to render.

## Out of Scope

- Backfilling Locked Gas Predictions for days before the deploy.
- Changing how the Heating Model forecasts, or the Cost Forecast.
- Panels not named here, beyond the render check.
- Running panel SQL in automated tests.

## Further Notes

- Fuel price history starts on 2026-11-03, so "3 months" covers about a month until February.
- The repo is public: no real schedule times in tests or docs.
