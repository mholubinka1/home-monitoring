# Home Monitoring

Data-gathering containers that poll household energy and heating sources and persist them to a shared MariaDB database for downstream Grafana dashboards.

## Language

### Octopus Energy Domain

**MPAN**:
Meter Point Administration Number — the unique identifier for an electricity meter point.
_Avoid_: electricity meter ID, meter number

**MPRN**:
Meter Point Reference Number — the unique identifier for a gas meter point.
_Avoid_: gas meter ID, meter number

**Meter Point**:
The abstract connection point for a fuel supply, represented in code as `Electricity` or `Gas`, both subclasses of `Meter`.
_Avoid_: meter, supply point

**Agreement**:
A tariff contract period held against a meter, carrying a tariff code, product code, validity dates and price history.
_Avoid_: contract, plan

**Tariff Code / Product Code**:
Octopus's identifiers for a pricing plan; the product code is derived from the tariff code by regex.
_Avoid_: plan ID, rate code

**Tariff Type**:
The classification of a pricing plan — `variable`, `economy7`, `agile`, `fixed`, `prepay` or `go`. Only `economy7`, `agile` and `go` (a tariff code containing `-GO-`, e.g. Octopus Go `GO-VAR-22-10-14`) are currently detected in code.
_Avoid_: plan type, rate type

**Agile**:
Octopus's half-hourly dynamic electricity pricing tariff, detected via tariff code containing `AGILE`. Its rates are stored through the same generic path as every other product (see `PricingRetriever`), and a dedicated Agile cost forecast is still unbuilt (see Cost Forecast).
_Avoid_: dynamic tariff, agile octopus

**Octopus Go**:
Octopus's time-of-use electricity tariff: a cheap unit rate in a fixed overnight window (00:30–05:30 local time), published as two multi-hour `product_rate` windows per day rather than Agile's half-hourly slots.
_Avoid_: time-of-use tariff (too generic), off-peak tariff

**Standing Charge**:
The fixed daily charge component of a tariff. Modelled in `Price`/`Rate` and persisted per product/region in the `product_rate` table by `PricingRetriever`.
_Avoid_: daily charge, base fee

**Unit Rate**:
The per-kWh price component of a tariff. Same storage path as standing charge.
_Avoid_: price per unit, rate

**Consumption**:
A single metered usage record for a time interval: raw value, unit, and an estimated kWh figure.
_Avoid_: usage, reading

**Estimated kWh (`est_kwh`)**:
Consumption normalized to kWh. For gas this applies a volume correction factor (1.02264) and calorific value (39.5) to convert from m³.
_Avoid_: normalized usage, kwh value

**Region Code / GSP**:
The Grid Supply Point code for a geographic distribution zone, looked up from postcode; required to select region-specific tariff pricing.
_Avoid_: zone, area code

**Account**:
An Octopus Energy account — holds an account number, address and postcode, and can have multiple meters.
_Avoid_: customer, user

### Data Storage

**`home_monitoring` database** (formerly `octopus`):
The single shared MariaDB database for `octopus-app` and `hive-app`, holding both apps' tables plus the cross-app `job_run` and `account_postcode` tables owned by `common`. The heating forecast uses `weather_forecast_hour` and `heating_schedule` (hive-app) and `thermal_model`, `room_forecast_interval` and `room_forecast_slot` (octopus-app). It was renamed from `octopus` on 2026-10-01 ([ADR-0022](adr/0022-single-shared-home-monitoring-database.md)); models keep the literal `schema="octopus"`, which [ADR-0025](adr/0025-schema-translate-map-for-config-driven-mariadb-schema.md) translates to the configured database name at query time.
_Avoid_: octopus database (the old name), the database, mysql db

**schema** (as in `schema_translate_map`, `__table_args__ = {"schema": ...}`):
In this codebase `schema` is a synonym for database, since MariaDB has no schema/database distinction. It is unrelated to Schema Sync.
_Avoid_: schema (unqualified, when the reader might mean Schema Sync instead) — prefer "the `schema=` value" or "the database"

**Schema Sync**:
The additive-only reconciliation each app's MariaDB client runs on startup: it creates missing tables, columns and indexes, diffed against that app's own models, and never drops or alters existing ones. The mechanism lives in `common` ([ADR-0005](adr/0005-additive-only-schema-sync.md), [ADR-0022](adr/0022-single-shared-home-monitoring-database.md)).
_Avoid_: migration, schema migration (this project deliberately has no versioned migration tool)

**InfluxDB (legacy)**:
A former time-series store, described historically in the README; its implementation (`app/_deprecated/`) has been removed entirely — MariaDB is, and has been, the only active sink.
_Avoid_: the time-series DB (when referring to the current system)

**Local Day**:
The calendar day in the configured timezone (default `Europe/London`), used for every day-bucketed cost, consumption and weather figure. Raw `consumption.period_from`/`period_to` are UTC, so bucketing converts first (`common.local_day` in app code, `CONVERT_TZ` in Grafana queries), and the apps and dashboard must share one zone ([ADR-0010](adr/0010-local-day-bucketing-python-vs-sql.md)).
_Avoid_: UTC day, calendar day (when the raw UTC date is meant instead)

**Day Completeness**:
A strictly past Local Day must have its expected half-hourly `consumption` rows (48, or 46/50 on clock-change days) before its total is final, since settlement can lag more than 24 hours ([ADR-0009](adr/0009-day-completeness-guard-standing-charge-fallback.md)).
_Avoid_: data lag, settlement delay (when referring to the guard itself, not the underlying cause)

**Consumption Summary**:
The `daily_consumption_summary` table: a pruning-exempt daily aggregate of raw `consumption` per energy and Local Day, with `half_hour_count` recording how many readings sit behind each total. Populated by the daily `update_consumption_summary` job (re-summarising the trailing 14 days) and by the `yearly_comparison_backfill` at startup, which fetches what the API still serves without writing raw `consumption` ([ADR-0027](adr/0027-consumption-requests-use-descending-order.md)).
_Avoid_: daily total, consumption rollup

**Yearly Comparison**:
The pair of Grafana panels — monthly total over the trailing 12 months, and a week-over-week year-on-year change by ISO week — both reading `daily_consumption_summary`. The weekly panel only compares ISO weeks with all 7 days present, so partial current or boundary weeks don't skew the change.
_Avoid_: annual comparison, YoY chart

**Retention Window**:
The 45-day period after which `DataPruner` deletes raw `consumption` and `product_rate` rows, run daily only after the consumption summary has succeeded in the same cycle. `agreement` rows and derived tables such as `cost_forecast` and `daily_consumption_summary` are never pruned ([ADR-0003](adr/0003-90-day-data-retention.md)).
_Avoid_: data expiry, TTL

### Scheduling and Retrieval

**Startup Backfill**:
The historical consumption retrieval run on every process start, bounded by `retention_days`; its last-retrieved watermark is in memory only, so it re-runs in full on each restart.
_Avoid_: initial sync, bootstrap, one-time sync

**Consumption Backfill Job**:
A daily job (`consumption_backfill`, `DAILY_JOB_TIME`) that re-runs the full-window consumption retrieval, so gaps that fell behind the refresh cursor self-heal; the consumption summary, heating model refresh and pruning follow in the same run ([ADR-0011](adr/0011-periodic-consumption-backfill-full-window-reuse.md)).
_Avoid_: gap filler, consumption repair job

**Refresh Loop**:
The recurring poll of the Octopus API on the configured `refresh_interval_hours`, run by the Tick in octopus-app ([ADR-0045](adr/0045-one-tick-with-a-single-worker-drives-octopus-apps-jobs.md)).
_Avoid_: polling loop, cron job

**Tick**:
An app's single wall-clock loop, firing at :05, :15, :25 and so on each hour, that decides which jobs are due and hands them, in a fixed order, to the Worker; it replaces the separate per-job timers ([ADR-0045](adr/0045-one-tick-with-a-single-worker-drives-octopus-apps-jobs.md)). octopus-app runs all its jobs on it; hive-app runs only its weather jobs on it, and keeps its own fast timers for the heating poll, presence and watchdogs.
_Avoid_: heartbeat, scheduler loop

**Due Time**:
The wall-clock moment a job becomes due, e.g. each hour for the hourly jobs or 04:00 for the daily chain; a job runs at the first Tick at or after its latest Due Time unless it has already succeeded since then, so a restart does not move it.
_Avoid_: next run, schedule time

**Worker**:
The one background thread that runs the Tick's ordered list of due jobs, one at a time; while it is busy, a Tick is skipped ([ADR-0045](adr/0045-one-tick-with-a-single-worker-drives-octopus-apps-jobs.md)).
_Avoid_: job thread, executor

**Overdue Job**:
A Tick job (octopus-app's, or hive-app's weather jobs) whose Due Time as it stood 2 hours ago still has no success (an hourly job failing since 10:00 is Overdue at 12:05), whether its attempts are failing or being skipped. The Day-Ahead Forecast counts as due at 00:00 local.
_Avoid_: stale job, failing job (a single failure is not Overdue)

**Outage Alert**:
The ntfy.sh message an app with a Tick (octopus-app, hive-app) sends, under its own name, while one or more of its jobs are Overdue Jobs: one push per outage listing each Overdue Job as failing, skipped or not run with its latest error, a reminder every 3 hours, and a recovered notice with the outage length when none is left. A missed Day-Ahead Forecast is pushed once and never reminded on its own. Nothing is sent during quiet hours. It cannot fire while the app itself is stopped or hung ([ADR-0046](adr/0046-octopus-app-alerts-once-per-outage-when-a-tick-job-is-more-than-2-hours-overdue.md)).
_Avoid_: job alert, Tick alert, alert (too general)

**`ConsumptionRetriever`**:
Orchestrates paginated consumption retrieval from Octopus and writes it to MariaDB, tracking the last-retrieved timestamp per energy type.
_Avoid_: consumption service

**`PricingRetriever`**:
Orchestrates syncing agreements, the product catalogue, the account's own product rates, and comparison rates for every other available product, writing all of it to MariaDB via `PricingSource`.
_Avoid_: pricing service

**`MonitoringClient`**:
The top-level facade wiring the Octopus API client and MariaDB client together; holds account and meter state for a run.
_Avoid_: app client, main client

**Job Run**:
A logged execution record (job name, status, timestamp) for each scheduled job, used to drive the dashboard's health and staleness panel.
_Avoid_: job log, task run

### Cost and Forecasting

**Billing Period**:
The monthly window Octopus's Electricity and Gas charges cover, day X to day X-1 of the next month (the 5th to the 4th for this account), anchored on the consumption start of the charges in the latest statement that has any and rolled forward whole months to today. A statement's own from/to dates follow its issue date and drift, so they are only a fallback ([ADR-0049](adr/0049-the-billing-period-is-anchored-on-the-charges-consumption-start.md); see `.agent-docs/research/octopus-billing-period-api.md`).
_Avoid_: billing cycle, invoice period

**Product / Product Rate**:
`Product` is Octopus's public catalogue entry for a tariff plan, distinct from `Agreement` (the account's actual contract). `Product Rate` is a product's unit rate and standing charge for a region and time period, stored uniformly for every product so actual cost and the price-curve panel read from the same table.
_Avoid_: tariff (when referring to the public catalogue rather than the account's own agreement)

**Actual Cost**:
Cost computed from real consumption × the real rates charged (`consumption` ⋈ `agreement` ⋈ `product_rate`), covering yesterday's cost and this Billing Period's cost so far.
_Avoid_: spend, actual spend

**Cost Forecast**:
A projection of total cost for the current Billing Period: actual cost to date plus the remaining days, using the Heating Model's expected gas for gas and, for Agile, the latest persisted Agile forecast tiled beyond its horizon. For Octopus Go each remaining half-hour is priced individually at its covering agreement's rate; past gap days with missing rates are still written, flagged with Estimated Rates.
_Avoid_: price forecast (that term refers to the underlying Agile price data, not the derived cost projection)

**Estimated Rates**:
The rates used to price a past gap day whose published rates are missing or incomplete: the time-weighted average of that day's own published segments, or else the nearest earlier fully published day's rates under the same agreement. At most 3 days per energy per refresh; beyond that the refresh fails ([ADR-0026](adr/0026-missing-published-rates-on-a-past-gap-day-are-estimated-and-flagged.md)).
_Avoid_: fallback rates, guessed rates

**Agile Predict**:
A third-party public service (`agilepredict.com`, backed by a Fly.io app) providing a hard-capped 14-day-ahead Agile price forecast per GSP region via `GET https://agilepredict.com/api/{region}/`, with no authentication. It is the primary source for the Agile Forecast Refresh job, consumed as an external API rather than reimplemented ([ADR-0002](adr/0002-agile-predict-forecast-dependency.md)).
_Avoid_: the forecast API, prediction service

**x2r.uk**:
A second third-party hobby forecast service (`api.x2r.uk`, independently hosted), providing a ~14-day-ahead Agile price forecast per GSP region, used as the Agile Forecast Refresh job's fallback when Agile Predict fails. Its naive timestamps are read as Europe/London, and it has its own client and mapping into `AgileForecastReading` ([ADR-0002](adr/0002-agile-predict-forecast-dependency.md)).
_Avoid_: the fallback API, backup forecast

**Agile Forecast Refresh**:
The hourly job that fetches Agile price forecast readings (Agile Predict first, x2r.uk on failure) and upserts them into `agile_forecast`. It runs independently of the Cost Forecast, so a forecast-source outage does not block the cost projection.
_Avoid_: forecast sync, price forecast job

**Cheap Window**:
The cheapest contiguous block of a given duration (30min/1h/2h/3h/4h/6h) within the next few days of half-hourly rates, computed live at query time rather than stored.
_Avoid_: best time to use power, price dip

**Tariff Projection**:
Half-hourly unit rates for the current non-Agile electricity tariff beyond its last published rate, each taken from the same local clock time on the latest fully published day.
_Avoid_: tariff forecast, estimated rates (that is a past-day cost term)

### Gas Heating Model

**Degree-day**:
A measure of how much heating a day needed: how far its temperature fell below a base temperature, summed over a period. The Heating Model uses a learned Heating Threshold on the Effective Temperature instead of a fixed base.
_Avoid_: HDD (unexplained)

**Effective Temperature**:
The temperature the Heating Model uses for a day, `(1 - w) * today + w * yesterday`, with `w` fitted from the data to capture thermal memory. It needs a complete day of weather ([ADR-0029](adr/0029-weather-history-backfilled-hourly-deduplicated-and-labelled-by-source.md)).

**Heating Model**:
The learned relationship between weather and daily gas, `gas = baseload + slope * max(0, threshold - effective temperature)`, fitted over a rolling 12 months and refitted weekly by octopus-app, which also projects 7 days ahead. The cost forecast and gas dashboard read its tables ([ADR-0030](adr/0030-learned-heating-model-and-its-adoption-by-the-cost-forecast.md)).
_Avoid_: regression (the older fixed-threshold method)

**Locked Gas Prediction**:
A Local Day's expected gas from the Heating Model as the first successful forecast run of that day left it, kept once and never changed, so the gas dashboard can show it beside the day's actual gas when that arrives.
_Avoid_: day-ahead forecast (the room model's midnight cost forecast)

**Baseload**:
The gas used on a day with no heating (hot water and cooking), measured as a trailing 120-day moving average from warm days, interpolated across winter gaps and held flat at the ends. Away days (gas below about a third of baseload) are excluded from the fit.

**Heating Threshold**:
The effective temperature below which the Heating Model says heating is needed, learned from the data (about 12.6 C on the prototype, not the 15.5 C first assumed).

**Complete Gas Day**:
A Local Day with a gas total above zero and every expected half-hour reading (46, 48 or 50 on daylight-saving days), judged from the reading count stored with `daily_consumption_summary`. Partial and missing gas days are excluded, never filled in, because the Octopus API reports zero or no data for about 13% of days since 2024-10-09.
_Avoid_: zero day (a stored zero means missing data, not zero use)

**Gas Cost Forecast**:
The extension of `cost_forecast` to gas, distinguished by an `energy` column ([ADR-0016](adr/0016-energy-column-on-cost-forecast.md)). The projected total adds each remaining day's standing charge to its expected gas from the latest usable Heating Model's forecast days; days without a usable model fall back to average daily consumption ([ADR-0023](adr/0023-gap-filled-days-get-an-estimated-variable-cost.md)).
_Avoid_: heating cost model, gas forecast (ambiguous with Weather Forecast)

**Gas Heating Dashboard**:
The second Grafana dashboard (`data/grafana/gas-heating-dashboard.json`, queries in `data/grafana/mariadb/gas-heating-queries.md`), separate from the electricity dashboard and in London time. After the 2026-11-02 review it had six chart panels; it has since gained the heating plan and room model chart, a table of today's schedule slots (the one table) and a 30-day chart of daily cost under the current schedule, the Comfort Plan and what actually happened.
_Avoid_: heating dashboard (ambiguous with the Hive app)

**Heating Interval**:
One span of actual heating, a half-hour to match the gas meter, stored with its own start and end: minutes on, heating kWh and cost at the gas unit rate (no standing charge), and whether the kWh is measured or estimated ([ADR-0033](adr/0033-hourly-heating-cost-learns-a-hot-water-baseline-and-the-boilers-effective-kw.md), [ADR-0036](adr/0036-room-model-times-at-two-minutes-learns-at-ten-and-has-a-warm-up-delay.md)). It replaces the Heating Hour.
_Avoid_: boost cost (boost is only one way heating comes on), heating hour (the old hourly row)

**Hot-Water Baseline**:
The typical gas used in a half-hour of the day with no heating on, learned from the last 28 days and subtracted from measured gas in heating half-hours.

**Effective Boiler kW**:
The gas the boiler draws per hour of heating-on time, averaged over a whole Heating Run, learned from measured Heating Intervals. It prices the room forecast, and Heating Intervals when Warm-up and Steady kW have too little evidence.

**Heating Run**:
An unbroken stretch of thermostat demand. A single missed or OFF poll inside it does not end it.
_Avoid_: heating period, burn

**Warm-up kW**:
The gas the boiler draws per hour in the first 20 minutes of a Heating Run, while the radiator water is still cold, learned from measured Heating Intervals.
_Avoid_: start kW, peak kW

**Steady kW**:
The gas the boiler draws per hour after a Heating Run's first 20 minutes, once the boiler has turned itself down, learned alongside Warm-up kW.
_Avoid_: late kW, modulated kW

**Heating Estimate**:
The heating kWh that Warm-up and Steady kW (or the Effective Boiler kW) give a Heating Interval. It is kept, frozen at its last value, once measured gas arrives, so estimate and actual can be compared.
_Avoid_: estimated kWh (that is metered gas converted to kWh)

### Thermal Model and Comfort

**Comfort Temperature**:
The room temperature the Comfort Plan holds, in half degrees: it rises 0.5 °C after a second Held Boost inside a Raise Window and falls 0.5 °C after 3 Quiet Days, never below a hardcoded 16 °C. It replaced the boost median of ADR-0034, which could only rise once the room was held at it ([ADR-0040](adr/0040-comfort-temperature-steps-half-a-degree-on-held-boosts-and-quiet-days.md), [ADR-0048](adr/0048-the-comfort-temperature-rises-only-on-a-second-held-boost-within-three-days.md)).
_Avoid_: comfort target, target temperature (the thermostat's setting)

**Boost Start**:
The first thermostat reading of a boost, more than 10 minutes after any earlier boost reading.

**Held Boost**:
A Boost Start inside the Comfort Window while the room was being held at the Comfort Temperature and was no more than 0.5 °C below it, however warm. It is the evidence that the Comfort Temperature may be too low: it sets the Quiet Day count back to 0, and opens a Raise Window or, inside one, raises the Comfort Temperature.

**Raise Window**:
The Local Day of a Held Boost that raised nothing and the 2 Local Days after it, in which a second Held Boost raises the Comfort Temperature and closes the window. A Local Day raises at most once; a Held Boost after that day's raise opens a fresh window ([ADR-0048](adr/0048-the-comfort-temperature-rises-only-on-a-second-held-boost-within-three-days.md)).

**Quiet Day**:
A Local Day on which, for at least 2 hours of the Comfort Window, the Comfort Schedule was in force, someone was home and the room read no more than 0.5 °C above the Comfort Temperature, and no boost was started in the window; readings while the thermostat was offline, or with no room temperature, count for neither. It is the evidence that the Comfort Temperature is warm enough; a day that is neither counts for nothing.

**Heating Day**:
A Local Day on which the heating was on at least once, by schedule or boost.

**Counted Hour**:
A London clock hour in which the heating was on at least once in the 365 days before a Local Day. Only minutes in counted hours can count as below comfort.

**Comfort Day**:
One Local Day's stored comfort figures: its Comfort Temperature, its Counted Hours and the minutes the room was more than 0.5 °C below comfort in them, outside No One Is Home. A finished day is settled once, after its Comfort Window has closed, and never restated.

**Thermal Model**:
The five learned numbers describing how the room warms and cools, fitted on 10-minute changes: loss per degree above outdoors, gain per hour of heating, the gain carried into the next 10 minutes, sunshine gain and a constant gain, plus the Warm-Up Delay ([ADR-0035](adr/0035-room-forecast-and-comfort-plan-come-from-a-small-learned-thermal-model.md), [ADR-0036](adr/0036-room-model-times-at-two-minutes-learns-at-ten-and-has-a-warm-up-delay.md)).
_Avoid_: heating model (that is the daily gas model)

**Warm-Up Delay**:
The time between the thermostat calling for heat and the room responding, learned at each refit as the shift of the heating record, in 2-minute steps, that fits the readings best. When it cannot be learned the last learned value carries on.
_Avoid_: lag, dead time, pre-heat (the Comfort Plan's early start, which includes the delay)

**Heating Start**:
The heating coming on after at least 30 minutes off. A Warm-Up Delay is learned only from a window with at least 10 of them.
_Avoid_: Boost Start (a boost only)

**Backtest**:
A replay of each of the last 14 days by a Thermal Model fitted only on data before that day; its average and worst error decide whether the model is usable.

**Room Forecast**:
The predicted room temperature to the end of tomorrow, run forward in 2-minute steps and stored every 10 minutes, twice: under the Hive schedule as programmed and under the Comfort Plan.
_Avoid_: indoor forecast, temperature forecast (ambiguous with Weather Forecast)

**Day-Ahead Forecast**:
The Room Forecast for a local day calculated at that day's midnight from the room as it then was, under the Hive schedule as programmed (never a hold or OFF in force) and under the Comfort Plan, so each day can be compared with what happened. When no calculation succeeds by 01:00, the last forecast made before midnight stands in, if one exists.

**Forecast Inputs**:
Everything a Room Forecast starts from as at one instant: the Thermal Model, the newest reading, weather, boiler power, gas rates, the weekly schedule, the thermostat's hold, the Comfort Temperature and the stored plan slots. When one it cannot do without is missing or stale, it is instead the reason the forecast cannot start.
_Avoid_: forecast context, inputs bundle

**Forecast Scenario**:
One way the room could go over the horizon: Current (the Hive schedule, or the thermostat's hold while one is in force) or Plan (the Comfort Plan). From the Forecast Inputs it yields its live line, its Day-Ahead Forecast and its slots, or the reason it is skipped.
_Avoid_: scenario run, forecast mode

**Comfort Plan**:
The least heating that keeps the room at the Comfort Temperature throughout the Comfort Window, including the pre-heat. It switches on and off on 2-minute marks, the thermostat's reading interval. Once the Comfort Schedule is enabled it is written to Hive; until then it is advice only.
_Avoid_: recommended schedule, optimised schedule

**Comfort Schedule**:
The Hive schedule hive-app writes from the Comfort Plan for today's and tomorrow's weekdays: the Comfort Temperature from the pre-heat start to the Comfort Window's close (23:59 for a close at or after midnight), then the Away Temperature; a window running past midnight opens the next day with the Comfort Temperature at 00:00 until its close ([ADR-0041](adr/0041-comfort-windows-are-set-per-weekday-and-may-run-past-midnight.md)). Otherwise, like Hive's own days, a written day has no entry at 00:00, so before its first entry Hive holds the previous day's last setting. It replaces the household's hand-set schedule.
_Avoid_: autonomous schedule, smart schedule

**Comfort Window**:
The configured hours the Comfort Plan keeps comfortable, set per weekday; an end at or before the start is the next morning. By default 07:30 to 23:00 Monday to Thursday, 07:30 to 00:30 on Friday, 08:30 to 00:30 on Saturday and 08:30 to 23:00 on Sunday. Its whole span, including the part after midnight, is the evidence of the day it opened on ([ADR-0041](adr/0041-comfort-windows-are-set-per-weekday-and-may-run-past-midnight.md)). Distinct from Counted Hours, which are learned.

### Hive and Weather

**Heating Status**:
hive-app's poll of the Hive thermostat via the community `apyhiveapi` library (no official Hive API exists), storing current and target temperature, mode, state, boost and the now/next/later schedule every 120 seconds. `state` is thermostat demand (current below target), not boiler firing; the nullable `working` flag is the thermostat's own report and is unverified.
_Avoid_: thermostat status, Hive state

**Thermostat Poll**:
One stored Heating Status row as octopus-app reads it: room and target temperature, mode, state, boost and Hive Online, never the schedule.
_Avoid_: heating poll, comfort poll, status tuple

**Heating On**:
A Thermostat Poll whose state is ON or whose boost is active, offline polls included. Heating Intervals and the thermal model count it alone; the comfort rules count it only on an Evidence Poll.
_Avoid_: boiler firing (state is thermostat demand), heat on demand

**Evidence Poll**:
A Thermostat Poll whose Hive Online is not false (older rows with none count). An offline poll repeats stale values, so the comfort rules never count it.
_Avoid_: reachable poll (Heating Unreachable also counts mode OFF)

**Weekly Schedule**:
Hive's full seven-day heating schedule as programmed, stored by hive-app one row each time it changes. The schedule stored with each Heating Status poll is only the now, next and later slots. Both apps read and write it through `common.weekly_schedule`, which holds its midnight and clock-change rules.

**Plan Slot**:
One Comfort Plan slot: the local day its Comfort Window opened on, its start and end as stored instants, and its target. A slot running past midnight still belongs to its opening day. octopus-app stores them in `room_forecast_slot`; hive-app writes them into the Comfort Schedule.
_Avoid_: plan row, schedule slot (a Weekly Schedule entry)

**Waking-Hours Indoor Average**:
The Daily Outdoor Temperature Band's indoor line: the mean `current_temp` of Heating Status polls between the dashboard's Wake Up and Bedtime hours (defaults 7 and 23, London time), plotted only when at least 80% of the expected polls exist.
_Avoid_: average indoor temperature (ambiguous with the all-day mean)

**Hive Data Lost Notification**:
The ntfy.sh message hive-app sends when the newest `heating_status` row is more than 30 minutes old, checked every minute. It repeats every 3 hours while data is missing, followed by a recovered notice; nothing is sent during quiet hours. Recovery from a genuine re-authentication failure is operator-run via `python -m hive_app.login` ([ADR-0031](adr/0031-hive-data-lost-alert-replaces-the-reauth-alert.md)).
_Avoid_: re-auth alert (removed), alert (too general)

**Presence Signal Lost Notification**:
The ntfy.sh message hive-app sends when the open Presence Period has been Presence Unknown for more than 30 minutes, checked every minute. It repeats every 3 hours, followed by a restored notice; nothing is sent during quiet hours. Not built without ntfy configured. Separate from the 03:05 warning, a log line only, written when the open period is No One Is Home.
_Avoid_: alert (too general)

**Weather Observation**:
Recent and historical hourly outdoor readings from Open-Meteo at the Weather Location, stored per source, location key and hour so a re-written hour updates its row. Earlier history from 2024-07-24 is backfilled from Open-Meteo's archive and labelled `open-meteo-archive` ([ADR-0029](adr/0029-weather-history-backfilled-hourly-deduplicated-and-labelled-by-source.md)).
_Avoid_: weather data (ambiguous between the two)

**Weather Forecast**:
Upcoming days' predicted max temperature and (nullable) min and mean temperatures, fetched hourly from Open-Meteo and feeding the Heating Model's forecast days.

**Hourly Weather Forecast**:
hive-app's stored Open-Meteo forecast of temperature and sunshine for each of the coming hours, beside the daily Weather Forecast.

**Weather Location**:
The coordinates hive-app's weather jobs poll. Explicit `location` config always wins; otherwise it is derived from the Account Postcode (geocoded via postcodes.io), falling back to IP geolocation, and cached in `weather_location` ([ADR-0028](adr/0028-weather-location-derived-lazily-from-account-postcode.md)). Every reading is stored under a location key (coordinates rounded to two decimals, never the postcode), so a changed location starts a new series.
_Avoid_: household location (implies a user-entered setting)

**Account Postcode**:
The Octopus account's property postcode, written by octopus-app to the one-row `account_postcode` table in `common` and read by hive-app to derive the Weather Location. octopus-app is its only writer.

**Presence-Based Heating Control**:
Turning the heating down while No One Is Home and back up when someone returns, decided from household phones seen on the home network. It is control (writing to Hive), not passive data-gathering. Hive's own geofencing is not used: `apyhiveapi` does not expose it.
_Avoid_: smart heating, occupancy detection

**Phone**:
A device on the home network whose activity counts as someone being home: one the Phone Rule calls a phone, or one whose hostname is configured as a phone, unless its hostname is configured as ignored. Guests' phones count.
_Avoid_: household device, client (Pi-hole's word for any device)

**Phone Rule**:
The fixed, ordered test that calls a device a phone from Pi-hole's record of it: a randomised MAC address, then words in its hostname (exclusions such as tablet or watch first, then phone words and brands). The same MAC and hostname always give the same answer.

**No One Is Home**:
The state once no Phone has made a DNS lookup within 10 minutes (configurable). Its opposite, **Someone Is Home**, holds while any Phone has ([ADR-0043](adr/0043-presence-comes-only-from-phones-dns-lookups-within-ten-minutes.md)). A Phone at home on mobile data can read as away; Pi-hole's last-seen time is never used, since it stays fresh after a Phone leaves. Boosts never change it, since a boost can be started from outside the house.
_Avoid_: away, empty house, unoccupied, Last Seen (retired by ADR-0043), Away Delay (retired by ADR-0042)

**Presence Unknown**:
The state while Pi-hole cannot be read. For its first 10 minutes control keeps the last known state, so a brief Pi-hole restart changes nothing. After that it is treated as Someone Is Home, so a failed signal never keeps the heating down.

**Presence Period**:
One unbroken stretch of Someone Is Home, No One Is Home or Presence Unknown, stored with its start and, once over, its end.

**Away Override**:
The thermostat held in MANUAL mode at the Away Temperature while No One Is Home, replaced by SCHEDULE mode when someone returns. A thermostat that is OFF is left alone, since OFF already heats nothing. The household's Hive schedule is never edited by it.
_Avoid_: away schedule, holiday mode (Hive's own feature, not used)

**Away Temperature**:
The configured target held outside the Comfort Window by the Comfort Schedule, and throughout by the Away Override; 10 °C by default. Not 7 °C: that is Hive's frost protection, which the Hive app shows as "Off".
_Avoid_: frost temperature, setback

**Hive Online**:
Whether Hive reports the heating product as reachable (`props.online`). While it is offline, Hive's cloud accepts and echoes a write but the thermostat never receives it, so hive-app writes nothing.
_Avoid_: connected, available

**Heating Unreachable**:
A spell of stored polls in which Hive reports the heating product offline or in mode OFF, so the Comfort Schedule can't take effect. Once it lasts 30 minutes, with the Comfort Schedule on, hive-app sends an ntfy alert, repeated every 3 hours, and one notice when it ends.
_Avoid_: heating down, Hive outage (that is Hive data lost)

**Hands Off**:
The live Heating Status with a boost running or mode OFF, which hive-app's presence control never overrides. Unlike Heating Unreachable, it counts a boost and not an offline thermostat.
_Avoid_: leave alone, reachable

**Sent Week**:
A Comfort Schedule week posted to Hive and not yet seen by a later poll. It is resent at every poll while Hive is online, becomes applied when a poll reads that exact week, and is marked not verified (once) after 15 minutes without it.
_Avoid_: pending write, unverified write

### Repository and Containers

**Home Monitoring**:
This repo, renamed from `octopus-monitoring` now that it hosts more than one data-gathering container. It holds `apps/` (deployable containers), `libs/` (`common`), `data/` (Grafana, MariaDB) and `deployments/`.
_Avoid_: octopus-monitoring (only the pre-rename name)

**Data-Gathering Container**:
An independently deployable service under `apps/` that polls one external data source and persists it to the shared `home_monitoring` database.
_Avoid_: app, service (ambiguous once more than one container exists)

**`common`**:
The shared library package (`libs/common/`) both apps depend on, imported as `common` but installed as `monitoring-common`, holding logging setup, MariaDB plumbing, Schema Sync and the cross-app `job_run` and `account_postcode` tables. It is not deployable, and app-specific logic stays in each app ([ADR-0020](adr/0020-shared-common-library.md)).
_Avoid_: utils, shared (ambiguous outside this glossary entry)

**Combined Compose File**:
`deployments/docker-compose.yml`, which `include:`s the three per-app compose files and is kept in sync by hand with the Pi's live stack, which is what actually runs (see #585).
_Avoid_: the compose file (ambiguous once four compose files exist)

**Container Naming Pattern**:
A container's compose service name, `container_name` and host directory under `/mnt/media/pi-media/containers/` are the same string (`octopus-app`, `hive-app`, `home-monitoring-db`), pinned by `scripts/tests/test_deployment_layout.py` ([ADR-0015](adr/0015-pi-media-per-container-bind-mounts.md)).
_Avoid_: energy-monitor, energy-monitor-db, the `mariadb` service (retired names)

**octopus-app**:
The Octopus Energy data-gathering container, at `apps/octopus-app/octopus_app/`.
_Avoid_: the app, main app (ambiguous once `hive-app` exists)

**hive-app**:
The data-gathering container for British Gas Hive heating data and outdoor weather, at `apps/hive-app/hive_app/`. Scoped to heating only, since no hot water, plugs, lights or sensors exist on the account. It also reads Pi-hole to decide whether Someone Is Home, and is the only writer to Hive.
_Avoid_: hive (ambiguous with Apache Hive)
