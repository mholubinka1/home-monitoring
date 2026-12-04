> Work complete — PR ready to merge.

# Issues: bugfix-price-gap-day-kwh-over-real-length

## Gap-day kWh is priced over the local day's real length

**GitHub issue**: #884

**Blocked by**: None

**User stories**: 1, 2, 3, 4

### What to build

DayRates' variable cost spreads an estimated gap day's kWh over the local day's real length (23, 24 or 25 hours) instead of a fixed 24, for both the published segments and the uncovered hours. The day's total kWh is unchanged, so a clock-change gap day prices exactly its estimate.

### Acceptance criteria

- [x] Given a fully published 23-hour day (2026-03-29) at a flat 20p, when DayRates prices 24 kWh, then the variable cost is 480p.
- [x] Given a fully published 25-hour day (2026-10-25) at a flat 20p, when DayRates prices 24 kWh, then the variable cost is 480p.
- [x] Given a 25-hour day published only for part of the day, when DayRates prices the kWh, then the uncovered hours take their share over 25 hours at the published average.
- [x] Given an ordinary 24-hour day, when DayRates prices the kWh, then the figures are unchanged (existing tests stay green).

---
