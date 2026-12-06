# Issues: bugfix-ntfy-topic-url-in-logs

> Work complete — PR ready to merge.

## A failed ntfy push raises an error without the topic URL

**GitHub issue**: #906

**Blocked by**: None

**User stories**: 1, 2, 3, 4

### What to build

Every ntfy sender (the hive-app watchdogs and the Outage Alert in both apps) posts through the shared ntfy client. When a push fails, the client raises a delivery error that names only the HTTP status or the kind of connection failure, never the topic URL, and does not chain the original error, so the senders' logged tracebacks no longer expose the topic. Senders are unchanged.

### Acceptance criteria

- [x] Given ntfy answers a push with 404, when the client posts, then it raises a delivery error saying "ntfy push failed: HTTP 404", and neither the error's message nor its formatted traceback contains the topic.
- [x] Given ntfy cannot be reached, when the client posts, then it raises a delivery error naming the connection error class, and neither the error's message nor its formatted traceback contains the topic.
- [x] Given a sender whose push fails, when it handles the failure, then it sees the delivery error (the existing delivery-error tests now expect it).

---
