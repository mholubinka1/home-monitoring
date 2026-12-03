# Issues: bugfix-octopus-api-calls-oegb-kraken-domain

## Octopus REST and GraphQL calls go to api.oegb-kraken.energy

**GitHub issue**: #868

**Blocked by**: None

**User stories**: 1, 2, 3, 4

### What to build

Since 2026-12-03 03:03 UTC Octopus has sometimes refused calls to `api.octopus.energy`
with `DOMAIN_MIGRATED`, pointing at `api.oegb-kraken.energy`. octopus-app's Octopus API
root moves to the new domain and is written once: the REST transport uses it, and the Kraken
GraphQL transport adds `graphql/` to it. Every REST client already builds its URLs from the
transport, so they follow it. The mocked URLs in the octopus-app tests move to the new
domain with it.

### Acceptance criteria

- [x] Given the product catalogue, rate, account and consumption clients, when they build an Octopus URL, then it starts with `https://api.oegb-kraken.energy/v1/`.
- [x] Given the Kraken billing-period client, when it mints a token and fetches the billing period, then both POSTs go to `https://api.oegb-kraken.energy/v1/graphql/`.
- [x] Given the transport and Kraken modules, when the API root is read, then both come from the one constant OCTOPUS_API_ROOT.
- [ ] Given octopus-app is deployed, when a full hourly cycle has run, then `docker logs octopus-app | grep DOMAIN_MIGRATED` since the deploy is empty (checked after merge, not in CI).

---
