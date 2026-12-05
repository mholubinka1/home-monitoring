> Work complete — PR ready to merge.

# Issues: bugfix-daily-gas-dashed-forecast-line

## Daily Gas: dashed outdoor forecast starts at the last observed daily mean

**GitHub issue**: #902

**Blocked by**: None

**User stories**: 1, 2, 3, 4, 5

### What to build

On the heating dashboard's Daily Gas and Outdoor Temperature panel, query F (the dashed outdoor forecast) gets a `latest` anchor, copying the temperature panel's seam. Its first point is the newest complete observed London day before today, computed exactly as query C computes the solid outdoor mean. The forecast days from today follow, unchanged. Update the queries document to match and measure F on a throwaway copy on the Pi. No app change and no deploy: import the dashboard.

### Acceptance criteria

- [x] Given yesterday is a complete observed day, when the Daily Gas panel loads, then the dashed outdoor forecast's first point is yesterday's observed mean at yesterday's London midnight (the point the solid line ends on), followed by today and the next 6 forecast days.
- [x] Given yesterday is incomplete, when the panel loads, then the dashed line starts at the newest complete observed day before today, which is the solid line's last point.
- [x] Given today already has some hourly readings, when the panel loads, then today is never the anchor.
- [x] Given the panel loads, when the predicted bars are drawn, then past days still come only from Locked Gas Predictions, with no rebuilt days.
- [x] Given query F has changed, when the queries document is read, then it carries the new F verbatim, with F's throwaway-copy measurement recorded.

---
