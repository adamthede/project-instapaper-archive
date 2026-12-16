"""Weekly synthesis: window selection, stats, idempotence, failure posture."""
import datetime as dt
import json
import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "core"))
import weekly_synthesis as ws


def make_df(rows):
    base = {
        "source": "matter", "title": "t", "url": "", "word_count": 1000,
        "content_corrupted": False, "topics": [], "people": [], "orgs": [],
        "summary": "s", "file_path": "/nonexistent.md",
        "date_archived": pd.NaT, "date_saved": pd.NaT,
    }
    return pd.DataFrame([{**base, **r} for r in rows]).astype(
        {"date_archived": "datetime64[ns]", "date_saved": "datetime64[ns]"})


# ---- week arithmetic --------------------------------------------------------

def test_default_week_midweek_is_last_closed_week():
    assert ws.default_week(dt.date(2026, 8, 19)) == "2026-W33"


def test_default_week_monday_is_the_week_just_ended():
    assert ws.default_week(dt.date(2026, 8, 17)) == "2026-W33"


def test_default_week_SUNDAY_is_that_days_own_week():
    # The 20:00 Sunday job must digest the week ending that evening, not
    # serve a digest seven days stale (round-1 review blocker 1).
    assert ws.default_week(dt.date(2026, 8, 23)) == "2026-W34"
    assert ws.default_week(dt.date(2026, 8, 30)) == "2026-W35"


def test_parse_week_normalizes_and_rejects():
    assert ws.parse_week("2026-W5") == "2026-W05"
    assert ws.parse_week("2026-w33") == "2026-W33"
    import pytest as _pt
    with _pt.raises(SystemExit, match="2027-W53"):
        ws.parse_week("2027-W53")
    with _pt.raises(SystemExit, match="garbage"):
        ws.parse_week("garbage")


def test_week_bounds_iso_year_boundary():
    # 2026 begins on a Thursday, so it has a W53 spanning the new year.
    start, end = ws.week_bounds("2026-W53")
    assert start == dt.date(2026, 12, 28)
    assert end == dt.date(2027, 1, 3)


# ---- selection --------------------------------------------------------------

def test_selection_is_inclusive_of_monday_and_sunday():
    df = make_df([
        {"title": "mon", "date_archived": "2026-08-10"},
        {"title": "sun", "date_archived": "2026-08-16"},
        {"title": "before", "date_archived": "2026-08-09"},
        {"title": "after", "date_archived": "2026-08-17"},
    ])
    got = set(ws.select_week(df, "2026-W33")["title"])
    assert got == {"mon", "sun"}


def test_matter_rows_never_date_by_date_saved():
    # A saved-not-read Matter article must not enter the week it was saved.
    df = make_df([{"title": "unread", "date_saved": "2026-08-12"}])
    assert ws.select_week(df, "2026-W33").empty


def test_legacy_rows_fall_back_to_date_saved():
    df = make_df([{"title": "old", "source": "instapaper",
                   "date_saved": "2026-08-12"}])
    assert list(ws.select_week(df, "2026-W33")["title"]) == ["old"]


def test_corrupted_rows_are_excluded():
    df = make_df([{"title": "junk", "date_archived": "2026-08-12",
                   "content_corrupted": True}])
    assert ws.select_week(df, "2026-W33").empty


# ---- stats ------------------------------------------------------------------

def test_top_values_emits_count_pairs_and_drops_singletons():
    s = pd.Series([["a", "b"], ["a"], ["a", "c"], ["b"], ["d"], ["e"], ["f"]])
    top = ws.top_values(s, n=3)
    # Singletons are alphabetical noise (round-1 minor 7): only repeats,
    # as [value, count] pairs.
    assert top == [{"name": "a", "count": 3}, {"name": "b", "count": 2}]


def test_source_host_strips_www_keeps_subdomains_and_survives_empties():
    assert ws.source_host("https://www.theatlantic.com/magazine/x") == "theatlantic.com"
    assert ws.source_host("https://simonsarris.substack.com/p/x") == "simonsarris.substack.com"
    assert ws.source_host("") == ""
    assert ws.source_host(None) == ""


def test_top_sources_counts_distinct_and_repeats():
    rows = pd.DataFrame({"url": ["https://a.com/1", "https://a.com/2",
                                 "https://b.org/1", ""]})
    out = ws.top_sources(rows)
    assert out == {"distinct": 2, "repeats": [{"name": "a.com", "count": 2}]}


def test_heartbeat_timestamps_carry_the_z_suffix(tmp_path, monkeypatch):
    # The Z is the contract with launchd_stats._read_heartbeat; a naive
    # stamp would display a 20:00 CDT run as 01:00 the next day.
    monkeypatch.setattr(ws, "HEARTBEAT", tmp_path / "hb.json")
    ws.write_heartbeat("ok", "2026-W33", 5)
    hb = json.loads((tmp_path / "hb.json").read_text())
    assert hb["started_at"].endswith("Z")


def test_gather_highlights_matter_only_next_heading_and_oversize_skip(tmp_path):
    def article(name, body):
        f = tmp_path / name
        f.write_text(body, encoding="utf-8")
        return str(f)
    rows = pd.DataFrame([
        {"source": "matter", "title": "H", "file_path": article(
            "h.md", "body\n## Highlights\n> quote one\n## NotHighlights\nswallowed?")},
        {"source": "matter", "title": "BIG", "file_path": article(
            "big.md", "## Highlights\n" + "x" * 10000)},
        {"source": "matter", "title": "H2", "file_path": article(
            "h2.md", "## Highlights\n> quote two")},
        {"source": "instapaper", "title": "LEGACY", "file_path": article(
            "l.md", "## Highlights\n> never read - wrong era")},
    ])
    out = ws.gather_highlights(rows)
    assert "quote one" in out and "quote two" in out
    assert "swallowed" not in out          # stops at the next heading
    assert "xxxx" not in out               # oversized skipped, not fatal
    assert "wrong era" not in out          # matter-only


def test_prompt_carries_highlights_and_caps_the_roster():
    rows = pd.DataFrame([{"title": f"T{i}", "word_count": 100, "topics": ["t"],
                          "summary": "s"} for i in range(50)])
    prompt = ws.build_weekly_prompt("2026-W33", rows, "> my highlight")
    assert "my highlight" in prompt
    assert "T39" in prompt and "T40" not in prompt
    assert "10 more articles" in prompt


def test_synthesize_uses_prose_temperature(monkeypatch):
    seen = {}
    def fake(prompt, temperature=None, max_tokens=None):
        seen.update(t=temperature, m=max_tokens)
        return "ok"
    monkeypatch.setattr(ws, "_locked_completion", fake)
    ws.synthesize("p")
    assert seen == {"t": 0.7, "m": 1200}


# ---- end-to-end with a fake model ------------------------------------------

@pytest.fixture
def fake_run(tmp_path, monkeypatch):
    df = make_df([
        {"title": "One", "date_archived": "2026-08-11", "word_count": 2380,
         "topics": ["ai"], "summary": "About AI."},
        {"title": "Two", "date_archived": "2026-08-14", "word_count": 1190,
         "topics": ["ai", "climate"], "summary": "About climate."},
    ])
    idx = tmp_path / "archive_index.parquet"
    df.to_parquet(idx)
    monkeypatch.setattr(ws, "INDEX_PATH", idx)
    monkeypatch.setattr(ws, "HEARTBEAT", tmp_path / "hb.json")
    monkeypatch.setattr(ws, "synthesize", lambda prompt: "A woven digest.")
    out_dir = tmp_path / "synthesis"
    return out_dir


def run_main(monkeypatch, argv):
    monkeypatch.setattr(sys, "argv", ["weekly_synthesis.py"] + argv)
    return ws.main()


def test_writes_frontmatter_stats_and_prose(fake_run, monkeypatch):
    assert run_main(monkeypatch, ["--week", "2026-W33",
                                  "--out-dir", str(fake_run), "--no-heartbeat"]) == 0
    text = (fake_run / "2026-W33.md").read_text()
    assert "article_count: 2" in text
    assert "total_words: 3570" in text
    assert "reading_time_hours: 0.2" in text
    assert text.rstrip().endswith("A woven digest.")


def test_regeneration_overwrites_idempotently(fake_run, monkeypatch):
    for _ in range(2):
        run_main(monkeypatch, ["--week", "2026-W33",
                               "--out-dir", str(fake_run), "--no-heartbeat"])
    files = list(fake_run.glob("*.md"))
    assert len(files) == 1


def test_dry_run_writes_nothing(fake_run, monkeypatch, capsys):
    assert run_main(monkeypatch, ["--week", "2026-W33", "--dry-run",
                                  "--out-dir", str(fake_run)]) == 0
    assert not fake_run.exists()
    assert "article_count: 2" in capsys.readouterr().out


def test_empty_week_is_ok_not_fail(fake_run, monkeypatch):
    assert run_main(monkeypatch, ["--week", "2026-W20",
                                  "--out-dir", str(fake_run), "--no-heartbeat"]) == 0
    assert not fake_run.exists()


def test_model_failure_is_nonzero_and_heartbeats_fail(fake_run, monkeypatch, tmp_path):
    def boom(prompt):
        raise RuntimeError("LM Studio unreachable")
    monkeypatch.setattr(ws, "synthesize", boom)
    rc = run_main(monkeypatch, ["--week", "2026-W33", "--out-dir", str(fake_run)])
    assert rc == 1
    assert not fake_run.exists()
    hb = json.loads((tmp_path / "hb.json").read_text())
    assert hb["outcome"] == "fail"
    assert "unreachable" in hb["error"]


def test_unmounted_vault_heartbeats_fail_not_silence(fake_run, monkeypatch, tmp_path):
    # Round-1 blocker 2: the realistic Sunday failure (NAS asleep) must not
    # leave the cockpit reading last week's stale ok.
    real_mkdir = Path.mkdir
    def deny_out_dir(self, *a, **k):
        if self.name == "synthesis":
            raise PermissionError("Read-only file system")
        return real_mkdir(self, *a, **k)
    monkeypatch.setattr(Path, "mkdir", deny_out_dir)
    rc = run_main(monkeypatch, ["--week", "2026-W33", "--out-dir", str(fake_run)])
    assert rc == 1
    hb = json.loads((tmp_path / "hb.json").read_text())
    assert hb["outcome"] == "fail" and "Read-only" in hb["error"]


def test_bad_week_config_error_still_heartbeats_fail(fake_run, monkeypatch, tmp_path):
    # The SystemExit branch of the blocker-2 fix, unpinned in round 2 (N3).
    with pytest.raises(SystemExit):
        run_main(monkeypatch, ["--week", "garbage", "--out-dir", str(fake_run)])
    hb = json.loads((tmp_path / "hb.json").read_text())
    assert hb["outcome"] == "fail"


def test_dry_run_failure_writes_no_heartbeat(fake_run, monkeypatch, tmp_path):
    def boom(prompt):
        raise RuntimeError("down")
    monkeypatch.setattr(ws, "synthesize", boom)
    rc = run_main(monkeypatch, ["--week", "2026-W33", "--dry-run",
                                "--out-dir", str(fake_run)])
    assert rc == 1
    assert not (tmp_path / "hb.json").exists()


def test_safe_int_and_summary_guard_nan():
    import numpy as np
    assert ws.safe_int(np.float64("nan")) == 0
    rows = pd.DataFrame([{"title": "T", "word_count": np.float64("nan"),
                          "topics": ["t"], "summary": np.float64("nan")}])
    prompt = ws.build_weekly_prompt("2026-W33", rows, "")
    assert "nan" not in prompt


def test_as_list_handles_arrays_none_and_scalars():
    import numpy as np
    assert ws.as_list(np.array(["a", "b"])) == ["a", "b"]
    assert ws.as_list(None) == []
    assert ws.as_list(3) == []


def test_prev_week_delta_is_carried(fake_run, monkeypatch):
    fake_run.mkdir(parents=True)
    (fake_run / "2026-W32.md").write_text(
        "---\narticle_count: 7\ntotal_words: 999\n---\nold\n")
    run_main(monkeypatch, ["--week", "2026-W33",
                           "--out-dir", str(fake_run), "--no-heartbeat"])
    text = (fake_run / "2026-W33.md").read_text()
    assert "prev_week:" in text and "articles: 7" in text


def test_date_precision_flags_proxy_dated_weeks(fake_run, monkeypatch, tmp_path):
    import pandas as pd
    df = make_df([
        {"title": "L", "source": "legacy_pdf", "date_saved": "2026-08-12",
         "word_count": 500, "topics": ["t"], "summary": "s"},
        {"title": "M", "date_archived": "2026-08-13", "word_count": 500,
         "topics": ["t"], "summary": "s"},
    ])
    idx = tmp_path / "archive_index.parquet"
    df.to_parquet(idx)
    monkeypatch.setattr(ws, "INDEX_PATH", idx)
    run_main(monkeypatch, ["--week", "2026-W33", "--out-dir",
                           str(tmp_path / "syn"), "--no-heartbeat"])
    text = (tmp_path / "syn" / "2026-W33.md").read_text()
    assert "date_precision: mixed" in text
    assert "proxy_dated_articles: 1" in text


def test_legacy_source_is_proxy_even_with_an_archive_date(fake_run, monkeypatch, tmp_path):
    # Exercises the startswith("legacy") clause specifically: no real legacy
    # row carries date_archived today, but the guard must hold if one ever
    # does - a legacy date is a conversion artifact, not a read event.
    df = make_df([{"title": "L", "source": "legacy_doc",
                   "date_archived": "2026-08-12", "word_count": 100,
                   "topics": ["t"], "summary": "s"}])
    idx = tmp_path / "archive_index.parquet"
    df.to_parquet(idx)
    monkeypatch.setattr(ws, "INDEX_PATH", idx)
    run_main(monkeypatch, ["--week", "2026-W33", "--out-dir",
                           str(tmp_path / "syn"), "--no-heartbeat"])
    text = (tmp_path / "syn" / "2026-W33.md").read_text()
    assert "date_precision: publication-proxy" in text


# ---- re-reads count as read this week (issue #34) ---------------------------
#
# Invented articles throughout. A re-read is a Matter item whose URL matched an
# article the archive already had; the sync records it in the manifest as
# skipped_reason=duplicate_url with reread_date = the UTC date of Matter's
# updated_at, and annotates the existing file's `matter_reread_at` list.

import frontmatter  # noqa: E402

W50_SUNDAY_2000_CST = dt.datetime(2026, 12, 14, 2, 0, tzinfo=dt.timezone.utc)
WEDNESDAY_AFTER = dt.datetime(2026, 12, 16, 19, 0, tzinfo=dt.timezone.utc)


def reread_item(path, url, date, status="already-in-file"):
    return {"skipped_reason": "duplicate_url", "duplicate_of": str(path), "url": url,
            "updated_at": f"{date}T15:20:47Z", "reread_date": date,
            "reread_recorded": status == "recorded", "reread_status": status,
            "checked_at": "2026-12-16T13:32:15Z"}


@pytest.fixture
def rr(tmp_path, monkeypatch):
    """Builds an index + vault manifest, runs main(), returns what it wrote."""
    vault = tmp_path / "vault"
    (vault / "Archived").mkdir(parents=True)
    out_dir = vault / "synthesis"
    idx = tmp_path / "archive_index.parquet"
    seen = {}

    def fake_synth(prompt):
        seen["prompt"] = prompt
        return "A woven digest."

    monkeypatch.setattr(ws, "INDEX_PATH", idx)
    monkeypatch.setattr(ws, "HEARTBEAT", tmp_path / "hb.json")
    monkeypatch.setattr(ws, "synthesize", fake_synth)
    monkeypatch.setenv("INSTAPAPER_VAULT_PATH", str(vault))

    class R:
        pass
    r = R()
    r.vault, r.out_dir, r.idx, r.seen, r.tmp = vault, out_dir, idx, seen, tmp_path

    def old_article(name, url, first_read="2023-11-25", words=2380, history=None):
        """An Instapaper-era file the archive holds, plus its index row."""
        path = vault / "Archived" / f"{name}.md"
        meta = {"title": name, "original_url": url}
        if first_read:
            meta["date_archived"] = first_read
        if history:
            meta["matter_reread_at"] = history
        path.write_text(frontmatter.dumps(frontmatter.Post("body", **meta)), encoding="utf-8")
        return {"title": name, "source": "instapaper", "url": url, "word_count": words,
                "date_archived": first_read, "date_saved": "2023-10-12",
                "file_path": str(path), "topics": ["ideas"], "summary": "An old favourite."}

    def run(rows, items, week="2026-W50", now=WEDNESDAY_AFTER,
            watermark="2026-12-16T13:30:06Z", extra=()):
        make_df(rows).to_parquet(idx)
        manifest = {"items": items, "watermark": watermark}
        (vault / ".matter_manifest.json").write_text(json.dumps(manifest))
        monkeypatch.setattr(ws, "_utcnow", lambda: now)
        rc = run_main(monkeypatch, ["--week", week, *extra])
        out = out_dir / f"{week}.md"
        r.post = frontmatter.load(out) if out.exists() else None
        r.hb = json.loads((tmp_path / "hb.json").read_text()) if (tmp_path / "hb.json").exists() else None
        return rc

    r.old_article, r.run = old_article, run
    return r


def test_a_week_of_rereads_alone_gets_a_summary(rr):
    """Scenario: a week with no newly archived article and several re-reads.

    Both records carry reread_recorded=False, as every re-read does from its
    second night on; the old `week_rereads` filter on it counted 0 of W50's 16."""
    a = rr.old_article("An Old Favourite", "https://example.org/old-favourite")
    b = rr.old_article("Another Classic", "https://example.net/classic",
                       first_read="2024-02-17", words=1971)
    # Instapaper row with no archive date: its first read is the save date,
    # but THIS week's date is Matter's, so it is not proxy-dated.
    c = rr.old_article("Saved Only", "https://example.com/saved-only", first_read=None)
    rc = rr.run([a, b, c], {
        "itm_1": reread_item(a["file_path"], a["url"], "2026-12-10"),
        "itm_2": reread_item(b["file_path"], b["url"], "2026-12-12"),
        "itm_3": reread_item(c["file_path"], c["url"], "2026-12-13"),
    })
    assert rc == 0
    assert rr.post is not None, "a re-read-only week must get a summary"
    meta = rr.post.metadata
    assert meta["article_count"] == 3
    assert meta["new_reads"] == 0 and meta["rereads"] == 3
    assert meta["date_precision"] == "read-dates" and meta["proxy_dated_articles"] == 0
    by_title = {x["title"]: x for x in meta["articles"]}
    assert by_title["An Old Favourite"]["reread"] is True
    assert by_title["An Old Favourite"]["first_read"] == "2023-11-25"
    assert by_title["An Old Favourite"]["date_read"] == "2026-12-10"
    assert by_title["Another Classic"]["first_read"] == "2024-02-17"
    assert by_title["Saved Only"]["first_read"] == "2023-10-12"
    assert rr.hb["outcome"] == "ok" and rr.hb["articles"] == 3


def test_new_reads_and_rereads_are_told_apart_and_never_doubled(rr):
    """Scenario: new reads and re-reads together."""
    old = rr.old_article("An Old Favourite", "https://example.org/old-favourite")
    new = {"title": "Fresh Piece", "url": "https://example.com/fresh",
           "date_archived": "2026-12-13", "word_count": 900,
           "file_path": str(rr.vault / "matter" / "fresh.md")}
    # A second index copy of the same article (same URL, another file).
    copy = {**old, "file_path": str(rr.vault / "Archived" / "An Old Favourite 2.md")}
    rc = rr.run([old, copy, new], {
        # Two Matter items for the same old article, on two days...
        "itm_a": reread_item(old["file_path"], old["url"], "2026-12-09"),
        "itm_b": reread_item(old["file_path"], old["url"] + "?utm_source=x", "2026-12-11"),
        # ...and one matched to the copy, latest of all.
        "itm_d": reread_item(copy["file_path"], old["url"], "2026-12-12"),
        # A re-read event naming the article that is also a new read this week.
        "itm_c": reread_item(new["file_path"], new["url"], "2026-12-13"),
    })
    assert rc == 0
    arts = rr.post.metadata["articles"]
    titles = [x["title"] for x in arts]
    assert sorted(titles) == ["An Old Favourite", "Fresh Piece"], titles
    fresh = next(x for x in arts if x["title"] == "Fresh Piece")
    assert "reread" not in fresh, "a first read is not marked as a re-read"
    old_row = next(x for x in arts if x["title"] == "An Old Favourite")
    assert old_row["reread"] is True and old_row["date_read"] == "2026-12-12"
    assert rr.post.metadata["new_reads"] == 1 and rr.post.metadata["rereads"] == 1


def test_stale_data_on_sunday_evening_is_stated_with_its_age(rr, capsys):
    """Scenario: an article finished Sunday afternoon, after the 07:30 sync.

    The job cannot see it, so it must say plainly how old its data is."""
    a = rr.old_article("An Old Favourite", "https://example.org/old-favourite")
    rc = rr.run([a], {"itm_1": reread_item(a["file_path"], a["url"], "2026-12-10")},
                now=W50_SUNDAY_2000_CST, watermark="2026-12-13T13:30:00Z")
    assert rc == 0
    meta = rr.post.metadata
    assert meta["data_complete"] is False
    assert meta["data_as_of"] == "2026-12-13T13:30:00Z"
    assert "12.5 hours" in meta["data_note"]
    assert rr.hb["data_complete"] is False and rr.hb["data_age_hours"] == 12.5
    assert "12.5 hours" in capsys.readouterr().out


def test_data_synced_after_the_week_closed_carries_no_note(rr):
    a = rr.old_article("An Old Favourite", "https://example.org/old-favourite")
    # Watermark is Monday 00:00 UTC exactly: every UTC date of the week is in.
    rr.run([a], {"itm_1": reread_item(a["file_path"], a["url"], "2026-12-10")},
           watermark="2026-12-14T00:00:00Z")
    meta = rr.post.metadata
    assert meta["data_complete"] is True
    assert "data_note" not in meta


def test_a_failed_index_rebuild_makes_the_data_as_old_as_the_last_good_one(rr):
    new = {"title": "Fresh Piece", "url": "https://example.com/fresh",
           "date_archived": "2026-12-09", "word_count": 900}
    (rr.tmp / "archive_index.status.json").write_text(json.dumps({
        "last_success": {"at": "2026-12-11T13:35:00Z"},
        "last_failure": {"at": "2026-12-15T13:40:00Z", "since": "2026-12-12T13:40:00Z",
                         "reason": "timed out", "attempts": 4},
    }))
    rr.run([new], {}, watermark="2026-12-16T13:30:06Z")
    meta = rr.post.metadata
    assert meta["data_as_of"] == "2026-12-11T13:35:00Z"
    assert meta["data_complete"] is False
    assert "index" in meta["data_note"]


def test_a_truly_empty_week_is_said_in_the_log_and_heartbeat(rr, capsys):
    """Scenario: no new reads and no re-reads."""
    a = rr.old_article("An Old Favourite", "https://example.org/old-favourite")
    rc = rr.run([a], {"itm_1": reread_item(a["file_path"], a["url"], "2026-11-20")})
    assert rc == 0
    assert rr.post is None
    assert "no articles read" in capsys.readouterr().out
    assert rr.hb["outcome"] == "ok" and rr.hb["articles"] == 0


def test_catch_up_run_by_hand_writes_the_week(rr):
    """Scenario: catch-up. Run for 2026-W50 on the Wednesday after."""
    a = rr.old_article("An Old Favourite", "https://example.org/old-favourite")
    rc = rr.run([a], {"itm_1": reread_item(a["file_path"], a["url"], "2026-12-13")},
                week="2026-W50", now=WEDNESDAY_AFTER)
    assert rc == 0
    assert (rr.out_dir / "2026-W50.md").exists()
    assert rr.post.metadata["week"] == "2026-W50"


def test_an_earlier_reread_overwritten_in_the_manifest_is_found_in_the_file(rr):
    # The manifest keeps only the LATEST reread_date per item. Opened in W50
    # and again in W51, the W50 open survives only in the file's history.
    a = rr.old_article("An Old Favourite", "https://example.org/old-favourite",
                       history=["2026-12-09", "2026-12-15"])
    rr.run([a], {"itm_1": reread_item(a["file_path"], a["url"], "2026-12-15")})
    assert rr.post is not None
    (art,) = rr.post.metadata["articles"]
    assert art["reread"] is True and art["date_read"] == "2026-12-09"


def test_an_unmatched_reread_is_counted_and_said(rr):
    a = rr.old_article("An Old Favourite", "https://example.org/old-favourite")
    rr.run([a], {
        "itm_1": reread_item(a["file_path"], a["url"], "2026-12-10"),
        "itm_2": reread_item(rr.vault / "Archived" / "gone.md", "https://example.org/gone", "2026-12-11"),
    })
    meta = rr.post.metadata
    assert meta["rereads"] == 1
    assert meta["rereads_unresolved"] == 1
    assert "could not be found" in meta["data_note"]


def test_a_stale_path_in_the_manifest_resolves_by_url(rr):
    # 60 of the 998 real re-read records name a path the index no longer has.
    a = rr.old_article("An Old Favourite", "https://example.org/old-favourite")
    rr.run([a], {"itm_1": reread_item(rr.vault / "Archived" / "renamed.md",
                                       "https://www.example.org/old-favourite/", "2026-12-10")})
    meta = rr.post.metadata
    assert meta["rereads"] == 1 and meta["rereads_unresolved"] == 0
    assert meta["articles"][0]["title"] == "An Old Favourite"


@pytest.mark.parametrize("manifest_text", ["{not json", None])
def test_an_unreadable_manifest_fails_visibly_and_writes_nothing(rr, monkeypatch, manifest_text):
    # The manifest is now where a week's re-reads come from: without it a
    # re-read-only week would read as "nothing read", a confident page from
    # partial data. Corrupt or missing, the run fails and says which input.
    new = {"title": "Fresh Piece", "url": "https://example.com/fresh",
           "date_archived": "2026-12-09", "word_count": 900}
    make_df([new]).to_parquet(rr.idx)
    if manifest_text is not None:
        (rr.vault / ".matter_manifest.json").write_text(manifest_text)
    with pytest.raises(SystemExit) as exc:
        run_main(monkeypatch, ["--week", "2026-W50"])
    assert exc.value.code not in (0, None)
    assert not (rr.out_dir / "2026-W50.md").exists()
    hb = json.loads((rr.tmp / "hb.json").read_text())
    assert hb["outcome"] == "fail" and "manifest" in hb["error"]


def test_the_prompt_marks_rereads_without_overclaiming():
    rows = pd.DataFrame([
        {"title": "Fresh", "word_count": 900, "topics": ["t"], "summary": "s", "reread": False},
        {"title": "Old", "word_count": 2000, "topics": ["t"], "summary": "s", "reread": True,
         "first_read": "2023-11-25"},
    ])
    prompt = ws.build_weekly_prompt("2026-W50", rows, "")
    old_line = next(line for line in prompt.splitlines() if "“Old”" in line)
    fresh_line = next(line for line in prompt.splitlines() if "“Fresh”" in line)
    assert "opened again" in old_line and "2023-11-25" in old_line
    assert "opened again" not in fresh_line
    assert "do not say" in prompt.lower()
