> Work complete — PR ready to merge.

# Issues: feature-outage-alert

## Move the shared ntfy code into common.ntfy

**GitHub issue**: #886

**Blocked by**: None

**User stories**: 14

### What to build

A prefactor with no change in behaviour. The ntfy POST client, `describe_duration`, `QuietHours` (with its quoted "HH:MM" validation), `NtfySettings`, `is_quiet` and `REMIND_EVERY` move from hive-app into a new `common.ntfy` module. `libs/common` gains a `requests` dependency. hive-app's `NtfyDataNotifier` keeps its message wording and posts through the shared client. Its config and watchdogs import the shared models. hive-app's `ntfy:` YAML is unchanged.

### Acceptance criteria

- [x] Given hive-app's existing ntfy YAML (topic_url, quoted quiet hours), when settings load, then they parse as before, and an unquoted time is still rejected.
- [x] Given the Hive data watchdog with data 31 minutes old, when it checks, then the same "Hive data lost" push is sent through the shared ntfy client.
- [x] Given quiet hours 22:00–08:00, when a check runs at 23:00 local, then nothing is sent, as before.

---

## hive-app alerts repeat every 3 hours

**GitHub issue**: #887

**Blocked by**: #886

**User stories**: 11, 12

### What to build

The shared `REMIND_EVERY` becomes 3 hours, so Hive Data Lost and Presence Signal Lost repeat every 3 hours. Heating Unreachable gains a "still unreachable" reminder every 3 hours while its spell lasts, followed by its reachable notice as now.

### Acceptance criteria

- [x] Given a Hive data-lost alert sent at 10:00 with data still missing, when checks run at 12:59 and 13:00, then no reminder at 12:59 and a "still lost" reminder at 13:00.
- [x] Given a presence-lost alert sent at 10:00 and still unknown, when checks run at 12:59 and 13:00, then the reminder comes only at 13:00.
- [x] Given a Heating Unreachable alert sent at 10:00 and the spell still running, when a check runs at 13:00, then a "still unreachable" reminder is sent, and when a reachable poll follows, then one reachable notice is sent.

---

## octopus-app pushes when a Tick job is Overdue, and when it recovers

**GitHub issue**: #888

**Blocked by**: #886

**User stories**: 1, 2, 3, 6, 9, 13

### What to build

The changes:

- **Tick module:** `common.tick` gains `Tick.overdue(now)`: each Step whose Due Time as at 2 hours ago still has no success, carrying the status of its latest `job_run` row since then (failing with its error, skipped, or not run). `Tick` gains an optional `on_tick(now, overdue)` hook, called with `overdue(now)` at the start of every `tick(now)` before the busy check. An exception from the hook is logged.
- **MariaDB client:** `MariaDBClientBase` gains a read of one job's latest `job_run` row since an instant.
- **Outage Alert:** a new `common.outage_alert` module sends one open push listing the Overdue Jobs, and one recovered notice with the outage length once none is left.
- **octopus-app:** an optional `ntfy:` section (documented in the config template) wires the alert as the Tick's `on_tick`. Without it, a warning is logged.

### Acceptance criteria

- [x] Given an hourly job failing at every Tick since its 10:00 Due Time, when the Tick runs at 11:55, then no push; when it runs at 12:05, then one "octopus-app: jobs overdue" push.
- [x] Given a failing job and a job skipped because it needs it, both Overdue, when the open push is sent, then it lists the first as `failing (error)` and the second as `skipped`, with each error cut to 200 characters.
- [x] Given the Worker hung since 09:05 (no job_run rows), when the Tick runs at 11:05, then the push lists the hourly jobs as `not run`.
- [x] Given an open outage that began at 10:00, when every Overdue job has succeeded by the 13:15 Tick, then one recovered notice says 3 hours 15 minutes.
- [x] Given an `on_tick` hook that raises, when the Tick runs, then the due jobs still run and the error is logged.
- [x] Given octopus-app config without `ntfy:`, when it starts, then a warning is logged and the Tick runs with no alert.
- [x] Given an hourly job on a clock-change day, when its Due Time is the repeated autumn hour or the hour after the spring gap, then Overdue is measured from that Due Time in UTC.

---

## Reminders, joiners, quiet hours and retried pushes

**GitHub issue**: #889

**Blocked by**: #888

**User stories**: 4, 5, 7, 10

### What to build

The Outage Alert sends a "still overdue" reminder at least 3 hours after the last push, listing the jobs Overdue at that moment, including any that joined since. It runs at every Tick, quiet hours included, but holds back sends during quiet hours:

- An open push still open after quiet hours goes out at the first Tick after they end.
- A recovered notice is measured to the Tick that saw the recovery.
- An outage that opens and heals inside quiet hours sends nothing.

A failed POST is logged and retried at the next Tick.

### Acceptance criteria

- [x] Given an outage pushed at 12:05, when a second job goes Overdue at 13:05, then no push at 13:05, and the 15:05 reminder lists both jobs.
- [x] Given an outage pushed at 12:05 and still open, when the Tick runs at 15:05, then a "still overdue" reminder is sent, and at 14:55 none is.
- [x] Given a job goes Overdue at 23:05 and recovers at 02:05, when quiet hours (22:00–08:00) end, then nothing is ever sent.
- [x] Given a job Overdue since 21:05 local (pushed) that recovers at 02:05, when the 08:05 Tick runs, then the recovered notice measures the outage up to 02:05.
- [x] Given a job goes Overdue at 23:05 and is still Overdue at 08:05, when the 08:05 Tick runs, then one open push is sent.
- [x] Given the ntfy POST fails at 12:05, when the Tick runs at 12:15, then the open push is sent then.

---

## The Day-Ahead Forecast is due at local midnight and never reminds

**GitHub issue**: #890

**Blocked by**: #889

**User stories**: 8

### What to build

`Step` gains `remind: bool = True`, and a reminder needs at least one Overdue Job with `remind` set. The Day-Ahead Forecast Step's due rule changes from every Tick to `daily_at(00:00)` local with `remind=False`. Its run and startup's one-off check are unchanged.

### Acceptance criteria

- [x] Given no Day-Ahead Forecast success since 00:00 local, when the Tick runs at 00:05, then it runs; after a success at 00:05, at 00:15 it does not run.
- [x] Given the Day-Ahead Forecast missed and Overdue since 02:05 (pushed at 08:05), when the Tick runs at 11:05, then no reminder; and when pricing_refresh is also Overdue at 11:05, then the reminder lists both.
- [x] Given a Day-Ahead-only outage, when the next night's run succeeds at 00:05, then one recovered notice is sent (held to 08:05 by quiet hours).

---
