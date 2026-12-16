---
title: "Weekly synthesis: a re-read counts as read this week, and the summary says how fresh its data is"
status: "QA Needed"
priority: "P2"
project: "articles"
created: 2026-12-16
issue: "https://github.com/adamthede/project-instapaper-archive/issues/34"
linked_pr: "https://github.com/adamthede/project-instapaper-archive/pull/35"
---

# Weekly synthesis: re-reads count, and stale data is said plainly

The spec is [issue #34](https://github.com/adamthede/project-instapaper-archive/issues/34).
Adam, 16 Dec 2026: "I think, yes, a re-read should qualify as a 'read this
week' item."

- A week of re-reads gets a summary; each re-read is marked "opened again"
  with its first-read date, and no article is listed twice.
- The Sunday job does not refresh the index itself (the Matter sync has no
  run lock); every summary records `data_as_of` and, when the data stops
  short of the week's end, says so with its age in hours.
- The week page shows both.

## Post-Deploy Checklist

- [ ] Catch up 2026-W50 by hand (command in the PR's checklist) and confirm
      `synthesis/2026-W50.md` exists with `rereads` above 0
- [ ] After the next 07:30 nightly, the W50 week page shows the
      "opened again" marks
- [ ] Sunday 2026-12-20 20:00: `synthesis/2026-W51.md` carries
      `data_complete: false` and a `data_note` of about 12.5 hours, and the
      weekly heartbeat carries `data_age_hours`
