> Work complete — PR ready to merge.

# Issues: chore-spring-slot-and-cost-forecast-cleanup

## Spring change drops the zero-length slot

**GitHub issue**: #859

**Blocked by**: None

**User stories**: 1, 2

### What to build

The Weekly Schedule's day slots drop slots with no length after each end is clamped to the next start, so the spring clock change never yields a zero-length slot for the Room Forecast or the gas dashboard's schedule table. The pinned spring-change test is updated.

### Acceptance criteria

- [x] Given a made-up Sunday 2026-03-29 with 7 C at 00:00, 12 C at 01:00, 19 C at 01:30 and 16 C at 02:00, when its day slots are read, then they are 7 C from 00:00 to 01:00 UTC and 16 C from 01:00 to 23:00 UTC, and no slot has zero length.
- [x] Given the existing summer, autumn and plan round-trip schedules, when their day slots are read, then they are unchanged.

---

## One object prices a local day's rates

**GitHub issue**: #880

**Blocked by**: None

**User stories**: 3, 4, 7, 8

### What to build

A `DayRates` object and a `local_midday` rule in the rate segments module own one local day's rate arithmetic: midday cover, full cover, average unit rate, standing charge and variable cost with uncovered hours at the day's own average. The cost forecast's gap-day pricing and nearest-earlier-full-day search use it, and its six static rate helpers go. Behaviour, errors and logs are unchanged.

### Acceptance criteria

- [x] Given made-up rates published for the whole of a local day, when `DayRates` is asked, then it reports full cover and midday cover, and its variable cost is each segment's share of the kWh at that segment's rate.
- [x] Given rates published only from 00:00 to 12:00 local, when the variable cost is asked, then the uncovered hours are priced at that half's duration-weighted average rate.
- [x] Given a spring-forward day, when local midday is asked, then it is 13:00 local, and the standing charge comes from the segment covering it.
- [x] Given the cost forecast now prices gap days through `DayRates`, when the 85 frozen cost-forecast tests run, then they all pass unchanged.

---

## One object picks a meter's agreement

**GitHub issue**: #881

**Blocked by**: None

**User stories**: 5, 7, 8

### What to build

A new `MeterAgreements` object, built from one meter's agreements, owns the agreement rules: the agreement covering an instant, the agreement for a slot (with the gap, after-last and before-first fallbacks) and where the current tariff's usage began. The cost forecast reaches it through one helper that keeps the "No … meter found" error. Behaviour, errors and logs are unchanged.

### Acceptance criteria

- [x] Given a bounded and an open-ended agreement, when the agreement covering an instant is asked, then the one whose range contains it is returned, or none outside every range.
- [x] Given an instant in a gap between agreements, after the last one ends, or before the first begins, when the agreement for that slot is asked, then the latest agreement already begun (or the earliest, before the first) is returned.
- [x] Given a renewal onto the same product followed by a product change, when the start of the current tariff's usage is asked, then it is the start of the earliest consecutive same-product agreement.
- [x] Given the cost forecast now uses `MeterAgreements`, when the 85 frozen tests run, then they pass unchanged, including the "No … meter found" error text.

---

## Cost forecast comments give reasons only

**GitHub issue**: #882

**Blocked by**: #880, #881

**User stories**: 6, 7, 8

### What to build

The cost forecast's comments are cut to the reasons a reader needs. Review history goes and ADR references stay. No code behaviour changes.

### Acceptance criteria

- [x] Given the refactored cost forecast, when its comments are read, then none retells review history ("as before", "pre-existing", "see spec for this fix"), and ADR references stay.
- [x] Given the comment pass, when the full test suite runs, then every test passes unchanged.

---
