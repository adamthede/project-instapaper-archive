"""build_index.py re-reads only what changed (issue #32).

The nightly index leg timed out at its one-hour limit on 5, 6, 7 and 8 Dec
2026: a full walk re-reads ~18,500 Markdown files over SMB every night even
when thirty of them changed. The incremental build keeps each file's PARSED
record in a cache keyed by (path, size, mtime) and re-reads a file only when
one of those moved.

The claim that matters is equality: an incremental build must write exactly
the index a full rebuild of the same vault writes, byte for byte. That is what
lets the nightly use it without anyone re-checking the site's numbers.

Every test names, in its docstring, the mutation it catches.

Everything here is synthetic: a fixture vault in tmp_path, with the output,
cache and status file redirected there too. No test reaches the real vault or
the real data/archive_index.parquet.
"""
import os
import pickle
import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "core"))
import build_index  # noqa: E402

ARTICLE = """---
title: "{title}"
original_url: "{url}"
author: "{author}"
date_saved: 2024-03-0{day}
date_archived: 2024-03-1{day}
word_count: {words}
ai_topics: ["Technology", "Work"]
ai_people: ["Ada Lovelace"]
ai_concepts: ["Innovation"]
---

{body}
"""


def _write(path, title, url, *, day=1, words=900, author="A. Writer", body=None,
           extra=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    text = ARTICLE.format(title=title, url=url, day=day, words=words, author=author,
                          body=body or ("Some sentences about reading. " * 30))
    if extra:
        text = text.replace("---\n\n", extra + "---\n\n", 1)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def vault(tmp_path, monkeypatch):
    """A vault shaped like the real one, plus the duplicate classes dedupe
    collapses, so equality is checked through the post-processing too."""
    v = tmp_path / "vault"
    _write(v / "Archived" / "2024-03-01 - One.md", "One", "https://example.com/1", day=1)
    _write(v / "Archived" / "2024-03-02 - Two.md", "Two", "https://example.com/2", day=2)
    _write(v / "2024-03-03 - Three.md", "Three", "https://example.com/3", day=3)
    _write(v / "matter" / "2024-03-04 - Four.md", "Four", "https://example.com/4", day=4,
           extra='source: "matter"\nmatter_id: "itm_four"\n')
    # Same instapaper_id twice: dedupe keeps the one with a date_archived.
    _write(v / "Archived" / "2024-03-05 - Five.md", "Five", "https://example.com/5", day=5,
           extra="instapaper_id: 555\n")
    (v / "2024-03-05 - Five copy.md").write_text(
        '---\ntitle: "Five"\noriginal_url: "https://example.com/5"\n'
        'instapaper_id: 555\ndate_saved: 2024-03-05\nword_count: 900\n---\n\nShort.\n',
        encoding="utf-8")
    # A file whose frontmatter will not parse: skipped, as the full build skips it.
    (v / "Archived" / "broken.md").write_text("---\ntitle: [unclosed\n---\n\nx\n",
                                              encoding="utf-8")
    # Never indexed: this pipeline's own digests, and macOS resource forks.
    _write(v / "synthesis" / "2024-W10.md", "2024-W10", "")
    (v / "Archived" / "._2024-03-01 - One.md").write_bytes(b"\x00\x05\x16\x07")

    out = tmp_path / "out"
    monkeypatch.setattr(build_index, "VAULT_PATH", v)
    monkeypatch.setattr(build_index, "DATA_DIR", out)
    monkeypatch.setattr(build_index, "INDEX_PATH", out / "archive_index.parquet")
    return v


@pytest.fixture
def parses(monkeypatch):
    """Every file build_index actually opens and parses, in order."""
    seen = []
    real = build_index.parse_article

    def counting(file_path):
        seen.append(Path(file_path).name)
        return real(file_path)

    monkeypatch.setattr(build_index, "parse_article", counting)
    return seen


def _index():
    return build_index.INDEX_PATH


def _cache():
    return build_index.cache_path_for(build_index.INDEX_PATH)


def _bump_mtime(path, seconds=10):
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + seconds * 1_000_000_000))


def _full_rebuild_bytes(tmp_path, monkeypatch, name="fresh"):
    """A from-nothing full rebuild of the vault as it stands now, written
    somewhere else, so it shares no cache with the build under test."""
    out = tmp_path / name
    monkeypatch.setattr(build_index, "DATA_DIR", out)
    monkeypatch.setattr(build_index, "INDEX_PATH", out / "archive_index.parquet")
    assert build_index.build_index(full=True) == 0
    return (out / "archive_index.parquet").read_bytes(), pd.read_parquet(out / "archive_index.parquet")


# ---------------------------------------------------------------------------
# what gets re-read
# ---------------------------------------------------------------------------

def test_a_second_run_over_an_unchanged_vault_rereads_nothing(vault, parses):
    """Catches the cache never being consulted (every file re-read, which is
    the full walk the nightly cannot afford) and a cache that is written but
    keyed so that nothing ever matches."""
    assert build_index.build_index() == 0
    first = len(parses)
    assert first == 7, parses  # 7 candidate files: synthesis/ and ._ are never opened
    parses.clear()
    assert build_index.build_index() == 0
    # The broken file is the one re-read: failures are never cached (see below).
    assert parses == ["broken.md"]


def test_a_file_edited_in_place_at_the_same_size_is_reread(vault, parses):
    """Catches a cache key that ignores mtime. The edit keeps the byte count
    identical, so only the modified time says the file changed - which is
    exactly what an enrichment pass rewriting one ai_* value can look like."""
    build_index.build_index()
    target = vault / "Archived" / "2024-03-02 - Two.md"
    text = target.read_text(encoding="utf-8")
    edited = text.replace('title: "Two"', 'title: "Owt"')
    assert len(edited.encode()) == len(text.encode())
    target.write_text(edited, encoding="utf-8")
    _bump_mtime(target)
    parses.clear()
    build_index.build_index()
    assert "2024-03-02 - Two.md" in parses
    assert "Owt" in set(pd.read_parquet(_index())["title"])


def test_a_file_whose_size_changes_but_mtime_does_not_is_reread(vault, parses):
    """Catches a cache key that ignores size. The mtime is put back exactly as
    it was, so only the byte count says the file changed."""
    build_index.build_index()
    target = vault / "2024-03-03 - Three.md"
    before = target.stat()
    target.write_text(target.read_text(encoding="utf-8").replace('"Three"', '"Three, longer"'),
                      encoding="utf-8")
    os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert target.stat().st_mtime_ns == before.st_mtime_ns
    parses.clear()
    build_index.build_index()
    assert "2024-03-03 - Three.md" in parses
    assert "Three, longer" in set(pd.read_parquet(_index())["title"])


def test_a_new_file_is_read_and_indexed(vault, parses):
    """Catches an incremental build that only ever revisits files it already
    knows about (iterating the cache instead of the vault)."""
    build_index.build_index()
    _write(vault / "matter" / "2024-03-08 - Eight.md", "Eight", "https://example.com/8",
           day=8, extra='source: "matter"\nmatter_id: "itm_eight"\n')
    parses.clear()
    build_index.build_index()
    assert sorted(parses) == ["2024-03-08 - Eight.md", "broken.md"]
    assert "Eight" in set(pd.read_parquet(_index())["title"])


def test_a_deleted_file_drops_out_of_the_index_and_the_cache(vault):
    """Catches rows carried forward for files that are gone: an index that
    still counts an article the vault no longer holds, and a cache that grows
    forever."""
    build_index.build_index()
    gone = vault / "Archived" / "2024-03-01 - One.md"
    gone.unlink()
    build_index.build_index()
    assert "One" not in set(pd.read_parquet(_index())["title"])
    entries, _reason = build_index.load_cache(_cache(), build_index.cache_fingerprint())
    assert str(gone) not in entries
    assert len(entries) == 5  # 7 candidates, minus the deleted one, minus the broken one


def test_full_flag_rereads_every_file(vault, parses):
    """Catches --full being parsed and then ignored."""
    build_index.build_index()
    parses.clear()
    assert build_index.build_index(full=True) == 0
    assert len(parses) == 7


def test_full_flag_is_accepted_on_the_command_line(vault, parses):
    """Catches the CLI not passing --full through to the build."""
    assert build_index.main([]) == 0
    parses.clear()
    assert build_index.main(["--full"]) == 0
    assert len(parses) == 7


def test_parse_failures_are_not_cached(vault, parses):
    """Catches a failed parse being cached as 'nothing here'. parse_article
    swallows every exception, a transient SMB read error included, so caching
    its None would drop a good article from the index until the file next
    changes; a full rebuild would have it back the next night."""
    build_index.build_index()
    entries, _ = build_index.load_cache(_cache(), build_index.cache_fingerprint())
    assert str(vault / "Archived" / "broken.md") not in entries
    parses.clear()
    build_index.build_index()
    assert "broken.md" in parses


# ---------------------------------------------------------------------------
# the equality claim
# ---------------------------------------------------------------------------

def test_incremental_output_is_byte_identical_to_a_full_rebuild(vault, tmp_path, monkeypatch):
    """Catches any difference between the two paths: a cached record that does
    not round-trip exactly (a date that comes back a string, a list that comes
    back a tuple), a row order that depends on which files were cached, or a
    post-processing step (dedupe, entity scrub, taxonomy join) skipped on the
    incremental path.

    Every kind of change at once: one edited, one added, one deleted, one of
    the duplicate pair edited so dedupe has to decide again.
    """
    assert build_index.build_index() == 0
    t = vault / "Archived" / "2024-03-02 - Two.md"
    t.write_text(t.read_text(encoding="utf-8").replace("900", "1900"), encoding="utf-8")
    _bump_mtime(t)
    _write(vault / "Archived" / "2024-03-09 - Nine.md", "Nine", "https://example.com/9", day=9)
    (vault / "2024-03-03 - Three.md").unlink()
    dup = vault / "2024-03-05 - Five copy.md"
    dup.write_text(dup.read_text(encoding="utf-8").replace("Short.", "Short, now longer."),
                   encoding="utf-8")
    _bump_mtime(dup)

    assert build_index.build_index() == 0
    incremental_bytes = _index().read_bytes()
    incremental = pd.read_parquet(_index())

    full_bytes, full = _full_rebuild_bytes(tmp_path, monkeypatch)
    pd.testing.assert_frame_equal(incremental, full)
    assert incremental_bytes == full_bytes


def test_an_incremental_run_with_nothing_changed_rewrites_the_same_bytes(vault):
    """Catches a no-change night drifting the index (the cached path producing
    a different frame from the parsed path even when nothing moved)."""
    build_index.build_index()
    first = _index().read_bytes()
    build_index.build_index()
    assert _index().read_bytes() == first


# ---------------------------------------------------------------------------
# when the cache cannot be trusted
# ---------------------------------------------------------------------------

def test_a_cache_written_by_a_different_parser_forces_a_full_rebuild(vault, parses,
                                                                     monkeypatch):
    """Catches the fingerprint never being compared, or the parser's source
    left out of it. A cache built by an older parse_article holds records the
    current code would not produce, so reusing them would make the index
    disagree with a full rebuild. The change is made the way an edit to
    parse_article makes it: in the running code, not in the stored cache."""
    build_index.build_index()
    monkeypatch.setattr(build_index, "_PARSER_SOURCE_SHA", "0" * 64)
    parses.clear()
    build_index.build_index()
    assert len(parses) == 7


def test_a_cache_with_a_different_format_version_forces_a_full_rebuild(vault, parses,
                                                                       monkeypatch):
    """Catches the format version being left out of the fingerprint. Bumped in
    the running code, as a developer changing the cache's shape would; editing
    the stored blob instead would pass with the key missing from the code."""
    build_index.build_index()
    monkeypatch.setattr(build_index, "CACHE_FORMAT", build_index.CACHE_FORMAT + 1)
    parses.clear()
    build_index.build_index()
    assert len(parses) == 7


def test_a_cache_whose_stored_fingerprint_was_altered_is_not_trusted(vault, parses):
    """Catches the stored fingerprint never being compared against the current
    one (the comparison itself, separate from what goes into it)."""
    build_index.build_index()
    with open(_cache(), "rb") as fh:
        blob = pickle.load(fh)
    blob["fingerprint"] = dict(blob["fingerprint"], textstat="(0, 0, 0)")
    with open(_cache(), "wb") as fh:
        pickle.dump(blob, fh)
    parses.clear()
    build_index.build_index()
    assert len(parses) == 7


def test_a_corrupt_cache_falls_back_to_a_full_rebuild_instead_of_failing(vault, parses):
    """Catches an unreadable cache taking the night down. The cache is an
    optimisation; losing it must cost time, never the index."""
    build_index.build_index()
    _cache().write_bytes(b"not a pickle at all")
    parses.clear()
    assert build_index.build_index() == 0
    assert len(parses) == 7
    assert len(pd.read_parquet(_index())) > 0


def test_a_run_killed_partway_leaves_a_checkpoint_the_next_run_resumes_from(vault, parses,
                                                                             monkeypatch):
    """Catches the cache being written only at the end. The nightly kills the
    leg at one hour with SIGKILL, so nothing after the kill runs: without a
    checkpoint a cold cache would be rebuilt from zero, killed again, every
    night, forever."""
    monkeypatch.setattr(build_index, "CHECKPOINT_SECONDS", 0)
    real = build_index.parse_article
    parsed_ok = []
    calls = []

    def dies_on_the_fifth(file_path):
        if len(calls) == 4:
            raise KeyboardInterrupt("simulated kill")
        calls.append(file_path)
        record = real(file_path)
        if record is not None:
            parsed_ok.append(str(file_path))
        return record

    monkeypatch.setattr(build_index, "parse_article", dies_on_the_fifth)
    with pytest.raises(KeyboardInterrupt):
        build_index.build_index()
    assert not _index().exists(), "a killed run must not write an index"

    entries, reason = build_index.load_cache(_cache(), build_index.cache_fingerprint())
    assert reason is None
    assert sorted(entries) == sorted(parsed_ok) and len(parsed_ok) >= 3

    seen = []
    monkeypatch.setattr(build_index, "parse_article",
                        lambda p: (seen.append(Path(p).name), real(p))[1])
    assert build_index.build_index() == 0
    # 7 candidates; everything checkpointed is skipped, the rest is read.
    assert len(seen) == 7 - len(parsed_ok), seen


# ---------------------------------------------------------------------------
# the guards that were already there
# ---------------------------------------------------------------------------

def test_refuses_when_the_vault_is_not_mounted_and_touches_nothing(vault, tmp_path,
                                                                   monkeypatch, capsys):
    """Catches the not-mounted guard being dropped, or still exiting 0. The
    old build printed an error and returned 0, so a hand run against an
    unmounted drive looked like success."""
    build_index.build_index()
    index_before = _index().read_bytes()
    cache_before = _cache().read_bytes()
    monkeypatch.setattr(build_index, "VAULT_PATH", tmp_path / "unmounted" / "vault")
    assert build_index.main([]) == 2
    assert "Vault path not found" in capsys.readouterr().out
    assert _index().read_bytes() == index_before
    assert _cache().read_bytes() == cache_before


def test_an_empty_vault_never_overwrites_the_index_or_the_cache(vault, tmp_path,
                                                                monkeypatch):
    """Catches an empty mount point (the share dropped, the directory left
    behind) compiling an empty index over the real one or wiping the cache."""
    build_index.build_index()
    index_before = _index().read_bytes()
    cache_before = _cache().read_bytes()
    empty = tmp_path / "empty-mount"
    empty.mkdir()
    monkeypatch.setattr(build_index, "VAULT_PATH", empty)
    assert build_index.main([]) != 0
    assert _index().read_bytes() == index_before
    assert _cache().read_bytes() == cache_before


def test_a_failed_write_leaves_the_previous_index_whole(vault, monkeypatch):
    """Catches the index being written in place. A write that dies halfway
    (the one-hour kill, a full disk) must leave the last good index, because
    the site is built from whatever is there."""
    build_index.build_index()
    before = _index().read_bytes()

    def torn(self, path, *a, **k):
        Path(path).write_bytes(b"PAR1 half a file")
        raise OSError("disk full")

    monkeypatch.setattr(pd.DataFrame, "to_parquet", torn)
    with pytest.raises(OSError):
        build_index.build_index(full=True)
    assert _index().read_bytes() == before


def test_a_successful_build_records_when_and_how_it_ran(vault):
    """Catches the status file not being written, or written without the
    fields the stale note and the nightly log read: when, which mode, and how
    much was re-read."""
    import json
    build_index.build_index()
    status = json.loads(build_index.status_path_for(_index()).read_text())
    first = status["last_success"]
    assert first["mode"] == "full" and first["reason"] == "no cache"
    assert first["files"] == 7 and first["reparsed"] == 7 and first["rows"] == 5
    build_index.build_index()
    second = json.loads(build_index.status_path_for(_index()).read_text())["last_success"]
    assert second["mode"] == "incremental"
    assert second["reparsed"] == 1 and second["reused"] == 6  # all but broken.md
    assert second["at"] >= first["at"]
