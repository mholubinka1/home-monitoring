# Anchor the Billing Period on the charges' consumption start

## Problem Statement

The electricity and gas dashboards show the Billing Period as 2026-12-08 → 2027-01-07. The real Billing Period, the one Octopus charges consumption against, is 2026-12-05 → 2027-01-04. So the Cost Forecast's cost to date leaves out 05–07 Dec, and its projection runs three days into the next period.

The app reads Kraken's `billingOptions.currentBillingPeriodStartDate` and shifts it back one day (the billing-period offset fix). That date is the day after the last statement's window ends, and the statement window follows the date Octopus *issues* the statement. Statements came out on the 6th for months, then on 07 Nov and 10 Dec, so the app's period drifted with them. Live `cost_forecast` history shows 05→04 periods up to October, then 11-06 → 12-05 and now 12-08 → 01-07.

The charges inside each statement did not drift. A Kraken probe on 2026-12-16 showed every Electricity and Gas charge's consumption period starting on the 5th:

| Statement issued | Statement window | Electricity charge | Gas charge |
| --- | --- | --- | --- |
| 2026-12-10 | 11-07 – 12-08 | 11-05 – 12-04 | 11-05 – 12-05 |
| 2026-11-07 | 10-06 – 11-06 | 10-05 – 11-04 | 10-05 – 11-04 |
| 2026-10-06 | 09-06 – 10-05 | 09-05 – 09-30, 10-01 – 10-04 | same split |
| 2026-09-06 | 08-06 – 09-05 | 08-05 – 09-04 | 08-05 – 09-04 |

Charges split when a price changes mid-period (01 Jul, 01 Oct). End dates are uneven (the Nov–Dec gas charge ends on the 5th, not the 4th).

## Solution

The Billing Period comes from the charges (ADR-0049). The app reads the latest statements' Electricity and Gas charges and takes the earliest consumption start among the non-reversed charges of the latest statement that has any (05 Nov today). It rolls that start forward in whole months until the period contains today's Local Day: 05 Dec – 04 Jan today, 05 Jan – 04 Feb from 05 Jan, before Octopus has issued the next statement. Only when no recent statement has a charge does it fall back to the old rule (statement window shifted back a day). After the deploy both dashboards show 2026-12-05 → 2027-01-04 with no dashboard change.

## User Stories

1. As the operator, I want the dashboards' Billing Period to match the period Octopus charges me for (05 Dec – 04 Jan), so that cost to date and the projection cover the right days.
2. As the operator, I want the Billing Period to stay on the 5th when Octopus issues a statement late, so that a late statement never shifts my cost figures.
3. As the operator, I want the Billing Period to roll over on the 5th by itself, so that the dashboards start the new period on the right day even before the statement exists.
4. As the operator, I want a mid-period price change (a split charge starting on the 1st) not to move the cycle, so that the period stays on the 5th after a price-cap change.
5. As the operator, I want a statement with no charges (payment or credit only) to be skipped for an older one, and the old statement-window rule used only when no recent statement has a charge, so that the forecast still runs on an unusual account history.
6. As the operator, I want a reversed charge ignored, so that a cancelled rebill cannot anchor the period.
7. As a developer, I want a cycle day of 29–31 to clamp in short months without drifting (31 Jan → 28 Feb → 31 Mar), so that the rule is right for any account.
8. As the operator, I want old `cost_forecast` rows left as they are, since only the latest row is read and the next refresh writes a correct one.

## Implementation Decisions

- **Kraken client (`octopus_app.data.octopus.kraken`)**: the billing query also asks for `bills(first: 6)` and, on `StatementType`, `transactions(first: 50)` with, on `Charge`, `isReversed` and `consumption { startDate }`. New pydantic models mirror that response as given (non-statement bills and non-charge transactions come back empty and are skipped; a charge without consumption is skipped). `bills` defaults to none, which is read as "no charges" and leads to the fallback. It is still one GraphQL call per refresh, after the token mint.
- **`BillingPeriodClient.get_current_billing_period(today: date)`**: walks the statements newest first, takes the first one with at least one usable charge (not reversed, has a consumption start), anchors on that statement's earliest consumption start and returns `BillingPeriod.from_charge_start(anchor, today)`. When none has one, it logs a warning that the statement window is used and returns `BillingPeriod.from_billing_options(...)` as today.
- **Model (`octopus_app.data.octopus.model`)**: new `BillingPeriod.from_charge_start(anchor: date, today: date)`. Start is the latest `anchor + n months` (n ≥ 0, each step computed from the anchor's own day with the existing clamped month add, so a 31st never drifts) that is on or before `today`. End is the next such date minus one day. `from_billing_options` and `_add_one_month_clamped` are unchanged, and the month add is generalised to n months. An anchor after `today` (not expected) gives the period starting at the anchor.
- **Cost forecast (`octopus_app.data.cost_forecast`)**: the `CostForecastSource` protocol's `get_current_billing_period` gains `today: date`. `CostForecastRetriever.refresh` passes `to_local_date(as_of)`. `DataSource.get_current_billing_period` (`octopus_app.data.base`) passes it through.
- No schema change and no dashboard change: `cost_forecast.billing_period_start/end` keep their meaning (first and last billable day, inclusive).
- The Billing Period glossary entry and ADR-0049 record the rule; the research note's addendum points at ADR-0049.

## Testing Decisions

- Test external behaviour with Kraken's GraphQL mocked by `responses`, as `tests/test_kraken_billing_period.py` already does (prior art: its `_mock_token_mint` / `_mock_billing_options` helpers). A new helper adds statements with charges to the mocked response.
- Seam 1, `BillingPeriodClient.get_current_billing_period(today)`:
  - charges start 2026-11-05, today 2026-12-16 → 2026-12-05 – 2027-01-04;
  - rollover: today 2027-01-05 → 2027-01-05 – 2027-02-04; today 2027-01-04 → still 2026-12-05 – 2027-01-04;
  - split statement (09-05 and 10-01 charges), today 2026-10-20 → 2026-10-05 – 2026-11-04;
  - latest statement with no charge, older one with 11-05 charges → anchored on 11-05;
  - a reversed charge starting earlier is ignored;
  - no statement with a charge → the old statement-window result and a warning naming the statement window (existing fallback tests keep passing unchanged, with `today` passed);
  - anchor 2026-01-31: today 2026-02-15 → 01-31 – 02-27; today 2026-03-31 → 03-31 – 04-29 (no drift to the 28th).
- Seam 2, `CostForecastRetriever.refresh(as_of)` in `tests/test_cost_forecast_retriever.py`: with the mocked statement's charges starting 2026-11-05 and `as_of` on 2026-12-16, the written cost_forecast row has billing period 2026-12-05 – 2027-01-04. This proves the Local Day of `as_of` reaches the client.
- The other cost-forecast test files keep their billingOptions-only mocks (no bills → fallback). Their fake sources only gain the `today` argument.

## Out of Scope

- Dashboard JSON changes (none needed).
- The gas charge's uneven end date: start dates are used, not end dates.
- Backfilling or deleting old `cost_forecast` rows.
- Paginating beyond 6 statements or 50 transactions a statement.

## Further Notes

- After deploy (octopus-app, hand-deployed or Watchtower at 03:00 UTC), check the newest `cost_forecast` rows read 2026-12-05 / 2027-01-04 for E and G, and that both dashboards' headers show it.
- Kraken offers no billing-day field: `billingOptions.periodStartDay` and `periodLength` are null for this account, and `nextBillingDate` is null.
