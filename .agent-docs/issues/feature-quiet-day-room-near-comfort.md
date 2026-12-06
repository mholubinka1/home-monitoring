> Work complete — PR ready to merge.

# Issues: feature/quiet-day-room-near-comfort

## A Quiet Day counts only held time with the room near the Comfort Temperature

**GitHub issue**: #908

**Blocked by**: None

**User stories**: 1, 2, 3, 4, 5, 6, 7, 8

### What to build

The Comfort Day job judges a Quiet Day only on held time at home with the room no more than 0.5 °C above the Comfort Temperature. The "heating ran at some point in the window" condition goes. Held Boosts, steps, the count, the floor, minutes below comfort and the plan are unchanged. The staircase spec, glossary, ADR-0040 note and explainer state the new rule.

### Acceptance criteria

- [x] Given a Comfort Temperature of 17.0 and two Quiet Days counted, when Hive holds 17.0 for 2 hours at home in the window with the room at 17.6 and no boost, then the day is neither quiet nor a Held Boost and the count stays at 2.
- [x] Given a Comfort Temperature of 17.0, when Hive holds 17.0 for 2 hours at home in the window with the room at 17.5 and no boost, then the day is quiet.
- [x] Given a Comfort Temperature of 17.0, when Hive holds 17.0 for 2 hours at home in the window with the room at 16.2 and no boost, then the day is quiet.
- [x] Given a Comfort Temperature of 17.0, when Hive holds 17.0 for 2 hours at home in the window with the room at 17.0, the heating never on and no boost, then the day is quiet.
- [x] Given a Comfort Temperature of 17.0, when Hive holds 17.0 for 2 hours at home in the window with no room reading and no boost, then the day is not quiet.
- [x] Given a Comfort Temperature of 17.0, when Hive holds 17.0 at home in the window for an hour with the room at 17.0 and an hour with the room at 17.6, and no boost, then the day is not quiet.
- [x] Given the existing Quiet Day, presence, offline, floor and Held Boost scenarios, when the Comfort Day job runs, then they still pass and a settled day is not rewritten.

---
