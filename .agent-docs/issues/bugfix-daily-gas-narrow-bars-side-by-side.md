> Work complete — PR ready to merge.

# Issues: bugfix-daily-gas-narrow-bars-side-by-side

## Daily Gas: narrow the bars so actual and estimate stand side by side inside their day

**GitHub issue**: #904

**Blocked by**: None

**User stories**: 1, 2, 3, 4, 5, 6

### What to build

On the heating dashboard's Daily Gas and Outdoor Temperature panel, every bar is about 14 hours wide, so today's estimate (stamped at local noon) runs past midnight and reads as tomorrow's, and an actual and an estimate on the same day would overlap. Give the six bar fields (actual and estimated, kWh and pounds) a kept null 12 hours after each point, so Grafana 10.4 draws each bar about 7 hours wide: actual in the morning half, estimate in the afternoon half, never across midnight. Anchors, queries and the outdoor lines are unchanged. Reword the panel description and the queries document's Daily Gas prose to match. Importing the dashboard is the only deploy.

### Acceptance criteria

- [x] Given the Daily Gas panel, when Grafana draws any of the six bar fields (kWh and pounds, actual and estimated), then each inserts a null 12 h after every point and keeps it (insertNulls 12 h, spanNulls off), so each bar is about 7 h wide.
- [x] Given a day with both figures, when the panel draws it, then the actual bar starts at local midnight and the estimate at local noon, both drawn after their time, so they stand side by side inside the day.
- [x] Given the outdoor mean and forecast lines, when the bar settings change, then the lines keep their own null settings and stay at local midnight.
- [x] Given the queries document, when the panel description and its Daily Gas prose are read, then they say the actual sits in the morning and the estimate in the afternoon, about 7 h each.

---
