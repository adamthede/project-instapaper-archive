#!/usr/bin/env python3
"""Compile the vault's Markdown into data/archive_index.parquet.

    .venv/bin/python scripts/core/build_index.py          # incremental (the default)
    .venv/bin/python scripts/core/build_index.py --full   # re-read every file

Incremental since 2026-12-08 (issue #32). The nightly leg timed out at its
one-hour limit on 5, 6, 7 and 8 Dec 2026 re-reading ~18,500 files over SMB to
pick up a few dozen changes. Each file's PARSED record (what parse_article
returns, before dedupe, the entity scrub and the taxonomy join) is cached in
data/archive_index.cache.pickle, keyed by the file's path, size and mtime in
nanoseconds. A run re-reads only files that are new or whose size or mtime
moved, reuses the rest, drops files that are gone, and then runs the whole
post-processing over the full record set exactly as a full build does. The
output is byte-for-byte the index a full rebuild of the same vault writes;
tests/test_index_incremental.py holds that.

The cache is thrown away, and the run is a full rebuild, whenever it cannot be
trusted: --full, no cache, a cache that will not load, or a fingerprint that
differs (cache format, the vault path, parse_article's own source, and the
versions of the libraries that shape a record). It is checkpointed as the walk
goes, so a run killed at the leg's timeout still leaves the next run less to
do instead of starting from zero every night.

Exit codes: 0 index written, 1 nothing to index (written nowhere), 2 vault not
mounted (refused, nothing touched).
"""
import argparse
import hashlib
import inspect
import json
import os
import pickle
import sys
import tempfile
import time
import pandas as pd
import frontmatter
from pathlib import Path
from datetime import datetime
import textstat
import yaml
from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parent))
import entity_hygiene  # noqa: E402
import taxonomy  # noqa: E402

# The status file is shared with the nightly leg and the site generator, so it
# lives on the light side of the one-way dependency: matter/ is standard
# library only and import-safe anywhere; this module is the heavy side.
sys.path.insert(1, str(Path(__file__).resolve().parents[1]))
from matter import index_status  # noqa: E402

# Load environment variables from .env if present
load_dotenv()

# Config
# Location of the Instapaper Markdown archive.
# Can be overridden by setting INSTAPAPER_VAULT_PATH in your environment or .env file.
VAULT_PATH = Path(
    os.getenv(
        "INSTAPAPER_VAULT_PATH",
        str(Path.home() / "Obsidian" / "Vault" / "Instapaper"),
    )
)
# Anchored to the repo root, which is where dashboard/app.py reads the index
# from. This script used to live at scripts/build_index.py, where
# `parent.parent` was the repo root; moving it into scripts/core/ silently
# repointed the output at scripts/data/ while the dashboard kept reading
# data/, so the index had to be copied across by hand after every rebuild.
REPO_ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = REPO_ROOT / "data"
INDEX_PATH = DATA_DIR / "archive_index.parquet"
TAXONOMY_PATH = DATA_DIR / "taxonomy" / "v1.yaml"

# Vault subdirectories this pipeline WRITES to, which must never be read back
# in as articles. Keep in sync with the same-named set in matter/vaultindex.py.
NON_ARTICLE_DIRS = {"synthesis"}

def parse_article(file_path):
    """
    Parses a single Markdown file to extract frontmatter and metrics.
    """
    try:
        # Read raw text first to handle encoding issues more robustly
        with open(file_path, "r", encoding="utf-8", errors="replace") as f:
            content_raw = f.read()

        # Aggressively filter out non-printable control characters
        # Valid XML chars: #x9 | #xA | #xD | [#x20-#xD7FF] | [#xE000-#xFFFD] | [#x10000-#x10FFFF]
        # This logic removes control chars 0x00-0x1F (except \n \r \t) and 0x7F-0x9F
        clean_content = ""
        for ch in content_raw:
            code = ord(ch)
            if (code == 0x09 or code == 0x0A or code == 0x0D or code >= 0x20) and not (0x7F <= code <= 0x9F):
                clean_content += ch
            else:
                clean_content += " "

        # Parse frontmatter from the cleaned raw text
        post = frontmatter.loads(clean_content)

        fm = post.metadata
        content = post.content

        # Basic Metadata
        title = fm.get("title", file_path.stem)
        url = fm.get("original_url", "")
        instapaper_id = fm.get("instapaper_id", None)
        author = fm.get("author", "Unknown")

        # Which reading era this article came from. The legacy importer and the
        # Matter sync both stamp `source` explicitly; the Instapaper exporter
        # predates the field, so its files are recognised by carrying an
        # instapaper_id instead.
        source = fm.get("source", None)
        if not source:
            source = "instapaper" if instapaper_id is not None else "unknown"

        # Matter carries podcasts, PDFs and tweets alongside articles; the
        # Instapaper era was articles only.
        content_type = fm.get("content_type", "article")
        matter_id = fm.get("matter_id", None)

        # Times Matter saw this article read again after it was already in the
        # archive. Recorded on the original file; the first read date is never
        # revised, so this is the only trace a re-read leaves.
        reread_count = fm.get("matter_reread_count", 0)

        # Date Handling - support both Instapaper and legacy formats
        # Instapaper articles use "date_saved" and "date_archived"
        # Legacy articles use "date_published"
        date_saved = fm.get("date_saved", None)

        if date_saved is None:
            # Fallback to date_published for legacy articles
            date_saved = fm.get("date_published", None)

        if date_saved is None:
            # Last fallback to date_imported
            date_saved = fm.get("date_imported", None)

        if isinstance(date_saved, str):
            try:
                date_saved = datetime.strptime(date_saved, "%Y-%m-%d").date()
            except ValueError:
                date_saved = None
        elif isinstance(date_saved, datetime):
            date_saved = date_saved.date()

        # Date Archived - when the article was actually read/archived
        date_archived = fm.get("date_archived", None)

        if isinstance(date_archived, str):
            try:
                date_archived = datetime.strptime(date_archived, "%Y-%m-%d").date()
            except ValueError:
                date_archived = None
        elif isinstance(date_archived, datetime):
            date_archived = date_archived.date()

        # Metrics
        word_count = fm.get("word_count", len(content.split()))
        # Standard reading speed: 238 words per minute
        reading_time_min = round(word_count / 238, 2)

        # Complexity (Flesch-Kincaid Grade Level)
        grade_level = None
        if word_count > 50:
            try:
                grade_level = textstat.flesch_kincaid_grade(content)
            except Exception:
                grade_level = None

        # AI Enriched Fields (if they exist)
        topics = fm.get("ai_topics", [])
        sentiment = fm.get("ai_sentiment", None)
        summary = fm.get("ai_summary", None)
        people = fm.get("ai_people", [])
        orgs = fm.get("ai_orgs", [])
        locations = fm.get("ai_locations", [])
        concepts = fm.get("ai_concepts", [])
        emotion = fm.get("ai_emotion", None)

        return {
            "instapaper_id": instapaper_id,
            "matter_id": matter_id,
            "reread_count": reread_count,
            "source": source,
            "content_type": content_type,
            "title": title,
            "url": url,
            "author": author,
            "date_saved": date_saved,
            "date_archived": date_archived,
            "word_count": word_count,
            # Carried so downstream candidate selection (enrich_archive_local)
            # can exclude junk-scrape files instead of re-judging them nightly.
            "content_corrupted": bool(fm.get("content_corrupted", False)),
            # The remaining five keys the 2026-08-11 audit found written to
            # markdown but never carried into the index - the deep-dive pages
            # (reading-progress, highlight density, tag facets) need them.
            "matter_status": fm.get("matter_status"),
            "matter_progress": fm.get("matter_progress"),
            "matter_highlight_count": fm.get("matter_highlight_count"),
            "date_saved_source": fm.get("date_saved_source"),
            "tags": list(fm.get("tags") or []),
            "favorite": bool(fm.get("favorite", False)),
            "reading_time_min": reading_time_min,
            "grade_level": grade_level,
            "topics": topics,
            "sentiment": sentiment,
            "summary": summary,
            "people": people,
            "orgs": orgs,
            "locations": locations,
            "concepts": concepts,
            "emotion": emotion,
            "file_path": str(file_path),
            "content_snippet": content[:500],  # Keep a snippet for preview if needed
        }

    except Exception as e:
        print(f"Error parsing {file_path.name}: {e}")
        return None


# ---------------------------------------------------------------------------
# the per-file cache (issue #32)
# ---------------------------------------------------------------------------

# Bump when the cache's own layout changes. Changes to what a record CONTAINS
# need no bump: parse_article's source is part of the fingerprint below.
CACHE_FORMAT = 1
# How often the walk saves its progress, so a killed run is not wasted. A save
# pickles the whole cache (~18,500 records), well under a second on local disk.
CHECKPOINT_SECONDS = 60

# Captured at import, from the function as written, so that wrapping
# parse_article (a test spy, a profiler) does not look like a parser change.
_PARSER_SOURCE_SHA = hashlib.sha256(inspect.getsource(parse_article).encode()).hexdigest()


def cache_path_for(index_path):
    index_path = Path(index_path)
    return index_path.with_name(index_path.stem + ".cache.pickle")


def status_path_for(index_path):
    return index_status.status_path(index_path)


def cache_fingerprint():
    """Everything that decides what parse_article returns for a given file.

    A record depends on the file's bytes (the cache key covers those), its
    absolute path (file_path, and the title fallback), the parser's code and
    the libraries it calls. If any of these differ, the cached records are not
    what a full rebuild would produce, and the cache is discarded.
    """
    return {
        "format": CACHE_FORMAT,
        "vault": str(VAULT_PATH),
        "parser": _PARSER_SOURCE_SHA,
        "python": f"{sys.version_info.major}.{sys.version_info.minor}",
        "frontmatter": getattr(frontmatter, "__version__", "?"),
        "yaml": getattr(yaml, "__version__", "?"),
        "textstat": str(getattr(textstat, "__version__", "?")),
    }


def load_cache(path, fingerprint):
    """(entries, None) for a usable cache, or ({}, why-not) for anything else.

    `entries` maps a file's absolute path to (size, mtime_ns, record). Pickle
    because a record holds whatever YAML produced - dates, lists, ints, None -
    and the equality claim needs them back exactly; JSON would turn a date into
    a string and break it. The file is written by this script into the
    gitignored data/ directory and read only by it.
    """
    path = Path(path)
    if not path.exists():
        return {}, "no cache"
    try:
        with open(path, "rb") as fh:
            blob = pickle.load(fh)
    except Exception as exc:  # noqa: BLE001 - a bad cache costs time, never the index
        return {}, f"cache unreadable ({type(exc).__name__})"
    if not isinstance(blob, dict) or not isinstance(blob.get("entries"), dict):
        return {}, "cache malformed"
    if blob.get("fingerprint") != fingerprint:
        theirs = blob.get("fingerprint") if isinstance(blob.get("fingerprint"), dict) else {}
        moved = sorted(k for k in set(fingerprint) | set(theirs)
                       if fingerprint.get(k) != theirs.get(k))
        return {}, f"cache fingerprint differs ({', '.join(moved) or 'shape'})"
    return blob["entries"], None


def save_cache(path, fingerprint, entries):
    """Atomically: a kill mid-save leaves the previous cache, never half of one."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp = tempfile.mkstemp(dir=str(path.parent), prefix=f".{path.name}.",
                                    suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as fh:
            pickle.dump({"fingerprint": fingerprint, "entries": entries}, fh,
                        protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(temp, path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


def _write_index(df, index_path):
    """Atomically, for the same reason as the cache: the site and the nightly's
    dedupe both read whatever is at this path, so a torn write (the leg's kill,
    a full disk) must leave the last good index rather than half a file."""
    index_path = Path(index_path)
    handle, temp = tempfile.mkstemp(dir=str(index_path.parent),
                                    prefix=f".{index_path.name}.", suffix=".tmp")
    os.close(handle)
    try:
        df.to_parquet(temp)
        os.replace(temp, index_path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


def _norm_title_key(t):
    import re as _re
    return _re.sub(r"[^a-z0-9]+", " ", str(t or "").lower()).strip()


def dedupe_articles(df):
    """Collapse duplicate ARTICLES at the index layer; vault files stay put.

    Two real duplicate classes, measured 2026-08-19:

    1. Same instapaper_id, two files (582 bookmarks / 1,222 rows): the
       Obsidian exporter wrote a save-date-named top-level copy with no
       archive date, and the CSV bulk import wrote an Archived/ copy with
       the real one. Keep the copy with a date_archived (tiebreak: has an
       AI summary, then longer content), so reading dates stay honest.

    2. Matter-era re-push (49 same-title cross-source pairs): for a time
       Adam pushed Matter reads into Instapaper because only Instapaper had
       an API. Where a matter row and an instapaper row share a normalized
       title and their dates fall within 30 days, keep the MATTER row
       (Adam's rule, 2026-08-19) - its archive date is the truer read date.
    """
    before = len(df)

    def _quality(row):
        return (
            int(pd.notna(row.get("date_archived"))),
            int(bool(str(row.get("summary") or "").strip())),
            int(row.get("word_count") or 0),
        )

    ip = df["instapaper_id"].notna()
    keep_idx = []
    for _, grp in df[ip].groupby("instapaper_id"):
        if len(grp) > 1:
            keep_idx.append(grp.apply(_quality, axis=1).idxmax())
        else:
            keep_idx.append(grp.index[0])
    df = pd.concat([df[~ip], df.loc[sorted(set(keep_idx))]])
    same_id_dropped = before - len(df)

    matter = df[df["source"] == "matter"]
    insta = df[df["source"] == "instapaper"]
    m_by_title = {}
    for _, r in matter.iterrows():
        m_by_title.setdefault(_norm_title_key(r["title"]), []).append(r)
    drop = set()
    for idx, r in insta.iterrows():
        key = _norm_title_key(r["title"])
        if not key or key not in m_by_title:
            continue
        i_date = r["date_archived"] if pd.notna(r["date_archived"]) else r["date_saved"]
        if pd.isna(i_date):
            continue
        for mrow in m_by_title[key]:
            m_date = mrow["date_archived"]
            if pd.notna(m_date) and abs((m_date - i_date).days) <= 30:
                drop.add(idx)
                break
    df = df.drop(index=drop)

    print(f"Deduped: {same_id_dropped} same-instapaper-id rows, "
          f"{len(drop)} matter-superseded rows ({before} -> {len(df)}).")
    return df.reset_index(drop=True)


def build_index(full=False):
    """Build the index. Returns an exit code (see the module docstring)."""
    started = time.monotonic()
    print(f"Scanning vault at: {VAULT_PATH}")

    # Rebuilding against a vault that is not there would compile an empty
    # index over the real one. Refused before anything is read or written -
    # and with a non-zero exit, where it used to print and return 0.
    if not VAULT_PATH.exists():
        print(f"Error: Vault path not found: {VAULT_PATH}")
        return 2

    cache_path = cache_path_for(INDEX_PATH)
    fingerprint = cache_fingerprint()
    if full:
        cached, why_full = {}, "--full"
    else:
        cached, why_full = load_cache(cache_path, fingerprint)
    mode = "full" if why_full else "incremental"
    print(f"Mode: {mode}" + (f" ({why_full})" if why_full else
                             f" ({len(cached)} cached records)"))

    records = []
    # Scan for markdown files, excluding macOS resource fork files (._*) and
    # any vault subdirectory that holds something other than articles.
    #
    # synthesis/ holds the WEEKLY DIGESTS this pipeline writes about the
    # archive - they are output, not input. Indexing them made 854 digests
    # masquerade as articles (source "unknown", ~440 words each), inflating
    # every count on the site by 854 articles and 374,241 words until
    # 2026-08-22. Anything this pipeline writes INTO the vault belongs here.
    all_md_files = VAULT_PATH.rglob("*.md")
    files = [
        f for f in all_md_files
        if not f.name.startswith("._")
        and not any(part in NON_ARTICLE_DIRS for part in f.relative_to(VAULT_PATH).parts[:-1])
    ]
    print(f"Found {len(files)} Markdown files.")

    # Records are assembled in walk order whichever path each one takes, so the
    # frame - and everything dedupe decides from row order - is the one a full
    # build would make. `kept` is the cache this run will leave behind: only
    # files seen in this walk, so a deleted file drops out of both.
    kept = {}
    reparsed = reused = 0
    dirty = False
    last_save = time.monotonic()
    for i, file_path in enumerate(files):
        if i % 100 == 0:
            print(f"Processed {i}/{len(files)}...")

        key = str(file_path)
        # stat BEFORE reading: a file that changes between the two is cached
        # under its older stat, so the next run sees the move and re-reads it.
        # The other order would cache old content under the new stat for good.
        try:
            st = file_path.stat()
            stamp = (st.st_size, st.st_mtime_ns)
        except OSError:
            stamp = None
        hit = cached.get(key)
        if stamp is not None and hit is not None and (hit[0], hit[1]) == stamp:
            data = hit[2]
            reused += 1
            kept[key] = hit
        else:
            data = parse_article(file_path)
            reparsed += 1
            # A failed parse is never cached. parse_article swallows every
            # exception, a transient SMB read error included, so caching its
            # None would hide a good article until the file next changed.
            if data is not None and stamp is not None:
                kept[key] = (stamp[0], stamp[1], data)
                dirty = True
        if data:
            records.append(data)

        if dirty and time.monotonic() - last_save >= CHECKPOINT_SECONDS:
            # Checkpoint: what this run has parsed so far, plus every older
            # entry not yet revisited. Each entry carries its own stat, so a
            # partial cache is as trustworthy as a whole one.
            save_cache(cache_path, fingerprint, {**cached, **kept})
            dirty, last_save = False, time.monotonic()

    print(f"Successfully parsed {len(records)} articles.")
    removed = sum(1 for key in cached if key not in kept)
    print(f"Re-read {reparsed} of {len(files)} files, reused {reused}, "
          f"{removed} cached files gone.")

    if not records:
        # An empty mount point (the share dropped, the directory left behind)
        # lands here. Writing nothing - not the index, not the cache - keeps
        # the last good index and the cache that will rebuild it quickly.
        print("No records found. Exiting.")
        return 1

    # Saved before any post-processing touches the records: the scrub and the
    # taxonomy join work on the frame, and nothing they do may leak back into
    # what the next run reuses.
    save_cache(cache_path, fingerprint, kept)

    df = pd.DataFrame(records)

    # Ensure data types
    df["date_saved"] = pd.to_datetime(df["date_saved"])
    df["date_archived"] = pd.to_datetime(df["date_archived"])

    df = dedupe_articles(df)

    # Fabricated entity clusters, killed at the source. Scrubbed AFTER dedupe
    # so the printed report describes the index that actually ships, and
    # before to_parquet so every downstream reader - the static site, the
    # Streamlit dashboard (which does not filter content_corrupted at all) -
    # inherits the fix without repeating it.
    df, _ = entity_hygiene.scrub(df, column="people",
                                 quarantine_column=entity_hygiene.PEOPLE_QUARANTINE)

    # Phase C: join the curated taxonomy onto the free-text strings. Runs after
    # dedupe and scrub so the printed miss rate describes the index that
    # actually ships. Raw concepts/topics are left untouched — a string that
    # matches nothing is counted, not dropped, and that count is the health
    # metric that says when to cut a v2.
    if TAXONOMY_PATH.exists():
        try:
            tax = taxonomy.load(TAXONOMY_PATH)
            print(taxonomy.format_report(taxonomy.apply_to_frame(df, tax)))
        except taxonomy.TaxonomyError as exc:
            # Loud, and the build continues without the columns. Failing hard
            # would take down the nightly for a problem the raw fields are
            # unaffected by; failing silently would let the site read stale
            # canonical columns and never say why.
            print(f"WARNING: taxonomy not applied — {exc}")
    else:
        print(f"WARNING: no taxonomy at {TAXONOMY_PATH}; "
              "canonical_* columns not written")

    # Save
    DATA_DIR.mkdir(exist_ok=True)
    _write_index(df, INDEX_PATH)
    seconds = round(time.monotonic() - started, 1)
    index_status.record_success(
        INDEX_PATH, mode=mode, reason=why_full, files=len(files), reparsed=reparsed,
        reused=reused, removed=removed, rows=len(df), seconds=seconds)
    # The last line is the one the nightly logs, so it carries the run's shape.
    print(f"Index saved to {INDEX_PATH} ({mode}: re-read {reparsed} of "
          f"{len(files)} files, {len(df)} rows, {seconds}s)")
    return 0


def main(argv=None):
    global INDEX_PATH, DATA_DIR
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--full", action="store_true",
                        help="Ignore the cache and re-read every file.")
    parser.add_argument("--index", type=Path, default=None,
                        help="Write the index (and its cache and status file, beside "
                             f"it) here instead of {INDEX_PATH}. For comparing builds "
                             "without touching the live index.")
    args = parser.parse_args(argv)
    if args.index is not None:
        INDEX_PATH = args.index.expanduser().resolve()
        DATA_DIR = INDEX_PATH.parent
    return build_index(full=args.full)


if __name__ == "__main__":
    sys.exit(main())


