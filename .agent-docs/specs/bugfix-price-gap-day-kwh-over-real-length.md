# Price gap-day kWh over the day's real length

## Problem Statement

When a past day has no consumption rows, the cost forecast estimates that day's kWh and prices it against the day's published rates (ADR-0023). The estimate is spread at 1/24 of the kWh per hour, whatever the length of the local day. On the two clock-change days the priced kWh is therefore wrong:

- **Spring (23 hours):** only 23/24 of the estimate is priced, so the day is under-charged.
- **Autumn (25 hours):** 25/24 of the estimate is priced, so the day is over-charged.

Made-up example: a gap on Sunday 2026-03-29 is estimated at 24 kWh, with every hour published at 20p. The day should cost 480p of variable cost, but it is priced at 460p. Tracked as #884.

## Solution

An estimated gap day prices exactly its estimated kWh, spread evenly over the local day's real length: 23, 24 or 25 hours. The day's total kWh is never scaled by its length.

## User Stories

1. As a household watching the cost forecast, I want a gap on a 23-hour spring clock-change day to price its whole estimated kWh, so that the day is not under-charged (24 kWh at 20p = 480p).
2. As a household watching the cost forecast, I want a gap on a 25-hour autumn clock-change day to price only its estimated kWh, so that the day is not over-charged (24 kWh at 20p = 480p).
3. As a household watching the cost forecast, I want the uncovered hours of a partly published clock-change gap day to take their share of the kWh over the real day length too, so that a rate hole neither inflates nor deflates the day's cost.
4. As a household watching the cost forecast, I want ordinary 24-hour gap days to cost exactly what they cost today, so that the fix changes nothing outside the clock-change days.

## Implementation Decisions

- **DayRates** (in the rate segments module of octopus-app) is the only module that changes. Its variable cost gives each published segment the share `segment hours / day hours` of the kWh, where day hours is the local day's real length, from its start to the start of the next local day. Uncovered hours take `uncovered hours / day hours` at the published segments' time-weighted average, as before.
- DayRates already holds the local day's start and end, so its interface and its callers are unchanged. Its only variable-cost caller is the cost forecast retriever's gap-day pricing.
- The day's total kWh is the gap fill's estimate. It is not scaled by the day's length. Recent real days are almost all 24 hours long, and the hour gained or lost falls overnight, when little is used.
- The SQL-join path for days with real consumption rows (the MariaDB client's elapsed billing-period costs) prices each real half-hour row, and it is unaffected.
- No schema, config, dashboard or ADR changes.

## Testing Decisions

- The seam is DayRates' public behaviour: the variable cost for a given kWh on a given local day and set of rates. Tests assert money figures, not internals.
- New DayRates tests:
  - A fully published 23-hour day (2026-03-29) at a flat 20p prices 24 kWh at 480p.
  - A fully published 25-hour day (2026-10-25) at a flat 20p prices 24 kWh at 480p.
  - A 25-hour day published for part of the day prices its uncovered hours at the published average over 25 hours.
- The existing winter (24-hour) DayRates tests keep their figures, and the full octopus-app suite must still pass unchanged.
- Prior art: the DayRates tests in octopus-app (the winter day and spring-forward standing-charge tests).

## Out of Scope

- Scaling a gap day's estimated kWh by the day's length.
- The Go, Agile and gas projections for future days, which already use their own clock-aware arithmetic.
- Days with real consumption rows.

## Further Notes

- The behaviour predates the #883 refactor, which kept the numbers unchanged on purpose.
- Impact is small: only an estimated gap day that falls on a clock change, twice a year, by 1/24 of that day's variable cost.
