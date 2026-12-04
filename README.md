# Energy Monitoring

This application polls the Octopus Energy API for electricity and gas consumption and
writes it to a MariaDB database, where it can be queried and visualised using Grafana's
native MySQL data source.

Cheapest-tariff comparison and cost forecasting are planned but not yet implemented —
see `.agent-docs/specs/` for the roadmap.

The learned heating model, which projects the gas a day should use from the weather, is
explained in plain language in [docs/heating-model.md](docs/heating-model.md).

## Architecture

- **`apps/octopus-app/`** — polls the Octopus API on a configurable interval and writes
  consumption readings to MariaDB (`octopus_app.data.consumption.ConsumptionRetriever` /
  `octopus_app.data.mysql.client.MariaDBClient`). One Tick (`common.tick`), at :05, :15
  and so on each hour, runs every job: it reads each job's last success from `job_run`,
  and one worker thread runs the jobs that are due, in a fixed order. Hourly jobs run at
  about five past the hour, the daily chain just after 04:00 local time, and a failed
  job is retried at the next Tick. A restart does not repeat a job that already ran
  ([ADR-0045](.agent-docs/adr/0045-one-tick-with-a-single-worker-drives-octopus-apps-jobs.md)).
- **`apps/hive-app/`** — a second, independently deployable poller: authenticates to a
  British Gas Hive account (Cognito-SRP via the community `apyhiveapi` library, no
  official Hive API exists) and writes heating status to the same shared MariaDB
  instance every 120 seconds. See
  `.agent-docs/research/hive-api-access-approach.md` for why this auth approach was
  chosen, and `.agent-docs/specs/feature-hive-app-heating-weather.md` for the wider
  heating/weather feature this is the first slice of. Deployed via
  `deployments/hive-app/Dockerfile` and the `hive-app` service in
  `deployments/hive-app/docker-compose.yml`, configured from `deployments/hive-app/config.yml.template`.
- **`libs/common/`** — the MariaDB engine/session/schema-sync plumbing and the one
  table both apps share (`job_run`), used by both apps rather than duplicated — see
  `.agent-docs/adr/0020-shared-common-library.md`.
- **MariaDB** — the shared persistence layer for both containers. Each app's own schema
  lives in its own `data/mysql/model.py` (`apps/octopus-app/octopus_app/` and
  `apps/hive-app/hive_app/` respectively, plus `libs/common/common/mariadb/model.py`
  for `job_run` and `account_postcode`); each app's own `MariaDBClient` syncs its own tables into the live
  database automatically on startup (creating missing tables/columns only — see
  `.agent-docs/adr/0005-additive-only-schema-sync.md`). The two apps' schema syncs run
  independently against the same database — see the header comment in
  `libs/common/common/mariadb/model.py` for the tables both share.
- **Grafana** (not included in this repo) — point its MySQL data source at the MariaDB
  instance to build dashboards. Two dashboards are kept here as importable JSON:
  `data/grafana/electricity-dashboard.json` (electricity) and `data/grafana/gas-heating-dashboard.json`
  (gas, heating and weather), each documented in `data/grafana/mariadb/`.

## Configuration

### Application

Every container keeps its configuration and logs under its own directory on the Pi.
`<name>` is the container's name, which is also its compose service name and its
directory name: `octopus-app`, `hive-app` and `home-monitoring-db`. The apps use
`/mnt/media/pi-media/containers/<name>/config/config.yml` (mounted to `/config`) and
`/mnt/media/pi-media/containers/<name>/log/` (mounted to `/log`). The database follows
the same layout with its own contents: `home-monitoring-db/config/` holds `init.sql`,
`logging.cnf` and `memory.cnf`, `home-monitoring-db/data/` is MariaDB's data directory and
`home-monitoring-db/log/` (mounted to `/var/log/mysql`) holds its error and slow-query
logs. Each app's template lives next to its deployment:
`deployments/octopus-app/config.yml.template` and
`deployments/hive-app/config.yml.template`. Live config is never committed.

For octopus-app, create `config.yml` from `deployments/octopus-app/config.yml.template`,
providing:

- Your Octopus API key and account number, [available from your Octopus dashboard](https://octopus.energy/dashboard/new/accounts/personal-details/api-access).
- MariaDB connection details (`host`, `port`, `database`, `username`, `password`).
  **`database` must be `home_monitoring`** — `deployments/mariadb/docker-compose.yml`
  hardcodes that name (`MARIADB_DATABASE`) for the database MariaDB actually creates,
  so any other value here means the app can never connect to a database that exists.
- Data refresh settings: `refresh_interval_hours` (how often consumption and pricing are
  polled, counted from local midnight) and
  `retention_days` (how far back to backfill on every startup, and the raw-data
  retention window enforced daily by the `prune_old_data` job, see
  [ADR-0003](.agent-docs/adr/0003-90-day-data-retention.md); no persisted watermark
  means the startup backfill re-runs in full on every restart, not just the first
  one). This is separate from the `daily_consumption_summary` backfill, which
  fetches everything the Octopus API still serves (about 2 years) at any startup where
  the summary's counted days reach back less than 6 months, and needs no configuration.
- Optional `comfort_windows` (`monday` to `sunday`, each with a `start` and an `end`
  local time): when the room forecast's comfort plan holds the comfort temperature.
  An end at or before the start is the next morning (`00:00` is midnight at the end of
  the day). Defaults are 07:30 to 23:00 Monday to Thursday, 07:30 to 00:30 on Friday,
  08:30 to 00:30 on Saturday and 08:30 to 23:00 on Sunday. The old `weekday` and
  `weekend` keys are refused at startup. The forecast steps in
  2 minutes, so a time on an odd minute is rounded earlier to an even one (`07:45`
  becomes `07:44`) and the log says so; a window whose different start and end round to
  the same mark is refused at startup. Quote the times
  (`start: "07:45"`), because YAML reads an unquoted `7:45` as a number and the app
  stops at startup, naming the field.

For hive-app, create `config.yml` from `deployments/hive-app/config.yml.template`. Only
the `hive` (account username and password) and `mariadb` sections are required for
heating polling; `location`, `ntfy` and `presence` are optional and each
template section is commented with what uses it.
`presence` records, from Pi-hole (v6, an app password and its `http://` URL; an
`https://` URL works only with a certificate `requests` trusts), whether any phone on
the network is home; its `control` setting gates the heating actions described in
[Presence-based heating control](#presence-based-heating-control-hive-app).

Run the first Hive login, and any later
re-authentication (a Hive data-lost alert whose cause is a lost device), with
`python -m hive_app.login` as described in
[the re-auth runbook](deployments/hive-app/REAUTH_RUNBOOK.md).

### Local-day timezone

Every day figure (consumption and cost summaries, the weather completeness report,
Open-Meteo's daily forecast, the Grafana day panels) uses one timezone, the "local day"
([ADR-0010](.agent-docs/adr/0010-local-day-bucketing-python-vs-sql.md)). It defaults to
`Europe/London`, so a deployment that sets nothing behaves as before. To change it:

- Set the top-level `timezone` key (an IANA name such as `America/New_York`) in **both**
  apps' `config.yml`. The apps read separate files, so the two values must match. An
  unknown name stops the app at startup, naming `timezone`.
- Set the dashboard's `timezone` variable to the same zone (Dashboard settings, Variables).
  The dashboard is imported from `data/grafana/electricity-dashboard.json`, so also set that
  variable's `query` and `current` values in the JSON, or a re-import puts the old zone
  back. The gas and heating dashboard (`data/grafana/gas-heating-dashboard.json`) has the
  same variable and needs the same edit.
- On a database that already holds data, `daily_consumption_summary` days keep the zone
  they were written in. The days with a reading count were built from raw readings
  Octopus still serves, so they can be rebuilt: stop octopus-app, set its `timezone`, run
  `DELETE FROM daily_consumption_summary WHERE half_hour_count IS NOT NULL;` and start
  it again, and its startup backfill refills them in the new zone (stopping first keeps
  its daily job from rewriting recent days in the old zone in between). Days without a
  count (before Octopus's first available day) cannot be rebuilt and stay in the old
  zone, so do not clear the whole table: those days would be lost. Afterwards check
  `job_run` for a `yearly_comparison_backfill` success, and restart again if it failed.
  The backfill only reaches back 1096 days, so this procedure holds while every counted
  day is that recent (until about October 2027, as Octopus's first day is 2024-10-09).

The one fixed zone is x2r.uk's: its Agile forecast timestamps are always read as
`Europe/London`, because that is the zone x2r documents.

One limit: hive-app's weather completeness report expects hourly stamps on the UTC hour,
so in a zone whose offset from UTC is not a whole number of hours (for example
`Asia/Kolkata`, +05:30) it lists every day as incomplete. The stored weather and every
other figure are unaffected.

### Docker Compose

Create `.env` from `.env.template`, providing `MARIADB_USER`/`MARIADB_PASSWORD` — the
credentials for the app's own MariaDB user. **These must match `config.yml`'s
`mariadb.username`/`password` exactly** — the two files aren't automatically kept in
sync. Docker Compose passes these values into the `home-monitoring-db` container on every start,
but MariaDB's own entrypoint only *acts* on them once — when it initializes an empty
data directory, to create that user. On a container restart against an
already-initialized data volume, MariaDB ignores them for user creation; editing `.env`
afterwards will not rotate the existing MariaDB user's password. See
[ADR-0006](.agent-docs/adr/0006-minimal-env-file-over-config-yml-only.md) for why this
one small overlap remains rather than being engineered away. `MARIADB_DATABASE` and
`MARIADB_RANDOM_ROOT_PASSWORD` are not in `.env` — they're hardcoded directly in
`deployments/mariadb/docker-compose.yml`, since neither is a secret.

### Presence-based heating control (hive-app)

While No One Is Home, hive-app sets the thermostat to MANUAL at the Away
Temperature (`comfort_schedule.away_temperature`, 10 °C by default, 5–32 °C in half
degrees; avoid 7 °C, Hive's frost protection, which the Hive app shows as "Off") and
writes it again at any poll where the thermostat isn't already there, so a hand change
doesn't last. While Hive reports the heating product offline, these writes are skipped
(nothing is recorded) and tried again at the next poll that finds it online.
When Someone Is Home again it writes SCHEDULE back. The rules, in short:

- A running boost is never interrupted, and a restore waits for the boost to end.
- A thermostat switched OFF is left alone; its restore is recorded as `skipped`.
- Presence Unknown keeps the earlier state for 10 minutes, then counts as home.
- While the household is home and in control (MANUAL 21 °C for a party, say), hive-app
  writes nothing.
- Every intended write is stored in `heating_control_action` with its outcome. A
  failed write is logged, stored as `failed` and retried at the next poll.
- With control `on`, a thermostat found at MANUAL on the Away Temperature with no
  override recorded (set by hand while away) is recorded as `adopted` without a
  write, so the return restores it. `dry_run` never adopts.

`presence.control` has three settings. `off` applies no new override. `dry_run`
records what would be written (one override and one restore per absence) and logs
"would set …", but never calls Hive, so a week of it can be compared with the
household's real comings and goings. `on` writes to Hive, and is refused at startup
unless `comfort_schedule.control` is also `on`. If a real override is still in force when control
is switched to `dry_run` or `off` (or the `presence` section is removed), the next
poll restores SCHEDULE once.

A phone counts as home while Pi-hole has seen it make a DNS lookup within
`dns_minutes` (default 10), so No One Is Home starts about 10 minutes after the last
phone goes quiet ([ADR-0043](.agent-docs/adr/0043-presence-comes-only-from-phones-dns-lookups-within-ten-minutes.md)).
Pi-hole's last-seen time is not used, because it stays fresh after a phone leaves.
Accepted limits: a phone at home sending its data over mobile, or one person home
alone with an idle phone, can briefly read as away. The old `away_delay_minutes` and
`last_seen_minutes` keys are refused at startup.

### Comfort Schedule (hive-app)

The Comfort Schedule writes the Comfort Plan into Hive's weekly schedule, so the
household no longer maintains one by hand. At each heating poll, hive-app builds the
week from the schedule it just read: today's and tomorrow's weekdays are replaced from
the newest plan slots (the Comfort Temperature from the slot's start, then the Away
Temperature from its end), and the other five weekdays keep whatever was last written.
Like Hive's own days, a written day has no entry at 00:00 unless it opens with
yesterday's tail (below): before a day's first entry, Hive holds the previous day's
last setting. A start rounds earlier and an
end later to a whole minute, so the Comfort Window is never shortened, except that a
slot ending at or after midnight closes its own day with the Away Temperature at 23:59.
A slot running past midnight (the default Friday and Saturday windows end at 00:30) is
split across the two days: the next day opens with the Comfort Temperature at 00:00 and
the Away Temperature at the slot's close, before that day's own slot (ADR-0041). A day
with no plan slot of its own keeps its entries, even when yesterday's slot runs into
it, and so does a day whose slot does not start on it (a comfort window opening just
after midnight with pre-heat from the evening before): that case is logged as a
WARNING on a poll that writes or records the week (so if nothing else changes the day
stays quietly on Hive's entries). Hive is written only when the built week differs from the
one it holds, so in practice that is after each hourly plan run that moves a slot.
hive-app reads yesterday's plan slot for a tail, which octopus-app keeps stored for
the whole of today, so deploy octopus-app with or before hive-app.
**Edits made in the Hive app are overwritten at the next difference**; that is the
point of it.

`comfort_schedule.control` has three settings, default `off`, and works with or without
a `presence` section. `dry_run` records one `comfort_schedule` action with outcome
`dry_run` (and logs the would-be week) each time the built week changes, and never calls
Hive. `on` posts all seven days to Hive in its own session, only while Hive reports the
heating product online (`props.online`), and stores the outcome in
`heating_control_action`. Hive answers 200 and echoes a week back even when the
thermostat never receives it, so a write counts only once a later regular poll reads it:

- `sent`: the week was posted. Until a poll reads it, it is resent at every poll that
  finds Hive online (every 2 minutes), with no new row, unless the plan changes.
- `applied`: a later poll read exactly the sent week.
- `not_verified`: no poll read the sent week within 15 minutes. Logged once as a
  WARNING; resending continues.
- `failed`: the write raised. Only the exception type is stored, never its message,
  except for a write-rule refusal (below), whose rule text is kept. It is retried at the
  next poll.

While Hive reports the heating product offline, nothing is posted or recorded; each poll
stores the flag in `heating_status.online`.

If a poll cannot read Hive's weekly schedule, nothing is written (the five untouched days
come from it) and a WARNING is logged. A week that breaks a write rule (every weekday
present, no empty day, distinct whole-minute starts, targets in half degrees) is
refused before anything is sent and stored as `failed`, with the rule in the log and in
the action's `detail`; a `dry_run` records the same refusal once, so a bad week shows up
before `on`. When Someone Is Home begins after an Away Override, the schedule is
written before SCHEDULE is restored. Start with `dry_run` and compare its records with
Hive's real week before setting `on`.

### ntfy notifications (hive-app)

hive-app sends four kinds of ntfy.sh alert: the three below, and an **Outage Alert** for
its weather jobs (described after the table). **Hive data lost** fires when no new heating
status has arrived for 30 minutes, whatever the cause (see
[ADR-0031](.agent-docs/adr/0031-hive-data-lost-alert-replaces-the-reauth-alert.md), which
replaced the re-authentication alerts of
[ADR-0018](.agent-docs/adr/0018-ntfy-for-hive-reauth-alerting.md)); every other failure
stays on `job_run` and the dashboard. **Presence signal lost** fires when the open
presence period has been Presence Unknown for 30 minutes (Pi-hole can't be read), when a
`presence` section is configured. **Hive heating unreachable** fires when the stored
polls have shown the heating product offline (`heating_status.online` false) or in mode
OFF for 30 minutes, when `comfort_schedule.control` is `on` (the Comfort Schedule can't
take effect then); it repeats every 3 hours, and one "reachable again" notice follows when
a poll is reachable. The Hive
job checks the newest `heating_status` row every minute, so it works across restarts. It does not fire if the hive-app container itself is
down.

- **Topic:** `home-monitoring-hive-auth-ntfy-<guid-no-dashes>`. ntfy.sh topics are public,
  so the GUID is the only secret: set the full `ntfy.topic_url` only in the Pi's
  `config.yml`, never in the repo. Rotating it means editing that value and resubscribing
  in the ntfy app.
- **Quiet hours:** nothing is sent between `ntfy.quiet_hours.start` and
  `ntfy.quiet_hours.end` (quoted `"HH:MM"` text, default `"22:00"` to `"08:00"`, read in the
  configured `timezone`). What was due goes out when the window ends; an outage that starts
  and heals inside it sends nothing.
- **Format:** the title is `<app>: <short event>`; the body is one or two plain sentences
  with no timestamp (ntfy adds one); priority is `high` when action is needed and `default`
  for recovery; `Click` is set only when a useful link exists.

| Notification | Title | Priority | Tags | Click |
| --- | --- | --- | --- | --- |
| Data lost | `hive-app: Hive data lost` | `high` | `warning` | the [runbook](deployments/hive-app/REAUTH_RUNBOOK.md) on `main` |
| Still lost (every 3 hours) | `hive-app: Hive data still lost` | `high` | `warning` | the runbook |
| Data restored | `hive-app: Hive data restored` | `default` | `white_check_mark` | none |
| Presence signal lost | `hive-app: presence signal lost` | `high` | `warning` | none |
| Presence signal still lost (every 3 hours) | `hive-app: presence signal still lost` | `high` | `warning` | none |
| Presence signal restored | `hive-app: presence signal restored` | `default` | `white_check_mark` | none |
| Heating unreachable | `hive-app: Hive heating unreachable` | `high` | `warning` | none |
| Heating still unreachable (every 3 hours) | `hive-app: Hive heating still unreachable` | `high` | `warning` | none |
| Heating reachable again | `hive-app: Hive heating reachable again` | `default` | `white_check_mark` | none |
| Weather jobs overdue | `hive-app: jobs overdue` | `high` | `warning` | none |
| Weather jobs still overdue (every 3 hours) | `hive-app: jobs still overdue` | `high` | `warning` | none |
| Weather jobs recovered | `hive-app: jobs recovered` | `default` | `white_check_mark` | none |

The body of a lost message gives how long data has been missing and the first line of
the latest failed poll reason (posted to the public topic as is, so errors must not carry
secrets). A restart forgets what was already sent: you may get one repeat "lost" message,
and no "restored" message if the data returns before it. "Restored" is only sent after a lost message was actually delivered, and gives
the outage length. The presence alerts follow the same rules, judged from the open
presence period.

octopus-app sends its own **Outage Alert** when a Tick job is Overdue: the Due Time it
had 2 hours ago still has no success ([ADR-0046](.agent-docs/adr/0046-octopus-app-alerts-once-per-outage-when-a-tick-job-is-more-than-2-hours-overdue.md)).
One push lists every Overdue job as failing, skipped or not run; `octopus-app: jobs still
overdue` repeats every 3 hours; `octopus-app: jobs recovered` gives the outage length. It
uses the optional `ntfy:` section of octopus-app's `config.yml` (same format and quiet
hours) and sends nothing while octopus-app itself is stopped.

hive-app sends the same Outage Alert, titled `hive-app: ...`, for its weather jobs only:
the hourly observation and forecast refreshes, which run on a hive-app Tick at :05 and
retry 10 minutes after a failure. The heating poll, presence and the watchdogs keep their
own timers and alerts above
([ADR-0047](.agent-docs/adr/0047-hive-app-runs-only-its-weather-jobs-on-a-tick.md)). It
uses hive-app's existing `ntfy:` section.

Separately, a daily job at 03:05 (configured timezone) logs a WARNING, with how long it has
lasted, if the open presence period is No One Is Home. It is not an ntfy message and
ignores quiet hours.

## Running

### First-time deployment

1. **Edit the bind-mount paths.** `deployments/octopus-app/docker-compose.yml`,
   `deployments/hive-app/docker-compose.yml`, and
   `deployments/mariadb/docker-compose.yml`'s `volumes:` entries
   (`/mnt/media/pi-media/containers/...`) are host-specific placeholders — change them
   to real paths on your machine before doing anything else. Per container (named as
   described under Configuration) you need these host directories/files:
   - for each app: a config directory (mounted to `/config`) and a log directory
     (mounted to `/log`)
   - for `home-monitoring-db`: a data directory (mounted to `/var/lib/mysql`) and a log
     directory (mounted to `/var/log/mysql`, writable by the MariaDB user)
   - the repo's `data/mariadb/init.sql` copied to `home-monitoring-db/config/` (mounted
     read-only to `/docker-entrypoint-initdb.d/init.sql`)
   - the repo's `data/mariadb/logging.cnf` copied to `home-monitoring-db/config/`
     (mounted read-only into `/etc/mysql/conf.d/`; it enables the error and slow-query
     logs, so server errors go to `home-monitoring-db/log/error.log` and no longer
     appear in `docker logs`)
   - the repo's `data/mariadb/memory.cnf` copied to `home-monitoring-db/config/`
     (mounted read-only into `/etc/mysql/conf.d/`; it shrinks the unused Aria and key
     buffers). On an existing deployment, copy it before applying the compose change,
     or Docker creates a directory at the missing path. The compose file also caps the
     container at 512 MB with no swap, which Docker only enforces if the Pi's kernel
     boots with `cgroup_enable=memory` in `/boot/firmware/cmdline.txt`; without it the
     cap is silently ignored. Check it is enforced with
     `docker stats --no-stream home-monitoring-db`, which should show a limit of
     `512MiB`, not `0B`
2. **Create `config.yml`** from the app's `config.yml.template` (see Configuration above) and
   place it at the path you chose for the app's config bind mount.
3. **Create `.env`** from `.env.template` in the repository root — the directory you'll
   run `docker compose` from in the next step. Compose reads `.env` relative to the
   current working directory it's invoked from, not relative to the `-f` compose file,
   so it must live at the root even though the compose file itself is under
   `deployments/`. Fill in `MARIADB_USER`/`MARIADB_PASSWORD` to match the values you put
   in `config.yml`.
4. **Start the stack** (the combined `deployments/docker-compose.yml` `include:`s the
   three per-service files above — this is the file to actually run):

   ```bash
   docker compose -f deployments/docker-compose.yml up -d
   ```

   On first run, MariaDB initializes its (empty) data directory: it creates the
   `home_monitoring` database (via the mounted `init.sql`) and the app's MariaDB user
   (via the `.env` credentials), then reports healthy. The `octopus-app` container
   waits for that healthcheck before starting, connects, runs its additive schema
   sync (creating every table from scratch — see
   [ADR-0005](.agent-docs/adr/0005-additive-only-schema-sync.md)), and begins polling.
5. **Verify it worked:**

   ```bash
   docker compose -f deployments/docker-compose.yml logs -f octopus-app
   ```

   Look for the settings-loaded and schema-sync log lines, followed by consumption
   retrieval starting. `docker compose -f deployments/docker-compose.yml ps` should
   show all three containers `Up` (`home-monitoring-db` as `healthy`).

### Subsequent deployments (updates, restarts, redeploys)

- **New image version**: `docker compose -f deployments/docker-compose.yml pull && docker compose -f deployments/docker-compose.yml up -d`
  — the `home-monitoring-db` data directory already exists, so `.env` is not re-read; the app
  container is simply replaced and re-runs its (idempotent, additive-only) schema sync
  against the existing database on startup. `watchtower` (see each per-service compose
  file's `com.centurylinklabs.watchtower.enable` label) does this automatically on its
  own schedule if it's running on the host — a manual `docker compose pull` is only
  needed for an out-of-schedule update.
- **Config changes** (`config.yml`, e.g. `refresh_interval_hours`): edit the file, then
  `docker compose -f deployments/docker-compose.yml restart octopus-app` — no
  rebuild or pull needed.
- **Changing the MariaDB app user's password**: editing `.env` alone does **not**
  change it on an already-initialized database — you'd need to update the password in
  MariaDB directly (e.g. `ALTER USER`) and in `config.yml` together. `.env` only
  matters again if the data volume is wiped and MariaDB re-initializes from empty.
- **A brand new table/column** added by a future feature: no manual DDL step needed —
  the schema sync creates it automatically on the next `octopus-app` startup.
- **A table or column a feature stops using**: the schema sync never drops anything, so
  the old table or column stays until you drop it by hand. The 2026-11-04 heating-model
  clean-up ([ADR-0030](.agent-docs/adr/0030-learned-heating-model-and-its-adoption-by-the-cost-forecast.md))
  needs this, in two phases, because `watchtower` may replace the image before you run any SQL.
  Run each statement with
  `docker exec -e MYSQL_PWD home-monitoring-db mariadb -u<user> home_monitoring -e "<SQL>"`
  (export `MYSQL_PWD` as the app user's password first).
  1. **First, before the new image runs** (safe with the old and the new code): the new code
     no longer writes `label`, so let the column be empty.

     ```sql
     ALTER TABLE heating_model MODIFY COLUMN IF EXISTS label VARCHAR(20) NULL;
     ```

  2. **Then pull and restart `octopus-app`**, check its log shows a clean start, and **last**
     drop what is no longer used:

     ```sql
     DROP TABLE IF EXISTS heating_day_verdict, heating_week;
     ALTER TABLE heating_model
       DROP COLUMN IF EXISTS upper_threshold,
       DROP COLUMN IF EXISTS noise_base,
       DROP COLUMN IF EXISTS noise_per_degree_day,
       DROP COLUMN IF EXISTS noise_floor,
       DROP COLUMN IF EXISTS thermostat_threshold,
       DROP COLUMN IF EXISTS heating_days,
       DROP COLUMN IF EXISTS non_heating_days,
       DROP COLUMN IF EXISTS label;
     ```

  Run step 1 before the new image is pulled. If the image starts first, nothing breaks
  until the latest fit is 7 or more days old. From then on every daily run tries to refit
  and fails to save the model, usable or not, because `label` is still required. The job
  logs the error and rewrites no forecast, so the expected-gas bars run out once the last
  forecast day has passed. Run step 1 and the next daily run recovers.

### Backfilling weather history

hive-app checks at every Tick (each :05, :15 and so on) whether the stored weather
history for the current Weather Location reaches back to 2024-07-24, and runs this
automatically when it doesn't (recorded in `job_run` as `weather_history_backfill`; a
Tick with nothing to do writes no row). It starts on its own once a location is first
cached, and a failed run is retried at the next Tick. The same hand-run command fills hourly weather from
Open-Meteo's archive, from 2024-07-24 or a chosen `--start`, for the cached Weather
Location. Rows are labelled `open-meteo-archive`, live rows are left untouched, and
repeating a range is safe (rows are replaced, not duplicated).

```bash
docker exec hive-app python -m hive_app.weather_backfill --config-file /config/config.yml
```

- `--start YYYY-MM-DD` backfills from a different first day.
- hive-app must have resolved a location first; the command never geocodes.
- Chunks are fetched newest first. If a chunk fails, the message ends "Repeat from
  `<date>`" (the run's first day, since older chunks were never fetched); re-run with
  `--start <date>`. An interrupted automatic run needs no action: it leaves the oldest
  stretch missing, so the next Tick runs it again.
- It finishes with a completeness report of hours per local day, up to yesterday.
- After a database wipe or restore, the newest few days are refilled with the archive's
  provisional values; a week or so later, re-run with `--start` a fortnight back to
  replace them with the final reanalysis.
