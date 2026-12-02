> Work complete — PR ready to merge.

# Issues: chore-weekly-schedule-module

## Deepen Local Day and remove the private time copies

**GitHub issue**: #856

**Blocked by**: None

**User stories**: 9, 10, 11

### What to build

The Local Day module in the common library gains four functions:

- a local day's start as a stored instant (naive UTC);
- a stored instant as local wall time;
- minutes past local midnight, optionally rounded up;
- a local span as stored instants, its end never before its start.

The Comfort Day job, the Heating Interval job and the Room Forecast job switch to them. Their private `_day_start`, `_naive_utc_start_of`, `_local` and `_instants_of` copies are deleted. No behaviour changes.

### Acceptance criteria

- [x] Given the spring clock change, when a local day's start is asked for 29 March and 30 March, then they are 23 hours apart as stored instants.
- [x] Given a stored instant in summer time, when it is asked as local wall time, then it is one hour ahead of the stored value.
- [x] Given an instant at 06:25:30 local, when minutes past local midnight are asked rounded up, then the answer is 386, and 385 without rounding up.
- [x] Given a local span that ends inside the spring change's skipped hour, when it is asked as stored instants, then its end is never before its start.
- [x] Given the Comfort Day, Heating Interval and Room Forecast job tests, when they run after the switch, then they pass unedited.

---

## Weekly Schedule read half in the common library

**GitHub issue**: #857

**Blocked by**: #856

**User stories**: 1, 3, 4, 11

### What to build

A new Weekly Schedule module in the common library defines `WeeklySchedule`, built from any Hive week payload without raising. It can:

- say whether the week is readable, under today's `parse_schedule` rules;
- answer the target in force at a local moment, with the previous day's last target holding before a day's first slot;
- give a local day's slots as stored instants, with the clock-change rule applied inside: a slot in the skipped hour is dropped, and each slot ends at the next one's start.

octopus-app's room forecast maths and Room Forecast job use it. `DAY_NAMES`, `parse_schedule`, `target_at`, `schedule_slots` and the job's slot clamping are removed. `schedule_target_at_step` stays in the room forecast maths and asks the WeeklySchedule. The direct schedule tests move to the common library, and the originals are deleted. No behaviour changes.

### Acceptance criteria

- [x] Given a payload missing a weekday, or with a non-integer start or a non-numeric target, when a WeeklySchedule is built from it, then it reports itself unreadable and nothing raises.
- [x] Given Tuesday's first slot at 05:40 and Monday's last target 7 °C, when the target in force at 05:00 on Tuesday is asked, then it is 7 °C.
- [x] Given a slot at 05:40–06:25 at 19 °C, when that day's slots are asked, then they come back as stored instants with 19 °C between them and the surrounding targets either side.
- [x] Given the spring change day with a slot starting at 01:30 local, when that day's slots are asked, then that slot is dropped and the slot before it ends where the next begins.
- [x] Given the autumn change day, when its slots are asked, then the last slot ends at the next local midnight, 25 hours after the day's start.
- [x] Given the Room Forecast job tests, when they run after the switch, then they pass unedited.

---

## Weekly Schedule write half and Plan Slot

**GitHub issue**: #858

**Blocked by**: #857

**User stories**: 1, 2, 5, 6, 7, 8, 10, 11, 12

### What to build

`WeeklySchedule` gains:

- writing a Comfort Plan into the week, which returns a new WeeklySchedule with today and tomorrow replaced and every other day kept as Hive's raw payload;
- validate, raising `WeekRuleError` with today's messages;
- fingerprint, unchanged from today;
- conversion to a payload.

A frozen Plan Slot record (opening day, starts at, ends at, target) is defined beside it. It replaces the 4-tuple that hive-app's `read_plan_slots` returns.

HeatingRetriever's build, compare and log path and the Hive client's validation use the module. hive-app's comfort schedule module is removed. The HiveSource port still takes a week payload. No behaviour changes: the same weeks are sent and the same fingerprints recorded.

### Acceptance criteria

- [x] Given a week and a plan slot at 05:40–06:25 at 19 °C for today, when the plan is written into the week and the payload is read back as a new WeeklySchedule, then today's slots are 19 °C from 05:40 to 06:25 and the Away Temperature outside that.
- [x] Given a plan slot running from 23:00 to 00:30, when it is written into the week, then its opening day closes at 23:59, and the next day opens at 00:00 with its target until 00:30.
- [x] Given Hive's week with an integer target on Thursday, when today's and tomorrow's plan is written into it, then every other day's payload is identical to Hive's.
- [x] Given two weeks that differ only in entry order and int-or-float targets, when they are fingerprinted, then the fingerprints match, and a malformed week fingerprints without raising.
- [x] Given a week with a target of 19.3 or two entries at the same minute, when it is validated, then `WeekRuleError` names the weekday and the rule.
- [x] Given plan slots stored by octopus-app, when hive-app reads them, then each is a Plan Slot with opening day, start, end and target by name.
- [x] Given the Comfort Schedule write, sent-week, Hive write and weekly-schedule tests, when they run after the switch, then they pass with only import and Plan Slot shape edits.
- [ ] Given both apps are deployed, when the next Comfort Schedule write happens, then the next poll confirms it with a matching fingerprint, no unexpected resend is logged, and today's and tomorrow's `room_forecast_slot` rows match those before the deploy.

---
