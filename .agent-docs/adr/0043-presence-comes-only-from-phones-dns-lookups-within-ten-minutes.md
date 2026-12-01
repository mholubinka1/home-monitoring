---
status: accepted
---

# Presence comes only from Phones' DNS lookups within ten minutes

ADR-0042 counted a Phone as home when Pi-hole had last seen it on the network within 2 minutes, or when it had made a DNS lookup within 10 minutes. On 2026-11-30 the household was out for about 15 hours. Neither Phone made a DNS lookup in that time, but Pi-hole kept their last-seen times fresh, so Someone Is Home held for the whole absence and the house was heated while empty. Presence never once changed between that ADR's deploy and the failure. A last-seen time that stays fresh after a Phone leaves cannot show leaving. So a Phone now counts as home only when it made a DNS lookup within `dns_minutes` (10 by default). `last_seen_minutes` is removed and refused at startup. Presence Unknown and its fail-safe to home are unchanged.

Fast away detection was chosen over never reading away at home. A Phone at home that sends its traffic over mobile data (the case that led to ADR-0042) can read as away again, and so can one person home alone with an idle Phone (one Phone went 9.7 minutes without a lookup on the night of 2026-11-29). With two Phones home, the household was never silent for more than 2.8 minutes that night.

## Considered Options

- **Keep Last Seen, off by default.** Easy to re-enable, but it keeps a signal that is known not to show leaving.
- **An active Wi-Fi check from the Pi** (probe each Phone's address every minute). It would stop the lone-Phone blips, but it needs raw network access in Docker, sleeping Phones may not answer, and it is more than the agreed goals need.
- **A longer DNS window** (20-30 minutes, as in ADR-0037). Fewer false away readings, but slower to stop heating an empty house, which matters more to the household.

## Consequences

- Supersedes [ADR-0042](0042-presence-comes-first-from-a-phone-being-seen-on-the-network.md).
- Quiet Days counted on 2026-11-28 to 30 under the old rule are left as they are. The household accepted the resulting step down.
- Before control relies on the change, a live check confirms it: every Phone off Wi-Fi for 15 minutes, expecting No One Is Home within about 10.
