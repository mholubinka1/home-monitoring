> Work complete — PR ready to merge.

# Issues: feature-gas-electricity-dashboard-review

## Keep each day's Locked Gas Prediction

**GitHub issue**: #897

**Blocked by**: None

**User stories**: 3, 5

### What to build

octopus-app's heating model job keeps each Local Day's expected gas as the first successful forecast run of that day left it, in a new `heating_forecast_lock` table created by Schema Sync and written only when the day has no row yet. The rolling `heating_forecast_day` and its readers are unchanged; nothing is backfilled.

### Acceptance criteria

- [x] Given a usable model and a forecast for today, when the first heating-model run of the day succeeds, then today's prediction is stored in `heating_forecast_lock` with its model and lock time.
- [x] Given today's prediction is already locked, when a later run that day forecasts a different amount, then the locked row is unchanged and the rolling forecast holds the new amount.
- [x] Given yesterday's prediction is locked, when the first run of the next day succeeds, then that day is locked too and yesterday's row is kept.
- [x] Given the first run of the day writes no forecast, when a later run that day succeeds, then that later run locks today's prediction.
- [x] Given the 04:00 run finds no weather forecast for today, when the Tick runs it, then no job_run row is written and the next Tick runs it again.

---

## Daily Gas: predictions beside actuals, and the outdoor forecast

**GitHub issue**: #899

**Blocked by**: #897

**User stories**: 4, 5, 6

### What to build

The gas dashboard's Daily Gas panel draws each day's predicted gas (kWh or pounds) in the second half of the day beside the actual bar in the first half: locked predictions for past days, the rolling forecast from today. A dashed green outdoor forecast line continues the observed outdoor mean for the next 7 days. The gas queries document carries the changed queries.

### Acceptance criteria

- [x] Given the Daily Gas panel, when it is read in kWh or pounds, then the predicted series takes days before today from `heating_forecast_lock` and today on from `heating_forecast_day`, at local midnight plus 12 hours.
- [x] Given the Daily Gas panel, then an outdoor forecast series draws the latest daily forecast mean from today for 7 days, dashed green on the right axis.
- [x] Given the gas queries document, then it carries Daily Gas's changed queries and lists `heating_forecast_lock` in its schema.

---

## Petrol price range on the gauge and the chart

**GitHub issue**: #896

**Blocked by**: None

**User stories**: 1, 2, 10

### What to build

The electricity dashboard's Local Petrol Price gauge takes its dial ends from the 3-month lowest and highest price, and the petrol price chart draws that low and high as dashed flat lines. The file also takes the Pi's hand edits (top-row layout, panel 23's title). The electricity queries document carries the changed queries.

### Acceptance criteria

- [x] Given the Local Petrol Price gauge, when it loads, then its Min and Max come from the 3-month lowest and highest price, falling back to 100 and 200 when none exist.
- [x] Given the petrol price chart, then it draws the 3-month low and high as two dashed flat lines in the petrol colour on the p/L axis.
- [x] Given the electricity dashboard file, then it carries the Pi's top-row layout and the 'Current Tariff Prices: Today/Tomorrow/Future' title.
- [x] Given the electricity queries document, then it carries the two changed queries.

---

## Heating panel windows, split Actual and the Pi's ID

**GitHub issue**: #898

**Blocked by**: None

**User stories**: 7, 8, 9, 10

### What to build

On the gas dashboard, Minutes Below Comfort shows the last 30 days and Daily Outdoor Temperature Band the last 365 days. Daily Cost's Actual is dashed "Actual (estimated)" while any of a day's half-hours is estimated, solid once all are measured. The file takes the Pi's uid and title.

### Acceptance criteria

- [x] Given Minutes Below Comfort, then its panel time is the last 30 days.
- [x] Given Daily Outdoor Temperature Band, then its panel time is the last 365 days.
- [x] Given Daily Cost, when a day has any estimated half-hour, then its cost shows as a dashed 'Actual (estimated)', and when every half-hour is measured, then it shows as the solid Actual, never both.
- [x] Given the gas dashboard file, then its uid is `heating-monitoring` and its title 'pi-desktop: heating-monitoring'.

---

## Measure every panel's SQL safely

**GitHub issue**: #900

**Blocked by**: #899; #896; #898

**User stories**: 11

### What to build

Every changed panel query runs read-only on a throwaway copy of the database on the Pi, never the live MariaDB, with rows and peak memory recorded in the queries documents. The import and render check follow the merge and deploy, in the PR's deploy notes; #755 is closed as superseded.

### Acceptance criteria

- [x] Given a throwaway copy of the database on the Pi, when every changed panel query runs against it, then each returns the expected rows within the memory cap, and the results are recorded in the queries documents.

---
