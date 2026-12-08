# QA: the stale-index note (issue #32), 2026-12-08

Two screenshots of the built home page in the stale state, taken from this
branch's `site/generate.py` and nothing else.

## How they were made

- Input: a copy of the live `data/archive_index.parquet` (rebuilt by hand on
  2026-12-08 at about 13:10) and the vault's `synthesis/` directory, read only.
- A status file beside the copied index, written by hand to the state the
  nightly would have left on the morning of Tuesday, December 8, 2026: last
  good rebuild 2026-12-04T14:22:10Z (08:22 local, the 4 Dec "Index rebuilt"
  log line), failing since 2026-12-05T14:52:04Z (08:52 local, the first
  timeout), 4 attempts, reason "build_index.py timed out after 1h".
- `site/generate.py --out <scratch>/_site --index <scratch>/archive_index.parquet`
  with the main checkout's unread files passed explicitly, so the page row is
  the production row. Output went to a scratch directory; nothing was deployed.
- Shot with a private headless Chrome for Testing 158 through Playwright, with
  a real viewport (`newContext({viewport})`, not `--window-size`, which clamps
  narrow windows on this Mac), device scale factor 1. `scrollWidth` equalled
  the viewport width at both sizes: no horizontal overflow.
- Compressed to a 128-colour palette with Pillow.

## Fidelity to the mockup

`docs/mockups/2026-12-08-index-stale-note.html` rendered alone at the same two
viewports differs from these screenshots by **0 pixels** at 1400x1000 and at
390x844 (Pillow `ImageChops.difference`, empty bounding box). No departures.

The counts on the page are today's (16,807 articles), not 4 December's: the
note is the thing under test, and the copy of the index is today's.

## Files

| File | What it shows |
|---|---|
| `stale-desktop-1400.png` | Home page (cover), stale state, desktop 1400 px, top of the page |
| `stale-phone-390.png` | Home page (cover), stale state, phone 390 px, top of the page |
