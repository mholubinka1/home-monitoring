> Work complete — PR ready to merge.

# Issues: chore-comfort-window-module

## Comfort Window module, with the Room Forecast switched to it

**GitHub issue**: #861

**Blocked by**: None

**User stories**: 1, 2, 5

### What to build

A new Comfort Window module in octopus-app gives a Local Day's window as one dated value. The value carries:

- the day it opens on;
- its local opening and close;
- its stored span;
- the instant its day is settled from.

The module also lists the windows still open at a moment, through a given day. The per-weekday config class `ComfortWindow` is renamed `WindowTimes`; the YAML is unchanged. The Room Forecast's `comfort_window` is removed, and its held spans come from the module. The direct `comfort_window` tests move to the new module's tests. No behaviour changes.

### Acceptance criteria

- [x] Given the default windows, when Friday 2026-11-20's window is asked, then it opens 07:30 Fri and closes 00:30 Sat, and its day is Friday.
- [x] Given a window ending 00:00, when its day's window is asked, then it closes at the midnight ending that day.
- [x] Given a window whose start equals its end, when its day's window is asked, then it closes 24 hours later.
- [x] Given Saturday 2026-03-28's window closing 00:30 on the spring change day, when its stored span is asked, then the close is 00:30 GMT; and given a summer day, then both ends are one hour behind local.
- [x] Given a window closing at or before midnight, when settled_from is asked, then it is the next local day's start; and given one closing 00:30, then it is the stored close.
- [x] Given the moment 00:15 on Saturday and Friday's window closing 00:30, when the windows open from it through Sunday are asked, then Friday's window comes first, followed by Saturday's and Sunday's; and at 00:45 Friday's is left out.
- [x] Given the Room Forecast and Room Forecast job tests, when they run after the switch, then they pass with only the WindowTimes rename.

---

## Comfort Day job uses the Comfort Window module

**GitHub issue**: #862

**Blocked by**: #861

**User stories**: 3, 4, 5, 6

### What to build

The Comfort Day job takes each day's window from the Comfort Window module:

- its settle time is the window's settled-from instant;
- the day before's tail closes at the window's stored close;
- a day's evidence runs to the window's settled-from instant, replacing the separate evidence-end calculation.

The job no longer imports the Room Forecast. The Comfort module's functions still receive plain stored instants. A throwaway diff script shows the old and new code agree. No behaviour changes.

### Acceptance criteria

- [x] Given the Comfort Day job tests, when they run after the switch, then they pass unedited.
- [x] Given the Comfort Day job module, when its imports are read, then it no longer imports the Room Forecast.
- [x] Given the old and new code and generated windows (overnight, same-day, 00:00, equal ends) on every day of 2026, when the diff script runs, then the window spans, settle times, tails, evidence ends and held-span windows match with zero mismatches.

---
