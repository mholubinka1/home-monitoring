---
status: accepted
---

# The Billing Period is anchored on the charges' consumption start

Kraken's `currentBillingPeriodStartDate` and each statement's `fromDate`/`toDate` follow the date Octopus issues the statement. When statements came out late (07 Nov, then 10 Dec), the app's Billing Period drifted from 05 Dec – 04 Jan to 08 Dec – 07 Jan. Meanwhile the Electricity and Gas charges inside every statement kept covering the 5th to the 4th. We decided the Billing Period comes from the charges instead. Take the earliest consumption start among the non-reversed charges of the latest statement that has any, then roll it forward in whole months, always from that start's own day, until the period contains the refresh's Local Day. The period ends the day before the next start. Only when no recent statement has a charge does the app fall back to the statement window shifted back a day (the old rule from the billing-period offset fix).

## Considered Options

- **The statement window, shifted a day.** This is what drifted. It is right only when Octopus issues the statement on time.
- **The day after the latest charge's end.** End dates are uneven: the Nov–Dec gas charge ended on 05 Dec while electricity ended on 04 Dec. Using them would split the fuels or need one fuel to be chosen.
- **A fixed `billing_day: 5` setting.** It is the simplest and needs no Kraken call, but it would be silently wrong if Octopus ever moved the cycle.

## Consequences

- A mid-period price change splits a charge (01 Jul, 01 Oct). The split always starts after the cycle start, so the earliest start still lands on the cycle day.
- The period rolls over on its own on the cycle day, before the next statement exists.
- `cost_forecast` rows written before the fix keep their drifted periods. Only the latest row is read, so they are left as they are.
