> Work complete — PR ready to merge.

# Issues: feature/comfort-raise-on-second-held-boost

## The Comfort Temperature rises only on a second Held Boost within three days

**GitHub issue**: #915

**Blocked by**: None

**User stories**: 1, 2, 3, 4, 5, 6, 7, 8

### What to build

The Comfort Day job settles each day under the two-boost rule of ADR-0048. A Held Boost with no Raise Window open opens one: its Local Day and the 2 after it. It also sets the Quiet Day count to 0. A second Held Boost inside the window raises the Comfort Temperature 0.5 °C from that boost and closes the window, at most once a Local Day. A Held Boost after that day's raise, tested against the raised value, opens a fresh window. comfort_day gains a nullable `window_opened_on` date, and `day_kind` gains `'raised'`. Rows settled before the change open no window. The gas-heating queries doc and the temperatures panel description state the new rule.

### Acceptance criteria

- [x] Given a Comfort Temperature of 17.0 and no Raise Window open, when a Held Boost starts Monday at 19:00, then Monday is not raised, its day_kind is 'held_boost', its window_opened_on is Monday, its quiet count is 0, and Tuesday starts at 17.0.
- [x] Given a Comfort Temperature of 17.0 and a Raise Window opened Monday, when a Held Boost starts Wednesday at 19:00, then Wednesday is raised at 19:00 with day_kind 'raised' and no window open, and Thursday starts at 17.5.
- [x] Given a Comfort Temperature of 17.0 and a Raise Window opened Monday, when a Held Boost starts Thursday at 19:00, then Thursday is not raised and its window_opened_on is Thursday.
- [x] Given a Comfort Temperature of 17.0 and no Raise Window open, when Held Boosts start Monday at 07:30 and 19:00, then Monday is raised at 19:00 and Tuesday starts at 17.5.
- [x] Given a Comfort Temperature of 17.0 and no Raise Window open, when Held Boosts start Monday at 08:00 and 12:00 and, with Hive holding 17.5, at 19:00 and 21:00, then Monday is raised once at 12:00, its window_opened_on is Monday, and Tuesday starts at 17.5.
- [x] Given a Comfort Temperature of 17.0 and a Raise Window opened Friday, when a Held Boost starts Saturday at 00:15 inside Friday's Comfort Window, then Friday is raised at 00:15 and Saturday starts at 17.5.
- [x] Given yesterday settled under the old rule with a raise, when one Held Boost starts today, then today is not raised and its window_opened_on is today.
- [x] Given a Comfort Temperature of 17.0 and two Quiet Days counted, when one Held Boost starts today, then today's quiet count is 0 and tomorrow starts at 17.0.
- [x] Given the existing Held Boost detection, Quiet Day, floor and settled-day scenarios, rewritten where they assumed a single Held Boost raises, when the Comfort Day job runs, then they pass.

---
