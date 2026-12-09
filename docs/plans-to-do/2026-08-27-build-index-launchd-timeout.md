---
title: "build_index.py times out under launchd but runs in 4 min by hand"
type: "plan"
status: "QA Needed"
priority: "P2"
project: "instapaper-archive"
created: 2026-08-27
completed:
effort: "S - diagnose QoS, one plist or pipeline change"
linked_issue: "https://github.com/adamthede/project-instapaper-archive/issues/32"
linked_pr: "https://github.com/adamthede/project-instapaper-archive/pull/33"
---

# build_index.py times out under launchd but runs in 4 min by hand

## Evidence

Two consecutive nights (2026-08-26, 2026-08-27), the nightly matter-sync
pipeline logged:

    ERROR build_index.py timed out after 1h. The Markdown files are written and safe; re-run it by hand.

Both mornings the same script, run by hand from a terminal, completed in ~4
minutes (17,317-row Parquet index). The 8/26 failure was initially blamed on
post-macOS-update Spotlight reindexing; the 8/27 recurrence on a quiet night
kills that theory. The site deploy still succeeds each night but renders from
the last-good index, so freshness silently degrades if this keeps failing.

## Leading suspect

launchd background jobs run at Utility/Background QoS and macOS throttles
their disk I/O aggressively; a pandas/parquet full-archive scan is exactly the
workload that starves. Terminal runs get user-interactive QoS, hence 4 min.

## Candidate fixes (pick after confirming)

1. Confirm with `taskpolicy -b` reproduction by hand (should crawl) or check
   the job's QoS at runtime
2. Plist fix: `ProcessType: Interactive` (or `LowPriorityIO: false`) on
   com.thedetech.article-sync.matter
3. Or wrap the build_index subprocess in `taskpolicy -c utility` override
4. Or reorder: run build_index FIRST in the pipeline while the 1h budget is
   fresh (does not fix throttling, only masks)

## Update 2026-12-08 (issue #32)

The leg timed out four mornings running, 5 to 8 December, after taking 54 and
44 minutes on the two good mornings before (3 and 4 December) against an
18m36s hand run. Issue #32 takes a different route from the candidates above:
make the walk incremental so a normal night re-reads a handful of files, and
make a failed leg visible on the site and in the heartbeat. The QoS and
schedule findings, and any plist change, go to Adam on the PR.

QoS throttling is now measured, not suspected: the same 315 local files parse
in 3.78 s at normal priority and 1,667.72 s under `taskpolicy -b` on a busy
machine; an incremental build took 2m42s at normal priority (nothing
changed) and 44m37s under `taskpolicy -b` (25 files re-read).

## done_when

- [ ] Root cause confirmed (QoS throttling proven or disproven)
- [ ] Nightly run completes build_index inside its budget two consecutive nights
- [ ] No more "re-run it by hand" mornings

## Post-Deploy Checklist

- [ ] After merge, pull main in the main checkout and seed the cache with one
      hand run: `.venv/bin/python scripts/core/build_index.py` (full, 20 to 30
      minutes; prints `Mode: full (no cache)`).
- [ ] The first nightly run after merge finishes its index leg in under 10
      minutes (`matter-sync.err.log`: "Rebuilding Parquet index" to "Index
      rebuilt"; the last line names `incremental` and how many files it re-read).
      Holds with the plist priority change proposed on the PR; under the current
      background policy a busy morning can still take about 45 minutes. If it
      is slow, the phase lines' timestamps (`[HH:MM:SS +N.Ns]`, and "imports
      took" on the first line) say which phase took the time.
- [ ] If the plist priority change is approved, apply it outside 07:30 to
      about 09:30: `launchctl bootout` kills a running instance of the job.
- [ ] The second nightly does the same (done_when above).
- [ ] The nightly heartbeat carries `"index_stale": null` on a good night.
- [ ] The live home page shows no stale note and its dateline reads today.
