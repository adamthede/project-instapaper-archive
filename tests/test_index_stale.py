"""A failed index rebuild fails visibly, never confidently (issue #32).

On 5, 6, 7 and 8 Dec 2026 the nightly's index leg timed out, and the site leg
rebuilt and published reading.adamthede.com from the 4 Dec index with a
dateline reading "as of" each new day. The portfolio rule for scheduled jobs:
contain the failure, keep the last good output with a visible stale note,
exit non-zero, never write a confident page from partial data.

Three hands, one status file (scripts/matter/index_status.py):

* build_index.py records each good rebuild (tests/test_index_incremental.py),
* the nightly's rebuild_index leg records each failure (here),
* the site generator turns "the last attempt failed" into a note on the home
  page, and the heartbeat carries the same facts (here).

Every test names, in its docstring, the mutation it catches. Nothing here
publishes: deploy_site is never reached, and READING_DEPLOY is cleared.
"""
import importlib.util
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))
sys.path.insert(0, str(REPO / "site"))

from matter import index_status  # noqa: E402
from matter import sync as sync_module  # noqa: E402
import generate as gen  # noqa: E402

# The cover's own synthetic corpus and week files, reused rather than retyped.
from test_site_cover import WEEKS, index_file, synth_dir  # noqa: E402,F401

# Midday UTC, so the local calendar date is the same in every timezone this
# suite plausibly runs in.
GOOD = "2026-12-04T12:00:00Z"
FIRST_FAIL = "2026-12-05T12:00:00Z"
LAST_FAIL = "2026-12-08T12:00:00Z"


@pytest.fixture(autouse=True)
def _never_publish(monkeypatch):
    monkeypatch.delenv(sync_module.DEPLOY_OPT_IN_ENV, raising=False)


def _clock(monkeypatch, *moments):
    """index_status's clock, scripted."""
    seq = iter(moments)
    monkeypatch.setattr(index_status, "_now", lambda: next(seq))


# ---------------------------------------------------------------------------
# the status file
# ---------------------------------------------------------------------------

def test_a_failure_after_the_last_good_rebuild_is_stale(tmp_path, monkeypatch):
    """Catches staleness() ignoring a recorded failure, or reporting the
    failure's own time as the last rebuild."""
    idx = tmp_path / "archive_index.parquet"
    _clock(monkeypatch, GOOD, FIRST_FAIL)
    index_status.record_success(idx, mode="incremental")
    index_status.record_failure(idx, "build_index.py timed out after 1h")
    stale = index_status.staleness(idx)
    assert stale is not None
    assert stale.last_rebuilt == datetime(2026, 12, 4, 12, tzinfo=timezone.utc)
    assert stale.failing_since == datetime(2026, 12, 5, 12, tzinfo=timezone.utc)
    assert "timed out" in stale.reason


def test_repeated_failures_keep_the_first_one_as_the_start_of_the_outage(tmp_path, monkeypatch):
    """Catches `since` being overwritten by every new failure, which would turn
    four bad nights into "failing since this morning"."""
    idx = tmp_path / "archive_index.parquet"
    _clock(monkeypatch, GOOD, FIRST_FAIL, "2026-12-06T12:00:00Z", LAST_FAIL)
    index_status.record_success(idx)
    for _ in range(3):
        index_status.record_failure(idx, "timed out")
    stale = index_status.staleness(idx)
    assert stale.failing_since == datetime(2026, 12, 5, 12, tzinfo=timezone.utc)
    assert stale.last_attempt == datetime(2026, 12, 8, 12, tzinfo=timezone.utc)
    assert stale.attempts == 3


def test_a_good_rebuild_clears_the_outage(tmp_path, monkeypatch):
    """Catches a success that leaves the old failure in place: the note would
    clear, but the next outage would inherit the last one's start date and
    attempt count."""
    idx = tmp_path / "archive_index.parquet"
    _clock(monkeypatch, FIRST_FAIL, "2026-12-06T12:00:00Z", "2026-12-07T12:00:00Z")
    index_status.record_failure(idx, "timed out")
    index_status.record_success(idx, mode="incremental")
    assert index_status.staleness(idx) is None
    index_status.record_failure(idx, "exit 1")
    stale = index_status.staleness(idx)
    assert stale.attempts == 1
    assert stale.failing_since == datetime(2026, 12, 7, 12, tzinfo=timezone.utc)


def test_without_a_recorded_success_the_index_file_is_the_last_rebuild(tmp_path, monkeypatch):
    """Catches the first failure after this change ships showing no date: the
    live index predates the status file, so its own mtime is the evidence."""
    idx = tmp_path / "archive_index.parquet"
    idx.write_bytes(b"PAR1")
    built = datetime(2026, 12, 4, 12, tzinfo=timezone.utc).timestamp()
    os.utime(idx, (built, built))
    _clock(monkeypatch, FIRST_FAIL)
    index_status.record_failure(idx, "timed out")
    assert index_status.staleness(idx).last_rebuilt == datetime(2026, 12, 4, 12,
                                                                tzinfo=timezone.utc)


def test_no_status_or_an_unreadable_one_is_not_stale(tmp_path):
    """Catches a missing or corrupt status file breaking the site build or
    putting a warning on every page."""
    idx = tmp_path / "archive_index.parquet"
    assert index_status.staleness(idx) is None
    index_status.status_path(idx).write_text("{not json")
    assert index_status.staleness(idx) is None


# ---------------------------------------------------------------------------
# the nightly's rebuild_index leg records every way it can fail
# ---------------------------------------------------------------------------

@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A repo root with the build script and a vault that exists."""
    root = tmp_path / "repo"
    (root / "scripts" / "core").mkdir(parents=True)
    (root / "scripts" / "core" / "build_index.py").write_text("")
    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setattr(sync_module, "resolve_vault_path", lambda: vault)
    return root


def _repo_index(root):
    return root / "data" / "archive_index.parquet"


def test_a_timed_out_rebuild_is_recorded(repo, monkeypatch):
    """Catches the timeout branch returning False without a record - the
    exact failure of 5 to 8 Dec, which left nothing for the site to read."""
    def boom(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 3600)
    monkeypatch.setattr(sync_module.subprocess, "run", boom)
    assert sync_module.rebuild_index(repo) is False
    stale = index_status.staleness(_repo_index(repo))
    assert stale is not None and "timed out after 1h" in stale.reason


def test_a_rebuild_that_exits_nonzero_is_recorded(repo, monkeypatch):
    """Catches the non-zero branch returning False without a record."""
    monkeypatch.setattr(sync_module.subprocess, "run",
                        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, "", "boom"))
    assert sync_module.rebuild_index(repo) is False
    assert "exited 1" in index_status.staleness(_repo_index(repo)).reason


def test_a_rebuild_refused_for_a_missing_vault_is_recorded(repo, monkeypatch, tmp_path):
    """Catches the not-mounted refusal returning False without a record."""
    monkeypatch.setattr(sync_module, "resolve_vault_path", lambda: tmp_path / "gone")
    assert sync_module.rebuild_index(repo) is False
    assert "vault" in index_status.staleness(_repo_index(repo)).reason


def test_a_good_rebuild_records_no_failure(repo, monkeypatch):
    """Catches the leg recording a failure on success (the note would then
    show on a good night). build_index.py itself records the success."""
    monkeypatch.setattr(sync_module.subprocess, "run",
                        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "Index saved", ""))
    assert sync_module.rebuild_index(repo) is True
    assert index_status.staleness(_repo_index(repo)) is None


# ---------------------------------------------------------------------------
# the chain: retry after a failure, and say so in the heartbeat
# ---------------------------------------------------------------------------

@pytest.fixture
def exporter(monkeypatch, tmp_path):
    path = REPO / "scripts" / "core" / "export_matter_to_archive.py"
    spec = importlib.util.spec_from_file_location("exporter_under_test_stale", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "INDEX_PATH", tmp_path / "data" / "archive_index.parquet")
    return mod


class _Args:
    def __init__(self, **kw):
        self.dry_run = False
        self.enrich_local = True
        self.rebuild_index = True
        self.rebuild_site = True
        self.deploy = True
        self.__dict__.update(kw)


def _quiet_night():
    from matter.state import utcnow
    return sync_module.SyncResult(started_at=utcnow(), outcome="ok")


def test_a_quiet_night_still_retries_an_index_rebuild_that_failed(exporter, monkeypatch):
    """Catches the retry clause being dropped. The leg only runs when the sync
    wrote something; a failed rebuild followed by a night with nothing new
    would leave the index stale indefinitely, note and all."""
    calls = []
    monkeypatch.setattr(exporter.sync_module, "enrich_local", lambda _r: False)
    monkeypatch.setattr(exporter.sync_module, "rebuild_index",
                        lambda _r: calls.append(1) or True)
    monkeypatch.setattr(exporter.sync_module, "rebuild_site", lambda _r: True)
    monkeypatch.setattr(exporter.sync_module, "deploy_site", lambda _r: True)
    index_status.record_failure(exporter.INDEX_PATH, "timed out")
    legs = exporter.run_post_sync_legs(_Args(), _quiet_night())
    assert calls == [1] and legs["rebuild_index"] == "ok"


def test_a_quiet_night_with_a_current_index_still_skips_the_rebuild(exporter, monkeypatch):
    """Catches the retry clause firing when nothing is owed (a rebuild every
    night whether or not anything changed)."""
    calls = []
    monkeypatch.setattr(exporter.sync_module, "enrich_local", lambda _r: False)
    monkeypatch.setattr(exporter.sync_module, "rebuild_index",
                        lambda _r: calls.append(1) or True)
    monkeypatch.setattr(exporter.sync_module, "rebuild_site", lambda _r: True)
    monkeypatch.setattr(exporter.sync_module, "deploy_site", lambda _r: True)
    legs = exporter.run_post_sync_legs(_Args(), _quiet_night())
    assert calls == [] and "rebuild_index" not in legs


@pytest.fixture
def main_harness(exporter, tmp_path, monkeypatch):
    from matter.state import utcnow
    hb = tmp_path / "hb.json"
    vault = tmp_path / "vault"
    (vault / "matter").mkdir(parents=True)
    monkeypatch.setenv("INSTAPAPER_VAULT_PATH", str(vault))

    def fake_run_sync(config, client=None):
        r = sync_module.SyncResult(started_at=utcnow(), outcome="ok")
        r.finished_at = utcnow()
        r.new = 1
        return r

    monkeypatch.setattr(exporter, "run_sync", fake_run_sync)
    monkeypatch.setattr(sys, "argv", [
        "export_matter_to_archive.py", "--full", "--enrich-local", "--rebuild-index",
        "--rebuild-site", "--deploy", "--heartbeat", str(hb), "--quiet",
        "--no-freshness-check"])
    monkeypatch.setattr(exporter.sync_module, "enrich_local", lambda _r: False)
    monkeypatch.setattr(exporter.sync_module, "rebuild_site", lambda _r: True)
    monkeypatch.setattr(exporter.sync_module, "deploy_site", lambda _r: True)
    return exporter, hb


def test_a_failed_index_leg_fails_the_night_and_names_the_stale_index(main_harness, monkeypatch):
    """Catches the heartbeat not carrying the stale index, and (already true
    before this change, pinned here) a failed index leg exiting 0 or reporting
    an ok night while the site deploys from old data."""
    exporter, hb = main_harness
    _clock(monkeypatch, GOOD, LAST_FAIL)
    index_status.record_success(exporter.INDEX_PATH, mode="incremental")

    def times_out(_root):
        index_status.record_failure(exporter.INDEX_PATH, "build_index.py timed out after 1h")
        return False

    monkeypatch.setattr(exporter.sync_module, "rebuild_index", times_out)
    assert exporter.main() == 1
    written = json.loads(hb.read_text())
    assert written["outcome"] == "fail"
    assert written["legs"]["rebuild_index"] == "fail"
    assert written["legs"]["deploy"] == "ok", "the site still ships, carrying the note"
    assert written["index_stale"]["last_rebuilt"] == GOOD
    assert "timed out" in written["index_stale"]["reason"]


def test_a_leg_that_raises_after_a_failed_rebuild_still_names_the_stale_index(
        main_harness, monkeypatch):
    """Catches the exception path's heartbeat leaving index_stale out. A site
    leg that raises after the index leg failed is the worst night: the cockpit
    must still see that the index is behind, not only that something threw."""
    exporter, hb = main_harness
    _clock(monkeypatch, GOOD, LAST_FAIL)
    index_status.record_success(exporter.INDEX_PATH, mode="incremental")

    def times_out(_root):
        index_status.record_failure(exporter.INDEX_PATH, "build_index.py timed out after 1h")
        return False

    def raises(_root):
        raise RuntimeError("site generator blew up")

    monkeypatch.setattr(exporter.sync_module, "rebuild_index", times_out)
    monkeypatch.setattr(exporter.sync_module, "rebuild_site", raises)
    with pytest.raises(RuntimeError):
        exporter.main()
    written = json.loads(hb.read_text())
    assert written["outcome"] == "fail"
    assert written["index_stale"]["last_rebuilt"] == GOOD


def test_an_unreadable_status_never_costs_the_night_its_heartbeat(main_harness, monkeypatch):
    """Catches a status read that raises taking the heartbeat write with it:
    the night would keep yesterday's heartbeat, which says ok."""
    exporter, hb = main_harness
    monkeypatch.setattr(exporter.sync_module, "rebuild_index", lambda _r: True)

    def boom(_path):
        raise RuntimeError("status file from the future")

    monkeypatch.setattr(exporter.sync_module.index_status, "staleness", boom)
    monkeypatch.setattr(exporter.sync_module, "index_rebuild_owed", lambda _p: False)
    assert exporter.main() == 0
    written = json.loads(hb.read_text())
    assert written["outcome"] == "ok" and written["index_stale"] is None


def test_a_good_night_reports_no_stale_index(main_harness, monkeypatch):
    """Catches index_stale being filled in on a night the index is current."""
    exporter, hb = main_harness
    monkeypatch.setattr(exporter.sync_module, "rebuild_index",
                        lambda _r: (index_status.record_success(exporter.INDEX_PATH), True)[1])
    assert exporter.main() == 0
    written = json.loads(hb.read_text())
    assert written["outcome"] == "ok" and written["index_stale"] is None


# ---------------------------------------------------------------------------
# the note on the home page
# ---------------------------------------------------------------------------

def _stale(index_path, monkeypatch):
    _clock(monkeypatch, GOOD, FIRST_FAIL, LAST_FAIL)
    index_status.record_success(index_path, mode="incremental")
    index_status.record_failure(index_path, "build_index.py timed out after 1h")
    index_status.record_failure(index_path, "build_index.py timed out after 1h")


def _build(synth_dir, index_path, out):
    gen.generate(synth_dir, out, index_path=index_path, unread_paths=None)
    return (out / "index.html").read_text(encoding="utf-8")


def test_the_home_page_carries_the_stale_note_after_a_failed_rebuild(synth_dir, index_file,
                                                                     tmp_path, monkeypatch):
    """Catches generate() never reading the status, the cover ignoring it, or
    the dateline still claiming "as of" today over a four-day-old index."""
    _stale(index_file, monkeypatch)
    page = _build(synth_dir, index_file, tmp_path / "_site")
    assert 'class="stale"' in page
    assert "Index last rebuilt 4 December 2026" in page
    assert "failing since 5 December" in page
    assert "as of 4 December 2026" in page
    today = datetime.now().strftime("%-d %B %Y")
    if today != "4 December 2026":
        assert f"as of {today}" not in page


def test_the_home_page_has_no_note_when_the_index_is_current(synth_dir, index_file, tmp_path,
                                                            monkeypatch):
    """Catches the note being drawn whenever a status file exists, rather than
    only when the last attempt failed."""
    _clock(monkeypatch, GOOD)
    index_status.record_success(index_file, mode="incremental")
    page = _build(synth_dir, index_file, tmp_path / "_site")
    assert 'class="stale"' not in page
    assert f"as of {datetime.now().strftime('%-d %B %Y')}" in page


def test_the_note_is_on_the_weeks_index_when_that_is_the_home_page(synth_dir, index_file,
                                                                  tmp_path, monkeypatch):
    """Catches the note living only on the cover. Without the taxonomy
    columns there is no cover and the weeks index is the home page - and it
    still prints the archive's totals from the same stale index."""
    df = pd.read_parquet(index_file)
    bare = tmp_path / "no-taxonomy.parquet"
    df.drop(columns=["canonical_entries"]).to_parquet(bare)
    _stale(bare, monkeypatch)
    page = _build(synth_dir, bare, tmp_path / "_site")
    assert "A Reading Life" not in page, "precondition: this build has no cover"
    assert 'class="stale"' in page and "Index last rebuilt 4 December 2026" in page


def test_the_note_names_its_colour_through_the_one_palette(synth_dir, index_file, tmp_path,
                                                         monkeypatch):
    """Catches the rose being pasted as a hex code into the note's rules
    instead of declared once in the stylesheet's single :root."""
    _stale(index_file, monkeypatch)
    _build(synth_dir, index_file, tmp_path / "_site")
    css = (tmp_path / "_site" / "style.css").read_text(encoding="utf-8")
    assert css.count(":root {") == 1
    assert "--rose:#fb7185" in css
    import re
    rules = "".join(re.findall(r"\.stale[^{}]*\{[^{}]*\}", css))
    assert rules, "no .stale rules in the stylesheet"
    assert "#fb7185" not in rules and "var(--rose)" in rules


# ---------------------------------------------------------------------------
# review of PR #33: what the first pass left unpinned
# ---------------------------------------------------------------------------

def _stale_since_the_fourth(index_path, monkeypatch):
    _clock(monkeypatch, GOOD, FIRST_FAIL, LAST_FAIL)
    index_status.record_success(index_path, mode="incremental")
    index_status.record_failure(index_path, "build_index.py timed out after 1h")
    index_status.record_failure(index_path, "build_index.py timed out after 1h")


@pytest.mark.parametrize("failure", ["vault unmounted", "auth error", "interrupted"])
def test_a_night_that_fails_before_the_legs_still_names_the_stale_index(
        main_harness, monkeypatch, tmp_path, failure):
    """Catches the early-failure heartbeat writing index_stale: null over a
    stale index. null means "current", so a night that never reached the legs
    (drive unmounted, Matter auth, Ctrl-C) made a confident wrong claim in the
    channel the cockpit reads."""
    from matter.errors import MatterAuthError
    exporter, hb = main_harness
    _stale_since_the_fourth(exporter.INDEX_PATH, monkeypatch)
    if failure == "vault unmounted":
        monkeypatch.setenv("INSTAPAPER_VAULT_PATH", str(tmp_path / "not-mounted"))
        monkeypatch.setattr(exporter, "run_sync", sync_module.run_sync)
    else:
        exc = MatterAuthError("token rejected") if failure == "auth error" else KeyboardInterrupt()

        def raises(config, client=None):
            raise exc

        monkeypatch.setattr(exporter, "run_sync", raises)
    assert exporter.main() == 2
    written = json.loads(hb.read_text())
    assert written["outcome"] == "fail"
    assert written["index_stale"] is not None, "a stale index reported as current"
    assert written["index_stale"]["last_rebuilt"] == GOOD
    assert written["index_stale"]["failing_since"] == FIRST_FAIL


def test_a_quiet_night_after_a_good_rebuild_skips_the_rebuild(exporter, monkeypatch):
    """Catches the retry being owed whenever a status file exists. After the
    first good night there always is one, so the leg would run every night and
    bring back the nightly walk this PR removes. The other skip test has no
    status file at all, so it cannot tell the two apart."""
    calls = []
    monkeypatch.setattr(exporter.sync_module, "enrich_local", lambda _r: False)
    monkeypatch.setattr(exporter.sync_module, "rebuild_index",
                        lambda _r: calls.append(1) or True)
    monkeypatch.setattr(exporter.sync_module, "rebuild_site", lambda _r: True)
    monkeypatch.setattr(exporter.sync_module, "deploy_site", lambda _r: True)
    _clock(monkeypatch, FIRST_FAIL, LAST_FAIL)
    index_status.record_failure(exporter.INDEX_PATH, "timed out")
    index_status.record_success(exporter.INDEX_PATH, mode="incremental")
    assert index_status.status_path(exporter.INDEX_PATH).exists()
    legs = exporter.run_post_sync_legs(_Args(), _quiet_night())
    assert calls == [] and "rebuild_index" not in legs


def test_a_rebuild_with_no_interpreter_is_recorded(repo, monkeypatch):
    """Catches the no-interpreter branch returning False without a record."""
    monkeypatch.setattr(sync_module, "_venv_python", lambda *_a, **_k: None)
    assert sync_module.rebuild_index(repo) is False
    assert "interpreter" in index_status.staleness(_repo_index(repo)).reason


def test_a_rebuild_with_the_script_missing_is_recorded(repo):
    """Catches the script-missing branch returning False without a record."""
    (repo / "scripts" / "core" / "build_index.py").unlink()
    assert sync_module.rebuild_index(repo) is False
    assert "not found" in index_status.staleness(_repo_index(repo)).reason


def test_an_index_written_at_the_moment_of_the_failure_is_current(tmp_path, monkeypatch):
    """Catches the boundary moving from >= to >: with no success recorded, an
    index file written at the very instant the failure was logged is the
    newer evidence, and the page must not call it stale."""
    idx = tmp_path / "archive_index.parquet"
    idx.write_bytes(b"PAR1")
    _clock(monkeypatch, LAST_FAIL)
    index_status.record_failure(idx, "build_index.py exited 1")
    moment = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc).timestamp()
    os.utime(idx, (moment, moment))
    assert index_status.staleness(idx) is None


@pytest.fixture
def six_hours_behind_utc():
    """A machine clock at UTC-6, as the Mac this runs on is all winter."""
    import time
    old = os.environ.get("TZ")
    os.environ["TZ"] = "Etc/GMT+6"
    time.tzset()
    yield
    if old is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = old
    time.tzset()


def test_the_note_gives_local_dates_and_stops_on_the_last_good_one(six_hours_behind_utc):
    """Catches the note's dates being UTC, and its body naming the wrong day.
    A rebuild at 03:30Z on 4 Dec happened on the evening of 3 Dec here, which
    is the date every other page shows; and the numbers stop on the last good
    rebuild, not on the first failure."""
    import htmlkit
    stale = index_status.Staleness(
        last_rebuilt=datetime(2026, 12, 4, 3, 30, tzinfo=timezone.utc),
        failing_since=datetime(2026, 12, 5, 3, 30, tzinfo=timezone.utc),
        last_attempt=datetime(2026, 12, 8, 3, 30, tzinfo=timezone.utc),
        reason="build_index.py timed out after 1h", attempts=4)
    note = htmlkit.stale_note(stale)
    assert "Index last rebuilt 3 December 2026" in note
    assert "failing since 4 December" in note
    assert "chart on this page stops on 3 December." in note
    assert htmlkit.stale_as_of(stale) == "3 December 2026"


def test_the_weeks_index_carries_no_note_when_the_cover_is_the_home_page(
        synth_dir, index_file, tmp_path, monkeypatch):
    """Catches the note spreading to /weeks/ when a cover exists: the mockup
    puts it on the home page only."""
    _stale(index_file, monkeypatch)
    out = tmp_path / "_site"
    page = _build(synth_dir, index_file, out)
    assert "A Reading Life" in page and 'class="stale"' in page, "precondition: a cover"
    weeks = (out / "weeks" / "index.html").read_text(encoding="utf-8")
    assert 'class="stale"' not in weeks
