---
status: accepted
---

# The Comfort Temperature rises only on a second Held Boost within three days

ADR-0040 raised the Comfort Temperature 0.5 °C on every Held Boost, and in use it climbed faster than the household wanted. We decided that one Held Boost no longer raises anything. It sets the Quiet Day count back to 0 and opens a **Raise Window**: its own Local Day and the 2 after it. A second Held Boost inside the window raises the value 0.5 °C from that boost and closes the window. The second boost may come the same day, but a Local Day raises at most once. A Held Boost later on a day that has already raised opens a fresh window, and so does any Held Boost after a window has run out. Everything else in ADR-0040 is unchanged: 3 Quiet Days step it down, the 16 °C floor stays and there is no ceiling.

The staircase now needs two boost days close together to go up and three quiet days to come down. Taking every day without a Held Boost as quiet, as ADR-0040 does, it settles where a Held Boost comes on about one day in three (simulated: 0.36), not one in five. That house runs cooler and gets more boosts. The household chose this to slow the climb.

## Considered Options

- **A 72-hour window from the first boost.** It is exact, but it cuts across settling once a day and would need the boost's time stored. Calendar days match the Quiet Day count.
- **Only one Held Boost a day counts.** This filters one bad day more strongly, but two separate boosts on one day are already a repeat complaint.
- **No limit on raises a day.** It would need more than one `raised_at` per stored day, which changes the table and the dashboard's comfort line.
- **Finding the open window from earlier rows.** It avoids a schema change, but it breaks settling from the single day before, and it cannot tell an old-rule raise from a first boost.

## Consequences

- `comfort_day.window_opened_on` (nullable DATE) holds the day the open Raise Window started, NULL when none is open. `day_kind` is `'raised'` on a day that raised (`raised_at` set) and `'held_boost'` on a day whose Held Boosts raised nothing. Rows from before this change keep `'held_boost'` with `raised_at` set.
- The switch-over starts clean. Rows from before the change read `window_opened_on` NULL, so the first Held Boost after the deploy opens the first window, and the current value carries on.
- A boost counts as held against the value in force when it starts. Straight after a raise, Hive still holds the old value until the plan reaches it (within about an hour), so a boost in that gap is not held: it neither opens a window nor raises, though like any boost it stops the day being quiet.
- The dashboard's comfort line already steps at `raised_at`, so only its description changes.
