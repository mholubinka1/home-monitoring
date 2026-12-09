# The Comfort Temperature rises only on a second Held Boost within three days

## Problem Statement

The Comfort Temperature climbs faster than the household wants. Under ADR-0040 every Held Boost raises it 0.5 °C straight away, so one-off boosts (after a bath, a guest, an evening sitting still) each add half a degree. Three Quiet Days are then needed to undo each one.

## Solution

One Held Boost no longer raises the Comfort Temperature. It sets the Quiet Day count back to 0 and opens a **Raise Window**: its own Local Day and the 2 after it. A second Held Boost inside the window raises the value 0.5 °C from that boost and closes the window. The second boost may come the same day. A Local Day raises at most once, and a Held Boost later on a day that has already raised opens a fresh window. A window that runs out does nothing more; the next Held Boost opens a new one. 3 Quiet Days still step it down, the 16 °C floor stays and there is no ceiling ([ADR-0048](../adr/0048-the-comfort-temperature-rises-only-on-a-second-held-boost-within-three-days.md)).

## User Stories

1. As the household, I want a single Held Boost not to raise the Comfort Temperature, so that one-off boosts do not ratchet it up.
2. As the household, I want a single Held Boost to set the Quiet Day count back to 0, so that the value does not step down right after I said it was cold.
3. As the household, I want a second Held Boost on the same Local Day or either of the next 2 to raise the Comfort Temperature 0.5 °C from that boost, so that a repeat complaint is heard within the day.
4. As the household, I want a Held Boost after the window has run out (the 3rd Local Day after the first or later) to open a new window and not raise, so that boosts far apart are not taken for a repeat.
5. As the household, I want at most one raise a Local Day, with a Held Boost after that day's raise opening a fresh window, so that one bad evening cannot raise a whole degree.
6. As the household, I want the Raise Window to follow the Comfort Window's tail past midnight, so that a boost at 00:15 counts for the evening before, as Held Boosts already do.
7. As the household, I want the switch-over to start clean, keeping the current Comfort Temperature, so that boosts settled under the old rule do not raise it again.
8. As the household, I want the dashboard's comfort line to step only at a raise, so that it shows the value in force.

## Implementation Decisions

- **comfort module.** Day settling gains the day being settled, and keeps reading the single stored day before. The day's Held Boost Starts are walked oldest first, each tested against the value in force when it starts: the starting value, or that value plus a step once the day has raised. The first Held Boost with no open window opens one on the day. A Held Boost while a window is open raises the day (if it has not raised yet) and closes the window. A Held Boost after the raise opens a fresh window on the day. Later Held Boosts that day count for nothing more. The window inherited from the day before is open while the day settled is no more than 2 Local Days after its opening day.
- **Day outcome.** It gains `window_opened_on` (the open Raise Window's first day, or None). `day_kind` is `'raised'` when the day raised (`raised_at` set), else `'held_boost'` when it had a Held Boost, else `'quiet'` or None as today. Any Held Boost sets the quiet count to 0. A day with a Held Boost is never quiet, since any boost in the window already rules a day out.
- **Start of the next day.** The value in force at the end of a stored day is raised by a step when `raised_at` is set, as today. Old rows keep `'held_boost'` with `raised_at` set and still read as raised. The step down after 3 Quiet Days is unchanged.
- **Held Boost detection.** The existing test (a Boost Start in the Comfort Window, the poll before it within a boost gap and holding the value, the room no more than 0.5 °C below) is kept. It now returns every Held Boost of the day against a value that can change part-way through, not only the first.
- **comfort_job.** It passes the day to settling and stores `window_opened_on`.
- **ComfortDayRecord and the comfort_day table.** They gain `window_opened_on`, a nullable DATE that Schema Sync adds on start-up (ADR-0005). Existing rows read NULL, which gives the clean switch-over.
- **Dashboard.** The comfort query (query D) already steps at `raised_at`, so its SQL is unchanged. The query D description in the gas-heating queries doc, the comfort_day column notes there, and the comfort line's sentence in the temperatures panel description in the gas dashboard JSON are updated.

## Testing Decisions

- One seam: the comfort day job against the in-memory test database, as in the existing comfort day job tests. Seed stored comfort_day rows and thermostat polls, run `refresh`, and assert on the stored rows (`comfort_temp`, `raised_at`, `day_kind`, `quiet_count`, `window_opened_on`).
- New scenarios: a first Held Boost does not raise, opens a window and zeroes the count; a second Held Boost on the window's second or third day raises at that boost; one on the fourth day opens a new window without raising; a second Held Boost the same day raises; a Held Boost after the day's raise (held at the raised value) opens a fresh window, and a further one that day does not raise; an old-rule row before today opens no window; a second Held Boost at 00:15 in the evening before's tail raises that evening's day.
- Existing tests that assert a single Held Boost raises are rewritten to the new rule. Held Boost detection tests (margins, offline, outside the window, another target) assert `day_kind == 'held_boost'` and `window_opened_on` in place of `raised_at`.
- Prior art: `_seed_held_boost`, `_seed_stepped_comfort` and `_seed_quiet_day` in the comfort day job tests.

## Out of Scope

- Showing open Raise Windows or first boosts on the dashboard.
- Changing the step down, the floor or the Held Boost margin.
- Rewriting days settled before the change.

## Further Notes

- Deploy: octopus-app only. No dashboard import is needed for behaviour; importing only refreshes the temperatures panel description.
- With every non-boost day taken as quiet, the staircase now settles where a Held Boost comes on about one day in three (simulated 0.36), not one in five.
