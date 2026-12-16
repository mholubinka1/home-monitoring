> Work complete — PR ready to merge.

# Issues: bugfix/anchor-billing-period-on-charge-consumption-starts

## Billing Period anchored on the charges' consumption start

**GitHub issue**: #918

**Blocked by**: None

**User stories**: 1, 2, 3, 8

### What to build

The Kraken billing query also fetches the latest statements and their charges' consumption starts. The Billing Period is anchored on the latest statement's earliest charge start and rolled forward in whole months to today's Local Day (ADR-0049). `CostForecastRetriever.refresh` passes the Local Day of `as_of` through the data source to the client, so the cost_forecast row, and with it both dashboards, carries the real period.

### Acceptance criteria

- [x] Given the latest statement's charges start 2026-11-05 and today is 2026-12-16, when the billing period is fetched, then it is 2026-12-05 – 2027-01-04.
- [x] Given the same statement and today is 2027-01-05, when the billing period is fetched, then it is 2027-01-05 – 2027-02-04; on 2027-01-04 it is still 2026-12-05 – 2027-01-04.
- [x] Given that statement and a refresh at as_of 2026-12-16, when the cost forecast refreshes, then the written row's billing period is 2026-12-05 – 2027-01-04.

---

## Unusual statements don't move the cycle

**GitHub issue**: #919

**Blocked by**: #918

**User stories**: 4, 5, 6, 7

### What to build

The anchor survives split charges, statements with no charges, reversed charges and short months. When no recent statement has a charge, the old statement-window rule is used.

### Acceptance criteria

- [x] Given a statement with charges starting 2026-09-05 and 2026-10-01 and today 2026-10-20, when the billing period is fetched, then it is 2026-10-05 – 2026-11-04.
- [x] Given the latest statement has no charge and an older one has charges starting 2026-11-05, when the billing period is fetched on 2026-12-16, then it is 2026-12-05 – 2027-01-04.
- [x] Given a reversed charge starting 2026-10-20 beside charges starting 2026-11-05, when the billing period is fetched on 2026-12-16, then it is 2026-12-05 – 2027-01-04.
- [x] Given no statement has a charge, when the billing period is fetched, then it follows the old rule: Kraken start 2026-07-06 gives 2026-07-05 – 2026-08-04.
- [x] Given charges anchored on 2026-01-31, when the billing period is fetched on 2026-02-15, then it is 2026-01-31 – 2026-02-27; on 2026-03-31 it is 2026-03-31 – 2026-04-29.

---
