> Work complete — PR ready to merge.

# Issues: bugfix/presence-dns-only

## Presence decides from DNS lookups only

**GitHub issue**: #850

**Blocked by**: None

**User stories**: 1, 2, 3, 4, 5, 6

### What to build

Presence stops reading Pi-hole's last-seen time. A Phone counts as home only when its last DNS lookup is within `dns_minutes` (10 by default), so No One Is Home starts about 10 minutes after the last Phone goes quiet. The `last_seen_minutes` setting is removed and refused at startup. The README and the config template describe only the DNS rule and its accepted limits. ADR-0043 supersedes ADR-0042. Fixes the 2026-11-30 absence that was never detected.

### Acceptance criteria

- [x] Given Pi-hole reports a Phone last seen now but its last DNS lookup 11 min ago, when presence refreshes, then a No One Is Home period opens.
- [x] Given a Phone's last DNS lookup exactly 10 min ago, when presence refreshes, then Someone Is Home; one second later, No One Is Home.
- [x] Given two Phones, one quiet for 11 min and one that looked up 1 min ago, when presence refreshes, then Someone Is Home.
- [x] Given a config with `presence.last_seen_minutes`, when hive-app loads its settings, then startup is refused with an error naming last_seen_minutes.
- [x] Given the README and config template, when an operator reads the presence section, then it describes only the DNS rule and its accepted limits (mobile data, a lone idle Phone).

---
