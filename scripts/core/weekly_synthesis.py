#!/usr/bin/env python3
"""Weekly reading synthesis - the cross-article layer above per-article TL;DRs.

Reads one ISO week of the archive index, computes the week's stats, and asks
the local model (LM Studio/Qwen, via the same fleet-flock plumbing as
enrich_archive_local) for a WOVEN digest: 2-4 themes, connections between
pieces, one thread-of-the-week. Output is one markdown file per week in the
vault's synthesis/ subdir - stats in frontmatter so the future week pages
(Phase 2+ of the plan) render without recomputing, prose as the body.

Settled decisions (2026-08-19): vault synthesis/ home, Sunday 20:00 cadence,
300-500 woven words, reading.adamthede.com later.

Run under the repo venv (pandas):

    .venv/bin/python scripts/core/weekly_synthesis.py [--week 2026-W33]
                                                      [--dry-run] [--out-dir D]

Default week: on Sundays (the scheduled run's day) the week ending that
evening; any other day, the last fully closed week. Regeneration overwrites -
the file is a projection of the index plus one model call, never the record
of anything unrecoverable.
"""
import argparse
import re
import datetime as dt
import json
import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
# scripts/, for the stdlib-only `matter` package (URL normalization, index status).
sys.path.insert(1, str(Path(__file__).resolve().parents[1]))
from enrich_archive_local import PINNED_MODEL, _locked_completion  # noqa: E402
from enrich_archive_gemini import INDEX_PATH  # noqa: E402
from matter import index_status  # noqa: E402
from matter.normalize import normalize_url  # noqa: E402

HEARTBEAT = Path.home() / "Library" / "Logs" / "MatterSync" / "weekly-synthesis-heartbeat.json"
MANIFEST_NAME = ".matter_manifest.json"
TOP_N = 5
MAX_HIGHLIGHT_CHARS = 4000


def _utcnow():
    return dt.datetime.now(dt.timezone.utc)


def default_week(today=None):
    """The week the scheduled run should digest. On a Sunday (the 20:00 job's
    own day) that is TODAY's ISO week - it closes at midnight and the reading
    day is effectively over; anything read after 20:00 is healed by a manual
    --week regeneration and is approximate anyway (Matter archive dates are
    day-granular UTC). On any other day: the last fully closed week."""
    today = today or dt.date.today()
    if today.weekday() == 6:
        y, w, _ = today.isocalendar()
        return f"{y}-W{w:02d}"
    monday_this_week = today - dt.timedelta(days=today.weekday())
    y, w, _ = (monday_this_week - dt.timedelta(days=1)).isocalendar()
    return f"{y}-W{w:02d}"


def parse_week(raw):
    """'2026-W5' and '2026-w05' normalize to '2026-W05'; garbage and
    nonexistent weeks (2027-W53) fail loudly with a usable message."""
    m = re.fullmatch(r"(\d{4})-[Ww](\d{1,2})", raw.strip())
    if not m:
        raise SystemExit(f"Bad --week {raw!r}: expected e.g. 2026-W33")
    y, w = int(m.group(1)), int(m.group(2))
    try:
        dt.date.fromisocalendar(y, w, 1)
    except ValueError as e:
        raise SystemExit(f"Bad --week {raw!r}: {e}")
    return f"{y}-W{w:02d}"


def week_bounds(week):
    """'2026-W33' -> (Monday date, Sunday date), ISO semantics."""
    year, wnum = week.split("-W")
    start = dt.date.fromisocalendar(int(year), int(wnum), 1)
    return start, start + dt.timedelta(days=6)


def derive_date_read(df):
    """Era-aware, mirroring the dashboard: Matter rows are dated only by a
    real archive event (positive evidence of reading); legacy/Instapaper rows
    fall back to date_saved because 11k of them have nothing else."""
    read = df["date_archived"].copy()
    non_matter = df["source"] != "matter"
    read[non_matter] = read[non_matter].fillna(df.loc[non_matter, "date_saved"])
    return read


def select_week(df, week):
    start, end = week_bounds(week)
    read = derive_date_read(df)
    # Timestamp bounds, half-open: NaT compares False on both sides, and
    # object-dtype .dt.date comparisons trip pandas on mixed NaT columns.
    mask = (read >= pd.Timestamp(start)) & (read < pd.Timestamp(end) + pd.Timedelta(days=1))
    if "content_corrupted" in df.columns:
        mask &= df["content_corrupted"] != True  # noqa: E712
    out = df[mask].copy()
    out["date_read"] = read[mask]
    return out.sort_values("date_read")


def top_values(series_of_lists, n=TOP_N):
    counts = {}
    for lst in series_of_lists.dropna():
        for v in list(lst):
            v = str(v).strip()
            if v:
                counts[v] = counts.get(v, 0) + 1
    # Singletons are alphabetical noise on a typical week (65 people all at
    # count 1); a stat that reads meaningful but is alphabetical is worse
    # than none. Emit [value, count] pairs, repeats only.
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return [{"name": v, "count": c} for v, c in ranked[:n] if c >= 2]


def load_manifest(vault):
    """The Matter sync's manifest: where a week's re-reads come from, and its
    watermark says how fresh the data is. Missing or unreadable fails the run
    (issue #34): without it a re-read-only week would read as "nothing read"."""
    path = Path(vault) / MANIFEST_NAME
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("items"), dict):
            raise ValueError("no items")
    except (OSError, ValueError) as e:
        sys.exit(f"Matter manifest unreadable ({path}): {e}. Re-reads cannot be "
                 "counted, so no summary was written.")
    return data


def _history_date(paths, lo, hi):
    """Latest `matter_reread_at` date inside [lo, hi] from the first readable
    file, or None. Raises OSError when no file can be read."""
    import frontmatter
    last_error = None
    for p in paths:
        try:
            dates = frontmatter.load(p).metadata.get("matter_reread_at") or []
        except Exception as e:  # noqa: BLE001 - unreadable/unparseable file
            last_error = e
            continue
        if isinstance(dates, (str, dt.date)):
            dates = [dates]
        inside = [str(d)[:10] for d in dates if lo <= str(d)[:10] <= hi]
        return max(inside) if inside else None
    raise OSError(f"no readable file among {paths}: {last_error}")


def select_rereads(df, items, vault, start, end):
    """The week's re-read articles as index rows, plus (events found, events
    that could not be resolved to an article).

    The manifest keeps only an item's LATEST re-read date, so an item dated
    after the window may also have been opened inside it; its file's
    `matter_reread_at` history says. That costs no file reads on the Sunday
    run (nothing is dated after today) and one per later-dated item on a
    catch-up run.

    `reread_recorded` is NOT a filter: it means the sync wrote the annotation
    that night, and is False from the second night on (already-recorded /
    already-in-file) - 987 of 998 real records on 16 Dec 2026."""
    lo, hi = start.isoformat(), end.isoformat()
    first_read = derive_date_read(df)
    by_path = {p: i for i, p in df["file_path"].items() if isinstance(p, str)}
    by_url = {}
    for i, u in df["url"].items():
        key = normalize_url(u) if isinstance(u, str) else None
        if key:
            by_url.setdefault(key, []).append(i)

    def locate(item):
        dup = item.get("duplicate_of")
        if dup:
            p = Path(dup) if Path(dup).is_absolute() else Path(vault) / dup
            if str(p) in by_path:
                return by_path[str(p)], p
        cands = by_url.get(normalize_url(item.get("url")) or "", [])
        if not cands:
            return None, None
        # Several index copies of one URL: the earliest-read one is the first read.
        best = min(cands, key=lambda i: (pd.isna(first_read[i]), first_read[i] if pd.notna(first_read[i]) else 0))
        return best, (Path(dup) if dup else None)

    picked, found, unresolved = {}, 0, 0
    for item in items.values():
        if not isinstance(item, dict) or not isinstance(item.get("reread_date"), str):
            continue
        d = item["reread_date"]
        if d < lo:
            continue
        i, dup_path = locate(item)
        if d > hi:
            if i is None:
                continue  # not in the index: could never be listed anyway
            paths = [p for p in (dup_path, df.at[i, "file_path"]) if p]
            try:
                d = _history_date(paths, lo, hi)
            except OSError:
                unresolved += 1
                continue
            if d is None:
                continue
        elif i is None:
            unresolved += 1
            continue
        found += 1
        if picked.get(i, "") < d:
            picked[i] = d

    out = df.loc[list(picked)].copy()
    out["first_read"] = first_read.loc[list(picked)]
    out["date_read"] = pd.to_datetime(pd.Series([picked[i] for i in picked], index=out.index, dtype=object))
    out["reread"] = True
    if "content_corrupted" in out.columns:
        out = out[out["content_corrupted"] != True]  # noqa: E712
    return out, found, unresolved


def _article_key(row):
    return normalize_url(row.get("url")) if isinstance(row.get("url"), str) else None


def combine_reads(new_rows, reread_rows):
    """New reads and re-reads, each article once. A re-read of something
    first read this week is that first read; two index copies or two Matter
    items for one URL are one article, listed at its latest open."""
    new_rows = new_rows.assign(reread=False)
    taken = {k for k in (_article_key(r) for _, r in new_rows.iterrows()) if k}
    keep, seen = [], set()
    for label, r in reread_rows.sort_values("date_read", ascending=False).iterrows():
        k = _article_key(r) or f"row:{label}"
        if k in taken or k in seen or label in new_rows.index:
            continue
        seen.add(k)
        keep.append(label)
    rows = pd.concat([new_rows, reread_rows.loc[keep]]) if keep else new_rows
    return rows.sort_values("date_read", kind="stable")


def data_as_of(manifest, index_path):
    """(moment, source) the week's data is current to. The manifest watermark
    is the start of the last Matter sync that finished with no errors; when
    the index rebuild has failed since, the last good rebuild is older and
    wins. (None, None) when neither is known."""
    raw = manifest.get("watermark")
    try:
        wm = dt.datetime.fromisoformat(str(raw).replace("Z", "+00:00")) if raw else None
        if wm is not None and wm.tzinfo is None:
            wm = wm.replace(tzinfo=dt.timezone.utc)
    except ValueError:
        wm = None
    stale = index_status.staleness(index_path)
    if stale and stale.last_rebuilt and (wm is None or stale.last_rebuilt < wm):
        return stale.last_rebuilt, "index"
    return wm, ("matter" if wm else None)


def freshness_fields(as_of, source, now, end, unresolved):
    """Frontmatter/heartbeat fields saying how complete the week's data is,
    and the plain-words note when it is not. Matter dates are UTC days, so
    the week is complete once the data reaches the next Monday 00:00 UTC."""
    closes = dt.datetime.combine(end + dt.timedelta(days=1), dt.time(0), tzinfo=dt.timezone.utc)
    fields = {"data_as_of": None, "data_age_hours": None,
              "data_complete": bool(as_of and as_of >= closes)}
    notes = []
    if as_of is None:
        notes.append("When Matter was last synced is unknown, so late reading this week may be missing.")
    else:
        fields["data_as_of"] = as_of.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")
        fields["data_age_hours"] = round((now - as_of).total_seconds() / 3600, 1)
        if not fields["data_complete"]:
            what = ("Matter was last synced" if source == "matter"
                    else "The archive index was last rebuilt (rebuilds have failed since)")
            when = as_of.astimezone().strftime("%a %b %-d, %H:%M %Z").strip()
            notes.append(f"{what} {when}, {fields['data_age_hours']} hours before this "
                         "summary: anything read after that is not counted here.")
    if unresolved:
        notes.append(f"{unresolved} article{'s' if unresolved != 1 else ''} opened again "
                     f"could not be found in the archive, so {'they are' if unresolved != 1 else 'it is'} not listed.")
    if notes:
        fields["data_note"] = " ".join(notes)
    return fields


def source_host(url):
    """The source is the URL's host, www stripped. Subdomains stay - the
    substacks are distinct publications, not one source. Empty for the
    ~10.5k legacy rows that carry no URL."""
    from urllib.parse import urlparse
    if not url or pd.isna(url):
        return ""
    host = urlparse(str(url)).netloc.lower()
    return host[4:] if host.startswith("www.") else host


def top_sources(rows, n=TOP_N):
    hosts = [h for h in (source_host(u) for u in rows["url"]) if h]
    counts = {}
    for h in hosts:
        counts[h] = counts.get(h, 0) + 1
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return {"distinct": len(counts),
            "repeats": [{"name": h, "count": c} for h, c in ranked[:n] if c >= 2]}


def gather_highlights(rows):
    """Adam's own words about the week's articles - the highest-signal input."""
    chunks = []
    total = 0
    matter_rows = rows[rows["source"] == "matter"] if "source" in rows.columns else rows
    for _, r in matter_rows.iterrows():
        try:
            text = Path(r["file_path"]).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if "## Highlights" not in text:
            continue
        section = text.split("## Highlights", 1)[1]
        # Stop at the next heading rather than swallowing the rest of the file.
        section = re.split(r"\n## ", section, maxsplit=1)[0].strip()
        chunk = f"From \u201c{r['title']}\u201d:\n{section}"
        if total + len(chunk) > MAX_HIGHLIGHT_CHARS:
            continue  # skip the oversized one, keep collecting small ones
        chunks.append(chunk)
        total += len(chunk)
    return "\n\n".join(chunks)


def as_list(v):
    """Parquet round-trips list columns as numpy arrays, whose truthiness is
    ambiguous - never write `v or []` against them."""
    if v is None:
        return []
    try:
        return [str(x) for x in list(v)]
    except TypeError:
        return []


def safe_int(v):
    return 0 if pd.isna(v) else int(v)


def is_reread(r):
    """Rows lacking the column, or carrying NaN in it, are first reads."""
    v = r.get("reread")
    return isinstance(v, (bool, np.bool_)) and bool(v)


def _iso_date(v):
    return None if v is None or pd.isna(v) else pd.Timestamp(v).date().isoformat()


MAX_PROMPT_ARTICLES = 40
# Matter's updated_at is the only signal of a re-read, and any edit bumps it,
# so the summary says "opened again", never "re-read" (issue #34).
REREAD_PROMPT_NOTE = ("\nArticles marked \u201copened again\u201d were first read earlier and "
                      "opened again in the reading app this week. The app does not record "
                      "whether they were read through, so do not say they were re-read in full.\n")


def build_weekly_prompt(week, rows, highlights):
    lines = []
    # Backfill weeks can hold 180+ articles (~100k chars) - enough to blow a
    # local context window SILENTLY (LM Studio truncates, exit 0). Cap the
    # prompt roster; the frontmatter roster stays complete.
    capped = rows.head(MAX_PROMPT_ARTICLES)
    for _, r in capped.iterrows():
        topics = ", ".join(as_list(r.get("topics"))[:4])
        summary = "" if pd.isna(r.get("summary")) else str(r.get("summary")).strip()
        again = f"; opened again, first read {_iso_date(r.get('first_read'))}" if is_reread(r) else ""
        lines.append(f"- \u201c{r['title']}\u201d ({safe_int(r.get('word_count'))} words; {topics}{again})\n  {summary}")
    omitted = len(rows) - len(capped)
    if omitted > 0:
        lines.append(f"(and {omitted} more articles this week, omitted for length)")
    articles_block = "\n".join(lines)
    highlight_block = f"\nThe reader's own highlights from this week:\n{highlights}\n" if highlights else ""
    if any(is_reread(r) for _, r in capped.iterrows()):
        highlight_block = REREAD_PROMPT_NOTE + highlight_block
    return f"""You are writing a weekly reading digest for the week {week}. Below are the articles one reader actually read this week, each with its summary and topics.{highlight_block}

Articles read this week:
{articles_block}

Write a woven digest of this week's reading: 300-500 words of flowing prose in 2-4 paragraphs. Find the 2-4 real themes that ran through the week and the connections BETWEEN pieces - do not summarize the articles one by one, and do not write a list. Close with a single final sentence that begins exactly with “The thread of the week”. Refer to articles naturally by their titles. Plain paragraphs only: no headers, no bullets, no numbering. Use hyphens for asides, never em dashes. Do not invent articles or facts not present above."""


def synthesize(prompt):
    return _locked_completion(prompt, temperature=0.7, max_tokens=1200)


def prev_week_stats(out_dir, week):
    start, _ = week_bounds(week)
    py, pw, _ = (start - dt.timedelta(days=1)).isocalendar()
    prev = Path(out_dir) / f"{py}-W{pw:02d}.md"
    if not prev.exists():
        return None
    try:
        import frontmatter
        meta = frontmatter.load(prev).metadata
        return {"articles": meta.get("article_count"), "words": meta.get("total_words")}
    except Exception:
        return None


def write_heartbeat(outcome, week, article_count, error=None, **extra):
    try:
        HEARTBEAT.parent.mkdir(parents=True, exist_ok=True)
        now = dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")
        HEARTBEAT.write_text(json.dumps({
            "started_at": now, "finished_at": now, "outcome": outcome,
            "week": week, "articles": article_count, "error": error, **extra,
        }, indent=2))
    except OSError:
        pass


def _parse_args():
    ap = argparse.ArgumentParser()
    ap.add_argument("--week", help="ISO week like 2026-W33 (default: Sunday = the week ending today, else last closed week)")
    ap.add_argument("--dry-run", action="store_true", help="Print, write nothing.")
    ap.add_argument("--out-dir", help="Override output dir (default: <vault>/synthesis).")
    ap.add_argument("--no-heartbeat", action="store_true")
    return ap.parse_args()


def _run(args):
    week = parse_week(args.week) if args.week else default_week()
    start, end = week_bounds(week)

    vault = os.environ.get("INSTAPAPER_VAULT_PATH")
    out_dir = Path(args.out_dir) if args.out_dir else (Path(vault) / "synthesis" if vault else None)
    if out_dir is None:
        sys.exit("Set INSTAPAPER_VAULT_PATH or pass --out-dir.")
    if not INDEX_PATH.exists():
        sys.exit(f"Index not found: {INDEX_PATH}")

    df = pd.read_parquet(INDEX_PATH)
    new_rows = select_week(df, week)
    # Re-reads count as read this week (Adam, 16 Dec 2026, issue #34). The
    # manifest is their only source and its watermark says how fresh the
    # week's data is; a dev run with only --out-dir has neither.
    fresh = {}
    if vault:
        manifest = load_manifest(vault)
        reread_rows, found, unresolved = select_rereads(df, manifest["items"], vault, start, end)
        as_of, source = data_as_of(manifest, INDEX_PATH)
        fresh = freshness_fields(as_of, source, _utcnow(), end, unresolved)
    else:
        print("INSTAPAPER_VAULT_PATH is not set: re-reads and data freshness not checked.",
              file=sys.stderr)
        reread_rows, found, unresolved = new_rows.iloc[0:0], 0, 0
    rows = combine_reads(new_rows, reread_rows)
    beat = {k: fresh[k] for k in ("data_as_of", "data_age_hours", "data_complete") if k in fresh}
    if fresh.get("data_note"):
        print(f"{week}: {fresh['data_note']}")
    if rows.empty:
        print(f"{week}: no articles read this week - nothing to synthesize.")
        if not args.no_heartbeat and not args.dry_run:
            write_heartbeat("ok", week, 0, **beat)
        return 0

    words = int(rows["word_count"].fillna(0).sum())
    rereads = rows["reread"].astype(bool)
    # Date provenance (audit footnote): legacy-era rows have no archive
    # date - their date_read is a publication/save proxy, so historical
    # digests must say so on the page rather than imply a read diary. A
    # re-read is dated by Matter whatever era the article came from.
    proxy = int(((rows["date_archived"].isna() | rows["source"].astype(str).str.startswith("legacy"))
                 & ~rereads).sum())
    if proxy == 0:
        precision = "read-dates"
    elif proxy == len(rows):
        precision = "publication-proxy"
    else:
        precision = "mixed"
    stats = {
        "week": week,
        "week_start": start.isoformat(),
        "week_end": end.isoformat(),
        "generated": dt.date.today().isoformat(),
        "model": PINNED_MODEL,
        "article_count": int(len(rows)),
        "total_words": words,
        "reading_time_hours": round(words / 238 / 60, 1),
        "top_topics": top_values(rows["topics"]),
        "top_people": top_values(rows["people"]),
        "top_orgs": top_values(rows["orgs"]),
        # Re-read events found for the week, before de-duplication.
        "rereads_recorded": found,
        "new_reads": int((~rereads).sum()),
        "rereads": int(rereads.sum()),
        "rereads_unresolved": unresolved,
        "date_precision": precision,
        "proxy_dated_articles": proxy,
        **fresh,
        "sources": top_sources(rows),
        "articles": [
            {"title": str(r["title"]), "url": "" if pd.isna(r.get("url")) else str(r.get("url")),
             "source": source_host(r.get("url")),
             "words": safe_int(r.get("word_count")), "date_read": r["date_read"].date().isoformat(),
             **({"reread": True, "first_read": _iso_date(r.get("first_read"))} if is_reread(r) else {})}
            for _, r in rows.iterrows()
        ],
    }
    prev = prev_week_stats(out_dir, week)
    if prev:
        stats["prev_week"] = prev

    try:
        prose = synthesize(build_weekly_prompt(week, rows, gather_highlights(rows)))
    except Exception as e:
        print(f"Synthesis failed: {e}", file=sys.stderr)
        if not args.no_heartbeat and not args.dry_run:
            write_heartbeat("fail", week, len(rows), error=str(e)[:300], **beat)
        return 1

    import yaml
    doc = f"---\n{yaml.safe_dump(stats, sort_keys=False, allow_unicode=True)}---\n\n{prose.strip()}\n"
    if args.dry_run:
        print(doc)
        return 0

    out_dir.mkdir(parents=True, exist_ok=True)
    out = out_dir / f"{week}.md"
    tmp = out_dir / f".{week}.md.tmp"
    tmp.write_text(doc, encoding="utf-8")
    tmp.replace(out)
    print(f"Wrote {out} ({len(rows)} articles, {int(rereads.sum())} of them opened again, "
          f"{words} words read).")
    if not args.no_heartbeat:
        write_heartbeat("ok", week, len(rows), **beat)
    return 0


def main():
    """Any failure - unmounted vault, bad week, torn write - must heartbeat
    `fail` and exit 1, or the cockpit reads last week's stale `ok` on exactly
    the nights something broke. Only a clean run or dry-run skips that."""
    args = _parse_args()
    try:
        return _run(args)
    except SystemExit as e:
        if not args.no_heartbeat and not args.dry_run and e.code not in (0, None):
            write_heartbeat("fail", args.week or default_week(), 0, error=str(e)[:300])
        raise
    except Exception as e:
        print(f"weekly synthesis failed: {e}", file=sys.stderr)
        if not args.no_heartbeat and not args.dry_run:
            write_heartbeat("fail", args.week or default_week(), 0, error=str(e)[:300])
        return 1


if __name__ == "__main__":
    sys.exit(main())
