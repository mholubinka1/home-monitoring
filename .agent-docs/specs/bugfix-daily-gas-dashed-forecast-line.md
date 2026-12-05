# Daily Gas: the dashed outdoor forecast joins the solid observed mean

## Problem Statement

On the heating dashboard's Daily Gas and Outdoor Temperature panel, the solid outdoor line (the observed daily mean) stops at the last complete day, normally yesterday, and the dashed outdoor forecast line starts at today. The two are separate series, so Grafana draws nothing between yesterday's solid point and today's dashed point: the line has a gap at the seam. The Indoor, Target and Outdoor Temperature panel above has no such gap, because its forecast series starts at the newest real reading.

At the same render check the user also saw 3 and 4 December with no bar at all, and asked for a predicted bar on every past day. Those were looked at in the design session and need no change (see Further Notes).

## Solution

The dashed outdoor forecast starts at the last point the solid outdoor line draws, then continues with the forecast days from today. The two lines meet at that point, the same seam the temperature panel draws.

## User Stories

1. As the householder, I want the dashed outdoor forecast to start exactly where the solid observed mean ends, so that the outdoor temperature reads as one continuous line from past to forecast.
2. As the householder, I want the joining point to be the same value the solid line shows, so that the seam never jumps.
3. As the householder, I want the forecast days themselves (today and the next 6 London days, the latest fetch for each) unchanged, so that only the seam changes.
4. As the householder, I want predicted bars to come from Locked Gas Predictions only, from the lock's deploy on, with no rebuilt predictions for earlier days, so that every predicted past bar is a real morning prediction.
5. As the householder, I accept that a day whose actual gas has not arrived and which has no lock shows no bar until its gas arrives, so that no second kind of prediction is invented for a rare failure the Outage Alert already reports.

## Implementation Decisions

- **Panel query F (outdoor forecast) gains a `latest` anchor**, copying the temperature panel's forecast query: a `latest` CTE yields one point, then `UNION ALL` adds the forecast days.
- **The anchor is query C's last point.** The `latest` CTE computes complete London days exactly as query C does: one reading per hour at the current location, the live reading ranked over the archive, a day kept only when it has a reading for every hour of the London day (23, 24 or 25), and the same observation window (`$__timeFrom() - INTERVAL 2 DAY` to `$__timeTo() + INTERVAL 1 DAY`). Only days before today count, and only the newest such day is kept. It is stamped at that day's London midnight with the mean rounded to one decimal, the same time and value as C's point, so the two lines share it.
- **Today is never the anchor**, because today is forecast. In the last hour of the day, once today's final hourly reading completes it, C draws today while the dashed line still starts at yesterday. That brief overlap is accepted.
- **No age limit on the anchor**, as on the temperature panel: if yesterday is incomplete, the dashed line starts at the newest complete day and draws across the missing day. The solid line still breaks there.
- **The forecast branch is unchanged**: `weather_forecast` means for today to today + 6 London days, the latest fetch per day, stamped at local midnight.
- **The panel's outer `$__timeFilter(time)` still applies** to both branches, so an anchor outside the range is not drawn.
- **Modules touched:** the heating dashboard (`gas-heating-dashboard.json`, Daily Gas panel, target F) and the Grafana queries document (the Daily Gas section's query F and its description, plus the throwaway-copy measurement table). No octopus-app code, no schema change, no deploy: importing the dashboard is enough.

## Testing Decisions

- **The seam is the dashboard JSON**, read the way the existing Daily Gas tests read it. The tests assert the panel's external contract, not formatting:
  - F's anchor uses C's completeness rule and window and keeps only the newest day before today.
  - The forecast days follow by `UNION ALL`, as before (the existing assertions on the forecast branch stay).
  - The queries document carries the new F verbatim.
- **Modules tested:** the Daily Gas panel tests (`test_grafana_daily_gas_predictions`); the queries-document tests keep checking that every panel query is documented.
- **Prior art:** the structural tests in `test_grafana_daily_gas_predictions` and `test_grafana_heating_panel_windows`. The repo has no harness that runs panel SQL.
- **One-off check:** F is run on a throwaway `mariadb:latest` copy of the weather tables on the Pi (512 MB cap, the live `memory.cnf`, restarted before the query), never on the live database. Record its peak memory, and confirm that its first row equals C's last row and is followed by the forecast days.

## Out of Scope

- Backfilling predictions (hindcasts or locks) for days before the Locked Gas Prediction's deploy on 5 December 2026: the user declined it. Collection starts from the deploy.
- Any fallback prediction for a past day with no lock (a day-ahead fallback lock, or showing the rolling forecast row): the user chose to accept the gap until the day's gas arrives.
- Changes to queries A to E, to the lock writer, or to the temperature panel.
- Render checks 2 to 5 from the dashboard review (#901), which follow the import.

## Further Notes

- **Why 3 and 4 December were empty (measured 2026-12-05 ~01:50 UTC):** actual gas had arrived only up to 2 December (Octopus lags about 1.5 to 2.5 days), `heating_forecast_lock` had no rows (the first lock is the 04:00 run on 5 December), and the rolling forecast is read only from today. Both days fill when their gas arrives. From 5 December every past day has a lock, so it always has at least the predicted bar. It can only be empty when every run that day failed to lock and its gas is still late. The job then stays due and the Outage Alert names it after 2 hours.
- The prior spec, `feature-gas-electricity-dashboard-review`, already ruled out the backfill. This spec records that the decision was revisited on 2026-12-05 and kept.
