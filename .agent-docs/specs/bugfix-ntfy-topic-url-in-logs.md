# A failed ntfy push never writes the topic URL to the logs

## Problem Statement

The ntfy.sh topic is the only secret guarding the household's push alerts: anyone who knows the topic URL can subscribe to every alert (Hive data lost, presence lost, Heating Unreachable, Outage Alert). When a push fails, the `requests` error carries the full topic URL in its message (for example `404 Client Error: Not Found for url: https://ntfy.sh/<topic>`, or `Max retries exceeded with url: /<topic>`). Every sender logs that failure with its traceback, so the topic lands in the container logs of hive-app and octopus-app.

## Solution

A failed push raises an error that says what went wrong (the HTTP status, or the kind of connection failure) and never names the topic, and the original `requests` error is not chained into the traceback. Every sender goes through the one ntfy client, so all of them are fixed at once, and the log line still says the push failed and will be retried.

## User Stories

1. As the householder, I want a push that ntfy rejects to be logged without the topic URL, so that reading or sharing the logs never exposes my alerts.
2. As the householder, I want a push that cannot reach ntfy at all to be logged without the topic URL, so that a network outage does not expose it either.
3. As the householder, I want the log to still say how the push failed (the HTTP status or the kind of connection error), so that I can tell a wrong topic from a network fault.
4. As the householder, I want every sender (the Hive data, presence and heating watchdogs and the Outage Alert) to behave the same way, so that no alert path still leaks the topic.

## Implementation Decisions

- **`common.ntfy` gains `NtfyDeliveryError`**, raised by `NtfyClient.post` for any `requests.RequestException` (a bad status from `raise_for_status`, a connection error, a timeout).
- **Its message** is `ntfy push failed: HTTP <status>` when ntfy answered, otherwise `ntfy push failed: <error class name>` (for example `ConnectionError`, `ReadTimeout`).
- **It is raised `from None`**, so the logged traceback has no "During handling of the above exception" section carrying the original, URL-bearing error.
- **Callers are unchanged.** The hive-app watchdogs (through `NtfyDataNotifier`) and the Outage Alert already catch any exception, log it with its traceback and retry on the next check; the traceback they print is now URL-free.
- **Modules touched:** `common.ntfy` only, plus the two tests that pin the raised type.

## Testing Decisions

- **Seam: `NtfyClient.post` with ntfy faked by `responses`**, as `test_ntfy.py` already does. Tests assert observable behaviour: the error type, its message, and that neither the message nor the fully formatted traceback (`traceback.format_exception`) contains the topic.
- **Scenarios:** ntfy answers 404; ntfy cannot be reached (connection error).
- **Existing tests:** `test_ntfy.py`'s delivery-error test and hive-app's `test_ntfy_data_notifier.py` expect `requests.HTTPError`; with the user's agreement both now expect `NtfyDeliveryError`.
- **Prior art:** `libs/common/tests/test_ntfy.py`, `apps/hive-app/tests/test_ntfy_data_notifier.py`. Tests use a made-up topic URL (public repo).

## Out of Scope

- The Pi-hole and Octopus HTTP clients: their URLs hold no push secret.
- The topic already written to existing container logs on the Pi, and rotating the topic.
- Any change to how often senders retry or what they push.

## Further Notes

- Deploy: Watchtower ships hive-app and octopus-app at 03:00 UTC; no config change, no dashboard import.
- Raised as a follow-up in the Outage Alert work (PR #891).
