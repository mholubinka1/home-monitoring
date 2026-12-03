> Work complete — PR ready to merge.

# Issues: chore-thermostat-poll-read-model

## Thermostat Poll value, with the Comfort rules switched to it

**GitHub issue**: #864

**Blocked by**: None

**User stories**: 1, 2, 3, 4, 9

### What to build

A new Thermostat Poll module in octopus-app holds the frozen, slotted Thermostat Poll value: when it was polled, room and target temperature, mode, state, boost and Hive Online. It carries three facts:

- Heating On: state ON or boost, with offline polls included.
- Evidence Poll: Hive Online not false.
- Holds a temperature: an Evidence Poll whose target rounds to the same half degree.

The value moves out of the data model module. The comfort read returns it, and the Comfort module's private reachable and holds rules give way to the value's facts. The Quiet Day heating check is spelled as Evidence Poll and Heating On. The glossary gains Thermostat Poll, Heating On, Evidence Poll and Hands Off. No behaviour changes.

### Acceptance criteria

- [x] Given a poll with state ON, or state OFF with boost, when heating_on is asked, then it is true; and given state OFF or None with no boost, then false.
- [x] Given an offline poll with state ON, when heating_on is asked, then it is still true.
- [x] Given online true or NULL, when is_evidence is asked, then true; and given online false, then false.
- [x] Given target 19.0, when holds(19.2) is asked, then true; holds(19.5) is false; and an offline poll or one with no target holds nothing.
- [x] Given the Comfort Day job tests, when they run after the switch, then they pass unchanged.

---

## One window read of Thermostat Polls

**GitHub issue**: #865

**Blocked by**: #864

**User stories**: 1, 2, 5, 8

### What to build

The client's window read returns Thermostat Polls for [start, end), oldest first. It selects the 7 scalar columns and never the schedule JSON. These callers move over to it, and to Heating On, in place of tuples:

- Heating Intervals and the thermal model;
- the thermal, Heating Interval and Comfort Day jobs;
- the Room Forecast's heating history.

The heating-polls and comfort-polls reads, `poll_is_on` and the tuple aliases are deleted. The thermal job's peak memory is measured, main against the branch. No behaviour changes.

### Acceptance criteria

- [x] Given polls before, inside and at the end of a window, when the window is read, then only [start, end) come back, oldest first, with all 7 fields.
- [x] Given hive-app's table missing, when the window is read, then the result is empty.
- [x] Given the thermal, Heating Interval, Comfort Day and Room Forecast job suites, when they run after the switch, then they pass with only mechanical tuple-to-poll edits in three files.
- [x] Given 60 days of generated polls in a SQLite throwaway, when the thermal job's read plus build_steps runs on main and on the branch, then the branch's tracemalloc peak is recorded and is no more than about 10 MB above main's. (Measured: main 16.4 MB, branch 20.4 MB, +4.0 MB; same 43,245 polls, 8,640 steps, 396 starts.)

---

## The latest Thermostat Poll read, and the behaviour-neutral proof

**GitHub issue**: #866

**Blocked by**: #865

**User stories**: 1, 5, 6, 7

### What to build

The client's latest read returns the newest Thermostat Poll at or before an instant, or the newest overall, in place of the 5-tuple heating-status read. The Room Forecast job reads its fields by name. Its held-target rule stays where it is and takes the poll's mode, target and boost. An old-vs-new script then proves that main and the branch agree. No behaviour changes.

### Acceptance criteria

- [x] Given several polls, when the latest at or before a bound is read, then the newest at or before it comes back as a Thermostat Poll; and with no bound, the newest overall.
- [x] Given hive-app's table missing, when the latest is read, then it is None.
- [x] Given the Room Forecast job suites, when they run after the switch, then they pass unchanged.
- [x] Given generated polls (None values, offline, boost with state OFF, half-degree targets), when the old-vs-new script compares main's functions with the branch's, then there are zero mismatches, and a planted mutation is caught. (600 scenarios, 13,800 results, 0 mismatches; NULL-online-not-evidence mutation: 414 caught; offline-not-Heating-On mutation: 2,132 caught.)

---
