---
title: "Weekly synthesis: says how fresh its data is, fails visibly when it is not, and runs Monday morning"
status: "QA Needed"
priority: "P2"
project: "articles"
created: 2026-12-16
issue: "https://github.com/adamthede/project-instapaper-archive/issues/34"
linked_pr: "https://github.com/adamthede/project-instapaper-archive/pull/35"
---

# Weekly synthesis: data freshness and a Monday-morning run

From [issue #34](https://github.com/adamthede/project-instapaper-archive/issues/34),
rescoped on [PR #35](https://github.com/adamthede/project-instapaper-archive/pull/35)
on 16 Dec 2026. Adam: "That must be the app. I didn't read 29 articles last
week." The "opened again" events are Matter touching finished articles
([issue #36](https://github.com/adamthede/project-instapaper-archive/issues/36)),
so re-reads are not counted anywhere, and main's `rereads_recorded` stat is
removed. Adam on D18: "For D18 I agree with your recommendation" (rescope plus
the Monday-morning schedule).

- Every summary records `data_as_of`, `data_age_hours` and `data_complete`,
  in its frontmatter and in the weekly heartbeat.
- When the data stops short of the week's end, the summary, the log and the
  week page say so in plain words with the age in hours, the run exits 1 and
  the heartbeat reads `fail`. A summary already written from complete data is
  kept, not replaced.
- An unreadable Matter manifest fails the run and writes nothing.
- The job moves from Sunday 20:00 to Monday 09:00, after the 07:30 nightly
  sync, so a normal week is complete. The repo template changes; Adam installs
  it.

## Post-Deploy Checklist

- [ ] Install the Monday plist (command in the PR's checklist) and confirm
      `plistlib` reads `{'Weekday': 1, 'Hour': 9, 'Minute': 0}` from the
      installed copy
- [ ] Catch up 2026-W50 by hand (command in the PR's checklist): expect
      "Wrote ... (1 articles, 2705 words read)." and exit 0
- [ ] After the next 07:30 nightly, the W50 week page is live with one article
      and no data note
- [ ] Monday 2026-12-21 after 09:00: `synthesis/2026-W51.md` exists with
      `data_complete: true`, and the weekly heartbeat reads `outcome: ok` with
      `data_complete: true`
- [ ] Command-center follow-up: the cockpit's hardcoded fallback for
      `weekly-synthesis` in `scripts/cockpit/launchd_stats.py` still says
      Sunday 20:00
