# QA: re-reads on the week page (issue #34), 2026-12-16

Six crops of one week page, built from invented data, before and after this
branch. Only the two changed regions are shot: the header (a new data note)
and the article roster (a new "opened again" mark).

## How they were made

- Input: one invented synthesis file, `2026-W50.md`, with four articles: one
  first read and three marked `reread: true` with a `first_read` date, plus a
  `data_note` in the stale-Sunday state (Matter last synced Sun Dec 13, 07:30,
  12.5 hours before the summary). Titles and URLs are invented.
- Before: `site/generate.py` from `origin/main` (8081fb8) on that file. Main
  ignores the new keys, so its roster shows the same four rows unmarked and
  its header has no note.
- After: this branch's `site/generate.py` on the same file.
- Output went to a scratch directory, served on 127.0.0.1 and shot with a
  private headless Chrome (installed Chrome through a cached playwright-core,
  `newContext({viewport})`, device scale factor 1). Nothing was deployed.
- `scrollWidth` equalled the viewport width at 1400 and 390, before and
  after: no horizontal overflow.
- Compressed to a 128-colour palette with Pillow.

## Mockup

There is no approved mockup for this change. It adds one mark to an existing
roster row and one note in the header's existing provenance style; both need
Adam's eye before the PR is called ready.

## Files

| File | What it shows |
|---|---|
| `roster-before-desktop-1400.png` | Week page roster, desktop 1400 px, main: four rows, no marks |
| `roster-after-desktop-1400.png` | Same roster, this branch: three rows carry "opened again - first read <date>" |
| `roster-before-phone-390.png` | Week page roster, phone 390 px, main |
| `roster-after-phone-390.png` | Same roster, phone 390 px, this branch: the mark wraps before the date |
| `header-after-desktop-1400.png` | Week page header, desktop 1400 px: the stale-data note under the date range |
| `header-after-phone-390.png` | Week page header, phone 390 px: the same note |
