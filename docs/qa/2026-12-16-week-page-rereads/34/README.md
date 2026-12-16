# QA: the data-freshness note on the week page (issue #34), 2026-12-16

Two crops of one week page's header, built from invented data, showing the
one visible change in PR #35 as rescoped: a note under the date range when
the week's data did not reach the end of the week. Main has no note there,
so there is no before shot.

## How they were made

- Input: one invented synthesis file, `2026-W50.md`, carrying
  `data_note: 'Matter was last synced Sun Dec 13, 07:30 CST, 12.5 hours
  before this summary: anything read after that is not counted here.'`
  Titles and URLs in it are invented.
- This branch's `site/generate.py` on that file, output to a scratch
  directory served on 127.0.0.1 and shot with a private headless Chrome
  (installed Chrome through a cached playwright-core,
  `newContext({viewport})`, device scale factor 1). Nothing was deployed.
- `scrollWidth` equalled the viewport width at 1400 and 390: no horizontal
  overflow.
- Compressed to a 128-colour palette with Pillow.
- After the rescope (the "opened again" roster mark removed), the header was
  shot again from the rescoped code: 0 differing pixels against these two
  images at both widths, so they stand. The four roster shots from the first
  scope were removed with the mark.

## Mockup

There is no approved mockup. The note uses the header's existing provenance
style (the same line that says a week's dates are approximate); it needs
Adam's eye before the PR is called ready.

## Files

| File | What it shows |
|---|---|
| `header-after-desktop-1400.png` | Week page header, desktop 1400 px, stale state: the note under the date range |
| `header-after-phone-390.png` | Week page header, phone 390 px, stale state: the same note, wrapped |
