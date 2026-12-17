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
    # A Sunday run digests the week ending that evening, not one seven days
    # stale (round-1 review blocker 1). The scheduled run is Monday since PR #35.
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


# ---- data freshness (issue #34, rescoped on PR #35) -------------------------
#
# The summary says how fresh its data is. `data_as_of` is the Matter
# manifest's watermark (the start of the last sync that finished with no
# errors), or the last good index rebuild when that is older. Matter dates are
# UTC days, so a week is complete once the data reaches the next Monday 00:00
# UTC. Data that stops short of that is a failed input: the run says so, exits
# non-zero and never replaces a summary written from complete data.

import frontmatter  # noqa: E402

SUNDAY_2000_CST = dt.datetime(2026, 12, 14, 2, 0, tzinfo=dt.timezone.utc)
MONDAY_0900_CST = dt.datetime(2026, 12, 14, 15, 0, tzinfo=dt.timezone.utc)
WEDNESDAY_AFTER = dt.datetime(2026, 12, 16, 19, 0, tzinfo=dt.timezone.utc)
FRESH_READ = {"title": "A Field Guide to Small Repairs", "url": "https://example.blog/small-repairs",
              "date_archived": "2026-12-09", "word_count": 2705}


@pytest.fixture
def fr(tmp_path, monkeypatch):
    """An index, a vault manifest and an index status file; runs main()."""
    vault = tmp_path / "vault"
    vault.mkdir()
    idx = tmp_path / "archive_index.parquet"
    calls = []

    def fake_synth(prompt):
        calls.append(prompt)
        return "A woven digest."

    monkeypatch.setattr(ws, "INDEX_PATH", idx)
    monkeypatch.setattr(ws, "HEARTBEAT", tmp_path / "hb.json")
    monkeypatch.setattr(ws, "synthesize", fake_synth)
    monkeypatch.setenv("INSTAPAPER_VAULT_PATH", str(vault))

    class R:
        pass
    r = R()
    r.vault, r.out_dir, r.idx, r.tmp, r.calls = vault, vault / "synthesis", idx, tmp_path, calls

    def run(rows=(FRESH_READ,), week="2026-W50", now=MONDAY_0900_CST,
            watermark="2026-12-14T13:30:06Z", status=None, extra=()):
        make_df(list(rows)).to_parquet(idx)
        manifest = {"items": {}}
        if watermark is not None:
            manifest["watermark"] = watermark
        (vault / ".matter_manifest.json").write_text(json.dumps(manifest))
        if status is not None:
            (tmp_path / "archive_index.status.json").write_text(json.dumps(status))
        monkeypatch.setattr(ws, "_utcnow", lambda: now)
        rc = run_main(monkeypatch, ["--week", week, *extra])
        out = r.out_dir / f"{week}.md"
        r.post = frontmatter.load(out) if out.exists() else None
        hb = tmp_path / "hb.json"
        r.hb = json.loads(hb.read_text()) if hb.exists() else None
        return rc

    r.run = run
    return r


def test_the_monday_run_after_the_sync_is_complete_and_says_nothing(fr):
    rc = fr.run()
    assert rc == 0
    meta = fr.post.metadata
    assert meta["data_complete"] is True
    assert meta["data_as_of"] == "2026-12-14T13:30:06Z"
    assert "data_note" not in meta
    assert fr.hb["outcome"] == "ok" and fr.hb["data_complete"] is True


def test_stale_data_is_said_with_its_age_and_the_run_fails(fr, capsys):
    """Scenario: an article finished Sunday afternoon, after the 07:30 sync."""
    rc = fr.run(now=SUNDAY_2000_CST, watermark="2026-12-13T13:30:00Z")
    assert rc == 1, "data short of the week's end is a failed input"
    meta = fr.post.metadata
    assert meta["data_complete"] is False
    assert meta["data_as_of"] == "2026-12-13T13:30:00Z"
    assert "Matter was last synced" in meta["data_note"] and "12.5 hours" in meta["data_note"]
    assert fr.hb["outcome"] == "fail" and "12.5 hours" in fr.hb["error"]
    assert fr.hb["data_complete"] is False and fr.hb["data_age_hours"] == 12.5
    assert "12.5 hours" in capsys.readouterr().out


def test_a_failed_index_rebuild_makes_the_data_as_old_as_the_last_good_one(fr):
    rc = fr.run(now=WEDNESDAY_AFTER, watermark="2026-12-16T13:30:06Z", status={
        "last_success": {"at": "2026-12-11T13:35:00Z"},
        "last_failure": {"at": "2026-12-15T13:40:00Z", "since": "2026-12-12T13:40:00Z",
                         "reason": "timed out", "attempts": 4},
    })
    assert rc == 1
    meta = fr.post.metadata
    assert meta["data_as_of"] == "2026-12-11T13:35:00Z"
    assert meta["data_age_hours"] == 125.4  # 125.42, to one decimal
    assert meta["data_note"].startswith("The archive index was last rebuilt Fri Dec 11")
    assert "(rebuilds have failed since)" in meta["data_note"]


def test_an_unknown_last_sync_is_said_and_fails(fr):
    rc = fr.run(watermark=None)
    assert rc == 1
    meta = fr.post.metadata
    assert meta["data_as_of"] is None and meta["data_complete"] is False
    assert "When Matter was last synced is unknown" in meta["data_note"]


def test_a_truly_empty_week_is_ok_and_the_heartbeat_says_so(fr, capsys):
    """Scenario: no reads, on data that covers the week."""
    rc = fr.run(rows=[{**FRESH_READ, "date_archived": "2026-11-20"}])
    assert rc == 0
    assert fr.post is None
    assert "no articles read" in capsys.readouterr().out
    assert fr.hb["outcome"] == "ok" and fr.hb["articles"] == 0
    assert fr.hb["data_complete"] is True


def test_an_empty_week_on_stale_data_is_not_called_empty(fr):
    # W50 as it happened: zero new reads in an index 12.5 hours old.
    rc = fr.run(rows=[{**FRESH_READ, "date_archived": "2026-11-20"}],
                now=SUNDAY_2000_CST, watermark="2026-12-13T13:30:00Z")
    assert rc == 1
    assert fr.post is None
    assert fr.hb["outcome"] == "fail" and "12.5 hours" in fr.hb["error"]


def test_a_model_failure_heartbeat_still_carries_freshness(fr, monkeypatch):
    def boom(prompt):
        raise RuntimeError("LM Studio unreachable")
    monkeypatch.setattr(ws, "synthesize", boom)
    assert fr.run() == 1
    assert fr.hb["outcome"] == "fail" and fr.hb["data_as_of"] == "2026-12-14T13:30:06Z"


def test_a_complete_summary_is_kept_when_the_new_data_is_stale(fr):
    fr.out_dir.mkdir()
    good = fr.out_dir / "2026-W50.md"
    good.write_text("---\nweek: 2026-W50\ndata_complete: true\narticle_count: 1\n---\n\nGood.\n")
    before = good.read_text()
    rc = fr.run(now=SUNDAY_2000_CST, watermark="2026-12-13T13:30:00Z")
    assert rc == 1
    assert good.read_text() == before, "the summary written from complete data stays"
    assert fr.calls == [], "no model call for a summary that will not be written"
    assert fr.hb["outcome"] == "fail"


def test_catch_up_run_by_hand_writes_the_week(fr):
    """Scenario: catch-up. Run for 2026-W50 on the Wednesday after."""
    rc = fr.run(week="2026-W50", now=WEDNESDAY_AFTER, watermark="2026-12-16T13:30:06Z")
    assert rc == 0
    assert fr.post.metadata["week"] == "2026-W50"
    assert fr.post.metadata["article_count"] == 1


def test_rereads_are_not_counted_or_recorded(fr):
    # Matter's touches on finished articles are not reading (issues #34, #36):
    # no re-read stat, no re-read rows.
    rc = fr.run()
    assert rc == 0
    meta = fr.post.metadata
    assert "rereads_recorded" not in meta
    assert meta["article_count"] == 1


@pytest.mark.parametrize("manifest_text", ["{not json", None])
def test_an_unreadable_manifest_fails_visibly_and_writes_nothing(fr, monkeypatch, manifest_text):
    # The manifest sits on the vault beside synthesis/: missing means an
    # unmounted vault or a broken sync, and freshness cannot be established.
    make_df([FRESH_READ]).to_parquet(fr.idx)
    if manifest_text is not None:
        (fr.vault / ".matter_manifest.json").write_text(manifest_text)
    with pytest.raises(SystemExit) as exc:
        run_main(monkeypatch, ["--week", "2026-W50"])
    assert exc.value.code not in (0, None)
    assert not (fr.out_dir / "2026-W50.md").exists()
    hb = json.loads((fr.tmp / "hb.json").read_text())
    assert hb["outcome"] == "fail" and "manifest" in hb["error"]
    assert "freshness" in hb["error"] and "re-read" not in hb["error"].lower()
