"""Titles reach the index as text, not HTML (issue #23).

Some exporters stored titles with their HTML entities still in them, so the
site showed "that&#8217;s" instead of "that's". The index build unescapes each
title once, so every reader of the index gets the real text.

Everything here is synthetic: a fixture vault in tmp_path, the output
redirected there too.
"""
import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts" / "core"))
import build_index  # noqa: E402


def _article(path, title, url):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        f"---\ntitle: '{title}'\noriginal_url: \"{url}\"\n"
        "date_archived: 2026-08-01\nword_count: 900\n---\n\nBody.\n",
        encoding="utf-8")


@pytest.fixture
def vault(tmp_path, monkeypatch):
    monkeypatch.setattr(build_index, "VAULT_PATH", tmp_path / "vault")
    monkeypatch.setattr(build_index, "DATA_DIR", tmp_path / "out")
    monkeypatch.setattr(build_index, "INDEX_PATH", tmp_path / "out" / "i.parquet")
    return tmp_path / "vault"


# One of each entity kind found in the real index's titles (25 Dec 2026).
ENTITY_TITLES = {
    "That&#8217;s the Point": "That’s the Point",
    "&#8216;Quoted&#8217; Words": "‘Quoted’ Words",
    "It&#39;s Fine": "It's Fine",
    "&quot;Said&quot; So": '"Said" So',
    "Before &mdash; After": "Before — After",
    "Non&nbsp;Breaking": "Non Breaking",
}


def test_titles_with_html_entities_are_unescaped_in_the_index(vault):
    """Mutation: drop the unescape from the build and this fails."""
    for n, raw in enumerate(ENTITY_TITLES):
        _article(vault / "Archived" / f"{n}.md", raw, f"https://example.com/{n}")

    assert build_index.build_index() == 0

    titles = set(pd.read_parquet(build_index.INDEX_PATH)["title"])
    assert titles == set(ENTITY_TITLES.values())


def test_plain_titles_and_bare_ampersands_pass_through_unchanged(vault):
    """Mutation: unescape twice, or escape instead, and the literal survives
    no longer."""
    _article(vault / "a.md", "Salt & Pepper", "https://example.com/a")
    _article(vault / "b.md", "Writing &amp;#8217; Literally", "https://example.com/b")
    _article(vault / "c.md", "A Plain Title", "https://example.com/c")

    assert build_index.build_index() == 0

    titles = set(pd.read_parquet(build_index.INDEX_PATH)["title"])
    # Once, not until nothing changes: "&amp;#8217;" is an author writing about
    # the entity, and one unescape gives back exactly what they wrote.
    assert titles == {"Salt & Pepper", "Writing &#8217; Literally", "A Plain Title"}


def test_a_title_that_is_not_text_is_left_alone():
    """YAML can hand back a number or nothing for a title. Mutation: call
    html.unescape on every value and this raises."""
    df = pd.DataFrame({"title": ["Tom &amp; Jerry", 1984, None]})

    out = build_index.unescape_titles(df)

    assert out["title"].tolist() == ["Tom & Jerry", 1984, None]


def test_dedupe_sees_the_unescaped_title(vault):
    """Dedupe matches a Matter copy and an Instapaper copy by title, so it has to
    see the real text. Mutation: unescape after dedupe and both rows survive."""
    (vault / "matter").mkdir(parents=True)
    (vault / "Archived").mkdir(parents=True)
    (vault / "matter" / "m.md").write_text(
        "---\ntitle: 'That’s the Point'\noriginal_url: \"https://example.com/m\"\n"
        "source: matter\nmatter_id: itm_m\ndate_archived: 2026-08-03\nword_count: 900\n"
        "---\n\nBody.\n", encoding="utf-8")
    (vault / "Archived" / "i.md").write_text(
        "---\ntitle: 'That&#8217;s the Point'\noriginal_url: \"https://example.com/i\"\n"
        "instapaper_id: 4242\ndate_archived: 2026-08-01\nword_count: 900\n"
        "---\n\nBody.\n", encoding="utf-8")

    assert build_index.build_index() == 0

    df = pd.read_parquet(build_index.INDEX_PATH)
    assert df["source"].tolist() == ["matter"], "the Matter copy supersedes the Instapaper one"
