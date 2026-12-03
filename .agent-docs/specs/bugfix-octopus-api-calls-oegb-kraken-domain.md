# Octopus API calls move to the oegb-kraken domain

## Problem Statement

Since 2026-12-03 03:03 UTC, Octopus sometimes answers octopus-app's REST and GraphQL calls to
`api.octopus.energy` with a `DOMAIN_MIGRATED` error. The error names the new address,
`https://api.oegb-kraken.energy/v1/...`. The refusals hit product, account, consumption and
GraphQL calls alike. The retry decorator hides most of them, but in the first nine hours one
`pricing_refresh` run used up its retries and failed. As Octopus moves more traffic, more
calls will fail, and product, tariff, consumption and billing-period data will go stale.

## Solution

octopus-app sends every Octopus REST and GraphQL call to `https://api.oegb-kraken.energy/v1/`.
Once it is deployed, `docker logs octopus-app 2>&1 | grep DOMAIN_MIGRATED` stays empty.

The new domain was checked from the live container on 2026-12-03 with the real API key: the
authenticated account REST call returned 200 with properties, and the GraphQL token mint plus
billing-period query returned a Billing Period.

## User Stories

1. As the home-monitoring owner, I want octopus-app's REST calls (products, tariffs, rates,
   account, grid supply points, consumption) to go to the new Octopus domain, so that pricing
   and consumption data keep refreshing after Octopus retires the old one.
2. As the home-monitoring owner, I want the Kraken GraphQL calls (token mint and billing
   period) to go to the new domain, so that the cost forecast keeps its billing period.
3. As the home-monitoring owner, I want the Octopus API root written in one place, so that
   the next domain change touches one line.
4. As the home-monitoring owner, I want no `DOMAIN_MIGRATED` warnings in octopus-app's logs
   after the deploy, so that I know the fix landed.

## Implementation Decisions

- **Octopus transport module**: a module-level constant `OCTOPUS_API_ROOT =
  "https://api.oegb-kraken.energy/v1/"` replaces the literal. `OctopusTransport.base_url` is
  set to it. Every REST client (product catalogue, rates, account, consumption) already builds
  its URLs from `transport.base_url`, so none of them changes.
- **Kraken module**: `KrakenTransport.base_url` becomes `OCTOPUS_API_ROOT + "graphql/"`,
  imported from the transport module.
- Pagination `next` links come from Octopus's own responses, so they follow the new domain
  without any change.
- No config field, schema change or new dependency. Retry behaviour is unchanged.

## Testing Decisions

- The seam is the existing `responses`-mocked client tests: product catalogue, rates,
  account, consumption, pricing retrieval, cost forecast, and the Kraken billing-period
  client. They mock exact URLs, and `responses` refuses any call it was not given.
- Every `https://api.octopus.energy/v1/` literal in `apps/octopus-app/tests` is rewritten to
  `https://api.oegb-kraken.energy/v1/`. The rewrite turns the URL-building tests red while
  the old constant stands, and they go green once the constant changes. No dedicated host
  test is added.
- Prior art: `test_product_catalogue_seam.py` and `test_kraken_billing_period.py`.

## Out of Scope

- Changing the retry decorator, or treating `DOMAIN_MIGRATED` as a hard error.
- Research, spec and issue documents in `.agent-docs` that quote the old URL as history.
- Links to `octopus.energy` and `docs.octopus.energy` web pages (README, link-check tests).

## Further Notes

- Deploy: octopus-app only, by Watchtower at 03:00 UTC or by hand. No dashboard import.
- Post-deploy check: `docker logs --since <deploy time> octopus-app 2>&1 | grep -c
  DOMAIN_MIGRATED` is 0 after a full hourly cycle, and `pricing_refresh` completes.
