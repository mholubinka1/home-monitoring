---
status: accepted
---

# The Day-Ahead Forecast is calculated at midnight under the programmed schedule

ADR-0035 kept tomorrow's room forecast rows as the Day-Ahead Forecast, rewritten by each hourly run until midnight. In practice the last run before midnight landed anywhere from 18:13 to 23:57. It also carried the thermostat's state at that moment: the current-schedule forecast holds a MANUAL target or OFF over its whole horizon, so a day frozen during an Away Override was forecast at £0 (2026-11-21, 2026-12-01 and 2026-12-02). On 2026-12-01 the heating actually cost £0.94. The Daily Cost panel is for understanding the gap between what the schedule was expected to cost and what the heating really cost, so the estimate must not follow what the heating happened to be doing.

So each local day's Day-Ahead Forecast is now calculated as at its own midnight. It starts from the newest thermostat reading at or before midnight. A 10-minute check tries between 00:00 and 01:00 until one calculation succeeds. Its current-schedule scenario always follows the Hive schedule as programmed, ignoring a hold or OFF, and this applies to the fallback too. The live forecast still honours the hold. When no calculation succeeds by 01:00, the last forecast made before midnight (which the hourly runs keep writing for tomorrow) stands. An hourly run never overwrites a day that already has rows calculated at or after its midnight.

## Considered Options

- **A gap when midnight fails.** It would be purer, but the household preferred a slightly earlier forecast to a missing day.
- **Keep the hold in the day-ahead forecast.** It would be truer to what the thermostat would do, but an evening Away hold would then decide a whole next day. Presence changes are part of "what happened", not of the plan.
- **One daily job at 00:00 with retry-with-backoff.** It misses the night entirely if the app restarts after 00:00. The 10-minute check covers that.

## Consequences

- Supersedes the day-ahead freeze rule in [ADR-0035](0035-room-forecast-and-comfort-plan-come-from-a-small-learned-thermal-model.md). The rest of ADR-0035 stands.
- The days stored before this change (2026-11-17 to 2026-12-02) are left as they were, including the three £0 days.
- Since the Comfort Schedule writes the Comfort Plan into Hive, the two day-ahead scenarios are usually the same. They differ only when it is off or fails to write.
