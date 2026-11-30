# Presence decides from DNS lookups only

## Problem Statement

On 2026-11-30 the household was out for about 15 hours. Presence stayed Someone Is Home the whole time, so no Away Override was applied, and the household had to turn the heating down by hand from the Hive app. Presence had not changed once since the Last Seen rule of ADR-0042 was deployed on 2026-11-28.

Pi-hole's query log shows that neither Phone made a DNS lookup between about 08:00 and 23:07 UTC. Only the Last Seen test can have kept them counted home: Pi-hole kept their last-seen times fresh after they left. A signal that stays fresh after a Phone leaves cannot show the household leaving.

## Solution

A Phone counts as home only when it made a DNS lookup within `dns_minutes` (10 by default). No One Is Home starts about 10 minutes after the last Phone goes quiet. Pi-hole's last-seen time is no longer read. `last_seen_minutes` is refused at startup, so it cannot be switched back on by mistake ([ADR-0043](../../adr/0043-presence-comes-only-from-phones-dns-lookups-within-ten-minutes.md), which supersedes ADR-0042).

The household chose fast away detection over never reading away at home. They accept that a Phone at home on mobile data, or one person home alone with an idle Phone, can briefly read as away.

## User Stories

1. As the household, I want No One Is Home to start within about 10 minutes of every Phone leaving the home network, so that the Away Override stops the heating in an empty house.
2. As the household, I want a Phone that Pi-hole still shows as recently seen, but that has made no DNS lookup within `dns_minutes`, to count as away, so that a stale neighbour-table entry can never hold the heating on.
3. As the household, I want two Phones at home overnight to keep Someone Is Home, so that a normal night never triggers the Away Override. On the night of 2026-11-29 the house was never more than 2.8 minutes without a lookup from some Phone.
4. As the household, I accept that a lone idle Phone, or a Phone at home on mobile data, may briefly read as away, so that leaving is caught quickly.
5. As the operator, I want hive-app to refuse to start when `last_seen_minutes` is still in the config, naming the key, so that a stale config fails loudly rather than being silently ignored.
6. As the operator, I want the README and the config template to describe the DNS-only rule, so that the documented behaviour matches what runs.
7. As the operator, I want a live check after deploy (every Phone off Wi-Fi for 15 minutes gives No One Is Home within about 10, and Someone Is Home on return), so that the rule is proven before it is trusted.

## Implementation Decisions

- **Pi-hole client (hive-app `data.pihole`):** stop parsing `ips[].lastSeen`. A `PiholeDevice` carries `hwaddr`, `hostnames` and `last_query` only. The address model keeps only `name`. Pydantic ignores unknown fields, so Pi-hole still sending `lastSeen` changes nothing.
- **Presence decision (hive-app `data.presence`):** a device is an active Phone when its last DNS lookup is within `dns_minutes` of now (the boundary is inclusive, as today) and the Phone Rule calls it a phone. Nothing else counts. Presence Unknown, the Presence Period records, and the logging are unchanged.
- **Settings (hive-app `common.config`):** `PresenceSettings` drops `last_seen_minutes`. Its existing `extra="forbid"` refuses the key at startup, naming it, as it already does for `away_delay_minutes`. `dns_minutes` stays (default 10, must be above 0).
- **Docs:** the README presence paragraph and `deployments/hive-app/config.yml.template` describe the DNS-only rule and the accepted limits (mobile data, a lone idle Phone). The glossary entry for No One Is Home is updated, and the Last Seen term is retired.
- **No schema change.** Presence Periods already stored stay as they are.
- **Deploy:** hive-app only, by hand on the Pi straight after merge, because until then presence never detects away. The Pi's config sets neither key.

## Testing Decisions

- Test external behaviour at the existing seams: Presence Period rows in the test MariaDB, and settings validation.
- **Regression (story 2):** `PresenceRetriever.refresh` wired to the real `PiholeApiSource`, with Pi-hole's HTTP API faked by `responses`. The device JSON has `lastSeen` at now and `lastQuery` 11 minutes ago, and the test expects one open No One Is Home period. Prior art: `test_pihole_api_source.py` for the faked HTTP, and `test_presence_retrieval.py` for the period assertions.
- **DNS window (stories 1 and 3):** keep the existing tests on `FakePiholeSource`: the 10-minute inclusive boundary, a lookup 5 minutes ago opening Someone Is Home, and any one active Phone keeping Someone Is Home. Delete the Last Seen tests in the retrieval, Pi-hole client and settings test files.
- **Config (story 5):** `HiveApplicationSettings.model_validate` with `last_seen_minutes` raises a validation error naming it, like the existing `away_delay_minutes` test. The non-positive window test keeps only `dns_minutes`.
- Stories 4, 6 and 7 are accepted limits, documentation, and a live check, with no automated test.

## Out of Scope

- Keeping a Phone on mobile data at home counted as home (the 2026-11-27 case).
- An active Wi-Fi check from the Pi (ARP or ping).
- Changing `dns_minutes`, the Away Override, Presence Unknown or the Quiet Day rules.
- Correcting Quiet Days counted on 2026-11-28 to 30. The household accepted the step down to 17.0 on 2026-12-01.
- An alert for a Someone Is Home period that has run unusually long.

## Further Notes

- Evidence (2026-11-30): one Phone's Pi-hole record had its last DNS lookup 913 minutes old while its last-seen time was the current minute. The Pi's own neighbour table held 24 STALE entries, with `gc_thresh1` at 128, so the kernel does not clear them. Pi-hole's host was not inspected.
- The repo is public: use made-up hostnames, MACs and schedule times in tests and docs.
