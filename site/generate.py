#!/usr/bin/env python3
"""reading.adamthede.com - static site generator (Phase 3 of the weekly plan).

Renders the vault's synthesis/ files into the week-page idiom Adam approved
2026-08-19 (docs/mockups/2026-08-19-week-page-w33.html is the design
contract), plus a weeks index with a full-history trend strip.

Deliberately NOT Hugo: the Daybook reference architecture (audit Part 2,
verdict "migrate"). Everything renders from the synthesis files' frontmatter -
the parquet index is not read at all, so a site build has no dependency
beyond the vault being mounted.

    .venv/bin/python site/generate.py --out _site
    .venv/bin/python site/generate.py --synthesis-dir /path --out _site

Idempotent; regenerating overwrites. Build cost is file-writes, not compute
(~130 pages). Deploy is a separate act (site/DEPLOY.md) - this script never
touches the network.
"""
import argparse
import datetime as dt
import os
import re
import shutil
import tempfile
import sys
from pathlib import Path
from urllib.parse import urlparse

import frontmatter

sys.path.insert(0, str(Path(__file__).resolve().parent))
# scripts/ for the index status file the nightly writes (matter/ is standard
# library only). After site/, so nothing there can shadow a site module.
sys.path.insert(1, str(Path(__file__).resolve().parents[1] / "scripts"))
from matter import index_status  # noqa: E402
import corpus as corpus_mod  # noqa: E402
import cover  # noqa: E402
import deepdives  # noqa: E402
import htmlkit  # noqa: E402
import trends  # noqa: E402
import unread_pages as unread_mod  # noqa: E402
import vocabulary  # noqa: E402
from htmlkit import e, n, page  # noqa: E402,F401

SITE_TITLE = "The Week in Reading"
# Weeks before this are publication-date stragglers (1-8 weeks/year,
# 1953-2004, 28 files) - catalog artifacts, not reading history. Sustained
# weekly density starts 2005 (31 weeks) - measured 2026-08-20, Adam's call.
SITE_EPOCH_WEEK = "2005-W01"
DOMAIN = "reading.adamthede.com"
DEFAULT_INDEX = Path(__file__).resolve().parents[1] / "data" / "archive_index.parquet"
TAXONOMY_PATH = Path(__file__).resolve().parents[1] / "data" / "taxonomy" / "v1.yaml"


# ---------------------------------------------------------------------------
# data
# ---------------------------------------------------------------------------

def source_host(url):
    if not url:
        return ""
    host = urlparse(str(url)).netloc.lower()
    return host[4:] if host.startswith("www.") else host


def load_weeks(synthesis_dir):
    """All week files, sorted oldest first. Malformed files are skipped loudly
    on stderr rather than killing the whole build - one bad week must not
    take the site down (same posture as the Hugo frontmatter hazard in CC)."""
    weeks = []
    for f in sorted(Path(synthesis_dir).glob("*.md")):
        try:
            post = frontmatter.load(f)
            meta = dict(post.metadata)
            if not meta.get("week") or not isinstance(meta.get("articles"), list):
                raise ValueError("missing week/articles frontmatter")
            # Every stat the templates interpolate must be sound HERE, or a
            # single bad week kills the whole build at render time (round-1
            # review blocker 1). Coerce loudly; failure skips the week.
            dt.date.fromisoformat(str(meta["week_start"]))
            dt.date.fromisoformat(str(meta["week_end"]))
            meta["article_count"] = int(meta["article_count"])
            meta["total_words"] = int(meta["total_words"])
            meta["reading_time_hours"] = float(meta["reading_time_hours"])
            meta["prose"] = post.content.strip()
            # Older files predate the source field; derive at render time.
            for a in meta["articles"]:
                if not a.get("source"):
                    a["source"] = source_host(a.get("url"))
            weeks.append(meta)
        except Exception as e:
            print(f"skipping {f.name}: {e}", file=sys.stderr)
    weeks.sort(key=lambda m: str(m["week"]))
    return weeks


def _norm_title(t):
    return re.sub(r"[^a-z0-9]+", " ", str(t).lower()).strip()


def link_titles(paragraph, articles):
    """Escape a prose paragraph, bolding (and linking, when the article has a
    URL) any quoted span that matches a roster title. Deterministic - the
    digests quote titles verbatim, so no LLM re-run and no hallucinated
    markup; all 127 existing weeks get it at render time."""
    by_norm = {}
    for a in articles:
        key = _norm_title(a.get("title"))
        if key and key != "none":
            by_norm[key] = a
    out = []
    last = 0
    # Three dialects the model actually writes: curly quotes, straight
    # quotes, and markdown *emphasis* (16 corpus weeks). Matched asterisk
    # titles render with curly quotes so every page reads the same.
    pattern = r"[\u201c\"]([^\u201d\u201c\"\n]+)[\u201d\"]|\*([^*\n]+)\*"
    for m in re.finditer(pattern, paragraph):
        quoted = (m.group(1) or m.group(2)).strip().strip("\u201c\u201d\"")
        art = by_norm.get(_norm_title(quoted))
        if art is None:
            continue
        start, end = m.start(), m.end()
        # *"Title"* - the quote branch matches inside the asterisks; consume
        # the hugging asterisks too so they never leak into the prose.
        if start > 0 and paragraph[start - 1] == "*" and end < len(paragraph) and paragraph[end] == "*":
            start -= 1
            end += 1
        out.append(e(paragraph[last:start]))
        last = end
        inner = "\u201c" + e(quoted) + "\u201d"
        url = str(art.get("url") or "")
        if url.lower().startswith(("http://", "https://")):
            out.append(f'<a class="atitle" href="{e(url)}">{inner}</a>')
        else:
            out.append(f'<strong class="atitle">{inner}</strong>')
    out.append(e(paragraph[last:]))
    return "".join(out)


def split_prose(prose):
    """Paragraphs, plus the thread-of-the-week sentence lifted into its own
    callout when the digest closes with one (the prompt asks for it, so most
    weeks have it; a week without one just renders no callout)."""
    paras = [p.strip() for p in prose.split("\n\n") if p.strip()]
    thread = None
    if paras:
        m = re.search(r"([^.!?]*thread of the week[^.!?]*[.!?])\s*$",
                      paras[-1], re.IGNORECASE)
        if m is None:
            # 31 of 127 corpus weeks paraphrase instead of using the literal
            # phrase ("The week explored how..."). The prompt mandates that
            # the digest CLOSE with the thread, so the final sentence is the
            # thread by construction - lift it when it is sentence-sized.
            pieces = re.split(r"(?<=[.!?])\s+(?=[A-Z\u201c])", paras[-1])
            candidate = pieces[-1]
            balanced = (candidate.count("\u201c") == candidate.count("\u201d")
                        and candidate.count('"') % 2 == 0)
            if len(pieces) > 1 and 60 <= len(candidate) <= 400 and balanced:
                m = re.search(re.escape(candidate) + r"\s*$", paras[-1])
            elif (len(pieces) == 1 and len(paras) > 1
                    and 60 <= len(paras[-1]) <= 400):
                # 17 corpus weeks close with the thread as its own one-
                # sentence paragraph - lift the whole paragraph, but never
                # when it is the digest's ONLY paragraph.
                thread = paras.pop()
                return paras, thread
        if m:
            thread = m.group(0).strip() if m.lastindex is None else m.group(1).strip()
            remainder = paras[-1][: m.start()].strip()
            if remainder:
                paras[-1] = remainder
            else:
                paras.pop()
    return paras, thread


def day_series(meta):
    """(label, iso_date, words, count) for Mon..Sun of the week."""
    start = dt.date.fromisoformat(str(meta["week_start"]))
    days = []
    for i in range(7):
        d = start + dt.timedelta(days=i)
        arts = [a for a in meta["articles"] if str(a.get("date_read")) == d.isoformat()]
        days.append({"label": d.strftime("%a"), "date": d,
                     "words": sum(int(a.get("words") or 0) for a in arts),
                     "count": len(arts)})
    return days


def week_sources(meta):
    hosts = [a.get("source") or "" for a in meta["articles"]]
    hosts = [h for h in hosts if h]
    counts = {}
    for h in hosts:
        counts[h] = counts.get(h, 0) + 1
    repeats = sorted(((h, c) for h, c in counts.items() if c >= 2),
                     key=lambda kv: (-kv[1], kv[0]))
    return len(counts), repeats


def fmt_range(meta):
    a = dt.date.fromisoformat(str(meta["week_start"]))
    b = dt.date.fromisoformat(str(meta["week_end"]))
    if a.month == b.month:
        return f"{a.strftime('%B')} {a.day} – {b.day}, {b.year}"
    return f"{a.strftime('%b')} {a.day} – {b.strftime('%b')} {b.day}, {b.year}"


# ---------------------------------------------------------------------------
# templates
# ---------------------------------------------------------------------------

STYLE = """
:root { --bg:#1c1917; --bg-raise:#292524; --ink:#e7e5e4; --ink-2:#a8a29e;
  --ink-3:#78716c; --ink-4:#57504c; --rule:#44403c; --rule-2:#302b28;
  --amber:#fbbf24; --amber-dim:#92700c; --brand:#FF8F3B; --rose:#fb7185;
  --mono:ui-monospace,"SF Mono",Menlo,Consolas,monospace;
  --serif:Charter,"Bitstream Charter","Iowan Old Style","Palatino Linotype",Palatino,Georgia,serif; }
* { margin:0; padding:0; box-sizing:border-box; }
html, body { overflow-x:hidden; overflow-x:clip; }
body { background:var(--bg); color:var(--ink); line-height:1.5;
  font-family:ui-sans-serif,-apple-system,"Helvetica Neue",sans-serif; }
a { color:inherit; }
.page { max-width:720px; margin:0 auto; padding:64px 24px 96px; }
/* ---- sticky bar: the page row, then the sibling-site row ----
   Lifted from the books surface's styles.py (the .stickynav/.snin/.wordmark/
   .pagelinks/.sitelinks block) so reading, books and viewing carry the same
   bar. The 1180px inner measure is the books value and is kept deliberately:
   it is what puts the sibling links at the same x on all three sites at the
   same viewport width, which is the part a reader moving between them
   actually sees. It is wider than this site's 720px column, as it is wider
   than the books site's 980px one.
   The .pagelinks rules are now lifted too. Until 2026-09-08 this bar had no
   page-links row and no page to point at; the cover at the root and the weeks
   index at /weeks/ made six destinations, which is what books and viewing
   already carry. The books media rule that hides .sitelinks below 880px comes
   with the row: with both rows present there is no longer space for the
   siblings on a phone, and the bar behaves as the books bar does. */
.stickynav { position:sticky; top:0; z-index:20; background:var(--bg);
  border-bottom:1px solid var(--rule); }
.snin { max-width:1180px; margin:0 auto; padding:11px 24px; display:flex;
  align-items:baseline; gap:26px; flex-wrap:wrap; }
.wordmark { font-family:var(--mono); font-size:11px; letter-spacing:.2em;
  text-transform:uppercase; color:var(--brand); text-decoration:none;
  white-space:nowrap; }
.wordmark i { font-style:normal; color:var(--ink-4); }
.wordmark i::before { content:" / "; }
.pagelinks { display:flex; gap:22px; flex-wrap:wrap; font-family:var(--mono);
  font-size:11px; letter-spacing:.13em; text-transform:uppercase; }
.pagelinks a { color:var(--ink-4); text-decoration:none; }
.pagelinks a:hover { color:var(--brand); }
.pagelinks .here { color:var(--ink); border-bottom:1px solid var(--amber);
  padding-bottom:3px; }
.sitelinks { margin-left:auto; display:flex; gap:18px; font-family:var(--mono);
  font-size:11px; letter-spacing:.13em; text-transform:uppercase;
  color:var(--ink-4); }
.sitelinks a { color:var(--ink-3); text-decoration:none; }
.sitelinks a:hover { color:var(--brand); }
.sitelinks .on { color:var(--ink-2); }
.label { font-family:ui-monospace,"SF Mono",Menlo,monospace; font-size:11px;
  letter-spacing:.14em; text-transform:uppercase; color:var(--ink-3); }
.num { font-variant-numeric:tabular-nums; }
header { border-bottom:1px solid var(--rule); padding-bottom:28px; }
header .kicker { color:var(--brand); text-decoration:none; display:inline-block; }
h1 { font-size:56px; font-weight:200; letter-spacing:-.02em; margin-top:10px; }
h1 .wk { color:var(--amber); }
.daterange { margin-top:6px; color:var(--ink-2); font-size:15px; }
.provenance { margin-top:10px; color:var(--ink-2); }
/* The stale-index note (issue #32), drawn only when the last index rebuild
   failed. Rose is the one colour on this site that means "something is
   wrong"; amber already means data. Mockup:
   docs/mockups/2026-12-08-index-stale-note.html. */
.stale { margin-top:16px; max-width:820px; padding:11px 0 12px 14px;
  border-left:2px solid var(--rose); }
.stale .sk { display:block; font-family:var(--mono); font-size:11.5px;
  letter-spacing:.1em; text-transform:uppercase; color:var(--rose); }
.stale .sd { display:block; margin-top:5px; font-family:var(--mono);
  font-size:10.5px; line-height:1.7; letter-spacing:.02em; color:var(--ink-2); }
.stats { display:flex; gap:40px; flex-wrap:wrap; padding:32px 0;
  border-bottom:1px solid var(--rule); }
.stat .v { font-size:40px; font-weight:200; }
.stat .v em { font-style:normal; font-size:20px; color:var(--ink-2); }
.stat .l { margin-top:2px; }
.stat .delta { margin-top:4px; font-family:ui-monospace,"SF Mono",Menlo,monospace;
  font-size:11px; color:var(--ink-3); font-variant-numeric:tabular-nums; }
.stat .delta b { color:var(--ink-2); font-weight:400; }
.stat.time .v { color:var(--amber); }
section { padding:36px 0 0; }
.prose { font-family:Charter,Georgia,serif; font-size:17px; line-height:1.75;
  max-width:640px; }
.prose p+p { margin-top:1.2em; }
.prose .lede::first-letter { color:var(--brand); font-size:3.1em; float:left;
  line-height:.82; padding-right:8px; font-weight:400; }
.thread { margin-top:28px; padding:18px 20px; background:var(--bg-raise);
  border-left:2px solid var(--brand); font-family:Charter,Georgia,serif;
  font-size:16px; }
.prose .atitle, .thread .atitle { font-weight:700; color:var(--amber);
  text-decoration:none; }
a.atitle:hover { color:var(--brand); }
.viz-title { margin-bottom:18px; }
.days { display:flex; gap:2px; align-items:flex-end; height:140px; margin-top:8px; }
.day { flex:1; display:flex; flex-direction:column; justify-content:flex-end; height:100%; }
.day .bar { background:var(--amber-dim); border-radius:4px 4px 0 0; min-height:2px;
  transition:background .15s; }
.day.peak .bar { background:var(--amber); }
.day:hover .bar { background:var(--brand); }
.day .dl { text-align:center; margin-top:8px; }
.day .dv { text-align:center; font-size:12px; color:var(--ink-2); margin-bottom:4px; }
.day.peak .dv { color:var(--amber); }
/* styled tooltips (trend bars + day bars) */
[data-tip] { position:relative; }
[data-tip]::after { content:attr(data-tip); position:absolute;
  bottom:calc(100% + 10px); left:50%; transform:translateX(-50%);
  background:#0c0a09; color:var(--ink); border:1px solid var(--rule);
  border-left:2px solid var(--amber); padding:7px 11px; border-radius:4px;
  font-family:ui-monospace,"SF Mono",Menlo,monospace; font-size:11.5px;
  letter-spacing:.02em; white-space:nowrap; opacity:0; pointer-events:none;
  transition:opacity .12s; z-index:6; }
[data-tip]:hover::after { opacity:1; }
@media (hover:none) { [data-tip]::after { display:none; } }
.roster { margin-top:8px; }
.row { display:grid; grid-template-columns:44px 1fr 64px; gap:12px;
  align-items:baseline; padding:7px 0; border-bottom:1px solid #2a2523;
  text-decoration:none; }
.row:hover { background:var(--bg-raise); }
.row .d { font-size:12px; color:var(--ink-3); }
.row .t { font-size:14.5px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
.row .t .src { color:var(--ink-3); font-size:12px; margin-left:8px; }
/* Issue #34: a re-read counts as read but is told apart from a first read.
   "Opened again", not "re-read": Matter's updated_at is the only signal. */
.row .t .again { display:block; white-space:normal; font-size:10px; letter-spacing:.1em;
  margin-top:3px; }
.row .t .wbar { display:block; height:3px; border-radius:2px;
  background:var(--amber-dim); margin-top:5px; }
.row .w { font-size:12.5px; color:var(--ink-2); text-align:right; }
.row.longest .t { color:var(--amber); }
.row.longest .wbar { background:var(--amber); }
.facets { display:flex; gap:40px; flex-wrap:wrap; margin-top:8px; }
.facet .l { margin-bottom:8px; }
.chip { display:inline-block; padding:4px 10px; margin:0 6px 6px 0;
  background:var(--bg-raise); border-radius:3px; font-size:13px;
  vertical-align:baseline; }
.chip .c { color:var(--amber); font-size:.72em; margin-left:5px; }
.empty { color:var(--ink-3); font-size:13px; font-style:italic; }
.weeknav { display:flex; justify-content:space-between; margin-top:48px;
  padding-top:16px; border-top:1px solid var(--rule); }
.weeknav a { text-decoration:none; color:var(--ink-2); font-size:14px; }
.weeknav a:hover { color:var(--brand); }
.weeknav .home { color:var(--ink-3); font-family:ui-monospace,"SF Mono",Menlo,monospace;
  font-size:11px; letter-spacing:.14em; text-transform:uppercase; }
header .kicker:hover { text-decoration:underline; }
footer { margin-top:56px; border-top:1px solid var(--rule); padding-top:16px;
  display:flex; justify-content:space-between; flex-wrap:wrap; gap:8px; }
/* index */
.trend { display:flex; gap:2px; align-items:flex-end; height:110px; margin-top:24px; }
.trend a { position:relative; }
.trend .yl { position:absolute; bottom:-18px; left:50%; transform:translateX(-50%);
  font-size:9px; color:var(--ink-3); letter-spacing:0; }
.trend { margin-bottom:22px; }
.yearhead { scroll-margin-top:24px; }
.ystrip a.wb { align-self:flex-end; background:var(--amber-dim); border-radius:2px 2px 0 0; }
.ystrip a.wb.peakw { background:var(--amber); }
.ystrip a.wb:hover { background:var(--brand); outline:none; }
details.yweeks summary { cursor:pointer; padding:8px 0 14px; list-style:none;
  color:var(--ink-3); }
details.yweeks summary:hover { color:var(--brand); }
details.yweeks summary::before { content:"▸ "; }
details.yweeks[open] summary::before { content:"▾ "; }
.trend a { flex:1; background:var(--amber-dim); border-radius:2px 2px 0 0;
  min-height:2px; display:block; }
.trend a:hover { background:var(--brand); }
.trend a.latest { background:var(--amber); }
.yearhead { margin:40px 0 4px; color:var(--ink-2); font-size:22px; font-weight:200; }
.ystrip { display:flex; gap:2px; margin:8px 0 10px; height:40px; align-items:flex-end; }
.ystrip a, .ystrip span { flex:1; border-radius:1px; display:block; }
.ystrip span { height:3px; background:#231f1d; align-self:flex-end; }
.ystrip span { background:#231f1d; }
.ystrip a:hover { outline:1px solid var(--brand); }
.wrow { display:grid; grid-template-columns:170px 1fr 70px 90px; gap:12px;
  align-items:baseline; padding:9px 0; border-bottom:1px solid #2a2523;
  text-decoration:none; }
.wrow:hover { background:var(--bg-raise); }
.wrow .wk2 { color:var(--amber); font-size:14px; white-space:nowrap; }
.wrow .wk2 em { font-style:normal; color:var(--ink-3); font-size:11.5px;
  margin-left:8px; }
.wrow .topic { font-size:14px; color:var(--ink-2); overflow:hidden;
  text-overflow:ellipsis; white-space:nowrap; }
.wrow .c2,.wrow .w2 { font-size:13px; color:var(--ink-2); text-align:right; }
/* era split (index hero) */
.erabar { display:flex; gap:2px; height:26px; margin-top:10px; }
.erabar span { background:rgba(251,191,36,var(--i,1)); border-radius:2px;
  min-width:2px; position:relative; }
.erabar span:hover { background:var(--brand); }
.eralabels { display:flex; gap:32px; flex-wrap:wrap; margin-top:14px; }
.eralabels .era { display:flex; align-items:baseline; gap:8px; }
.eralabels .ei { width:9px; height:9px; border-radius:2px;
  background:rgba(251,191,36,var(--i,1)); align-self:center; }
.eralabels .ev { font-size:15px; color:var(--ink); }
.eralabels .ep { font-size:12px; color:var(--ink-3); }
/* The books bar's own breakpoint, adopted with its page row (2026-09-08).
   Two rows of links plus a wordmark do not fit a phone, and the books surface
   already settled which half goes: the sibling row hides, the page row
   tightens, and the wordmark drops its second half. Keeping the siblings here
   instead - which this site did while it had no page row - would push the
   page links onto a third line at 390px. */
@media (max-width:880px){
  .snin{gap:8px 16px; padding:9px 20px;}
  .sitelinks{display:none;}
  .pagelinks{gap:14px; font-size:10px; letter-spacing:.08em;}
  .wordmark i{display:none;} }
@media (max-width:560px){ h1{font-size:40px;} .stats{gap:24px;}
  .wrow{grid-template-columns:80px 1fr 60px;} .wrow .w2{display:none;}
  .eralabels{gap:16px;} }
"""


def render_week(meta, prev_wk=None, next_wk=None, prev_meta=None):
    week = str(meta["week"])
    year, wnum = week.split("-")
    arts = meta["articles"]
    paras, thread = split_prose(meta["prose"])
    prose_html = ""
    for i, p in enumerate(paras):
        cls = ' class="lede"' if i == 0 else ""
        prose_html += f"      <p{cls}>{link_titles(p, arts)}</p>\n"
    thread_html = ""
    if thread:
        thread_html = (f'    <div class="thread"><span class="label" '
                       f'style="color:var(--brand)">Thread of the week&nbsp;&nbsp;</span>{link_titles(thread, arts)}</div>\n')

    days = day_series(meta)
    peak = max((d["words"] for d in days), default=0)
    day_html = ""
    for d in days:
        pct = (d["words"] / peak * 100) if peak else 0
        cls = " peak" if d["words"] == peak and peak else ""
        dv = f"{d['words']/1000:.1f}k" if d["words"] else "—"
        tip = (f"{d['date'].strftime('%a %b %-d')} — {n(d['words'])} words, "
               f"{d['count']} article{'s' if d['count'] != 1 else ''}"
               if d["count"] else f"{d['date'].strftime('%a %b %-d')} — no reading")
        day_html += (f'      <div class="day{cls}" data-tip="{e(tip)}">'
                     f'<div class="dv num">{dv}</div>'
                     f'<div class="bar" style="height:{pct:.1f}%"></div>'
                     f'<div class="dl label">{d["label"]}</div></div>\n')

    max_words = max((int(a.get("words") or 0) for a in arts), default=1) or 1
    roster_html = ""
    for a in arts:
        w = int(a.get("words") or 0)
        pct = max(w / max_words * 100, 2)
        longest = " longest" if w == max_words and len(arts) > 1 else ""
        d = str(a.get("date_read") or "")[5:].replace("-", "·")
        src = f'<span class="src">{e(a["source"])}</span>' if a.get("source") else ""
        again = ""
        if a.get("reread") is True:
            try:
                # Non-breaking inside the date: on a phone the mark wraps
                # before the date, never through it.
                first = dt.date.fromisoformat(str(a.get("first_read"))[:10]).strftime(
                    "%b\u00a0%-d,\u00a0%Y")
                again = f'<span class="again label">Opened again · first read {e(first)}</span>'
            except ValueError:
                again = '<span class="again label">Opened again</span>'
        url = str(a.get("url") or "")
        # Scheme allowlist: these are third-party scraped URLs, and e()
        # escapes quotes but not a javascript: scheme. A missing URL renders
        # a non-link row, not a dead href="#" (33 real cases in 2025-W47).
        linkable = url.lower().startswith(("http://", "https://"))
        inner = (f'<span class="d num">{d}</span>'
                 f'<span class="t">{e(str(a.get("title") or "Untitled"))}{src}{again}'
                 f'<span class="wbar" style="width:{pct:.0f}%"></span></span>'
                 f'<span class="w num">{n(w)}</span>')
        if linkable:
            tag = f'<a class="row{longest}" href="{e(url)}">{inner}</a>'
        else:
            tag = f'<span class="row{longest}">{inner}</span>'
        roster_html += "      " + tag + "\n"


    def chips(pairs, empty_note):
        if not pairs:
            return f'        <span class="empty">{e(empty_note)}</span>\n'
        out = ""
        for item in pairs:
            name, count = (item["name"], item["count"]) if isinstance(item, dict) else item
            # Type scale carries the count: a x4 topic reads twice the
            # size of a x2 - size IS the datum, the xN confirms it.
            try:
                size = max(11, min(13 + (int(count) - 2) * 3, 24))
            except (TypeError, ValueError):
                size = 13
            out += (f'        <span class="chip" style="font-size:{size}px">{e(str(name))}'
                    f'<span class="c num">×{e(str(count))}</span></span>\n')
        return out

    distinct_sources, repeat_sources = week_sources(meta)
    longest_words = max((int(a.get("words") or 0) for a in arts), default=0)
    longest_title = ""
    for a in arts:
        if int(a.get("words") or 0) == longest_words:
            longest_title = str(a.get("title") or "")[:34]
            break

    def delta(key):
        # vs the previous GENERATED week (corpus-adjacent, not calendar-
        # adjacent): a small motion line under the headline numeral.
        if not prev_meta:
            return ""
        try:
            cur, prev = float(meta[key]), float(prev_meta[key])
        except (KeyError, TypeError, ValueError):
            return ""
        diff = cur - prev
        if diff == 0:
            return '<div class="delta">= ' + e(str(prev_meta["week"])) + "</div>"
        arrow = "\u25b2" if diff > 0 else "\u25bc"
        val = f"{abs(diff):,.1f}" if key == "reading_time_hours" else f"{abs(diff):,.0f}"
        return ('<div class="delta">' + arrow + " <b>" + val + "</b> vs "
                + e(str(prev_meta["week"])) + "</div>")

    left = f'<a href="../{prev_wk}/">← {prev_wk}</a>' if prev_wk else "<span></span>"
    right = f'<a href="../{next_wk}/">{next_wk} →</a>' if next_wk else "<span></span>"
    precision = str(meta.get("date_precision") or "")
    try:
        proxy_n = int(meta.get("proxy_dated_articles") or 0)
    except (TypeError, ValueError):
        proxy_n = 0
    if precision == "publication-proxy":
        provenance = ('\n    <div class="provenance label">Dates approximate - '
                      'this pre-tracking-era week is dated by publication or save, not by reading</div>')
    elif precision == "mixed" and proxy_n:
        provenance = (f'\n    <div class="provenance label">{e(str(proxy_n))} of the '
                      f'articles carry approximate dates (saved or published, not read)</div>')
    else:
        provenance = ""
    # The synthesis's own words when its data did not cover the whole week
    # (stale sync or index, unmatched re-reads), issue #34.
    if meta.get("data_note"):
        provenance += f'\n    <div class="provenance label">{e(str(meta["data_note"]))}</div>'

    # The index this page belongs to, not the root. `../../` was the weeks
    # index until the cover took the root on 2026-09-08; both links here name
    # the index in their own text and have to land on it.
    index_href = htmlkit.weeks_index_href(2)
    nav = ('  <div class="weeknav">' + left
           + f'<a class="home" href="{e(index_href)}">All weeks</a>'
           + right + '</div>\n')

    body = f"""  <header>
    <a class="label kicker" href="{e(index_href)}">{e(SITE_TITLE)}</a>
    <h1>{e(year)} <span class="wk">· {e(wnum)}</span></h1>
    <div class="daterange num">{e(fmt_range(meta))}</div>{provenance}
  </header>

  <div class="stats">
    <div class="stat"><div class="v num">{n(meta["article_count"])}</div><div class="l label">Articles read</div>{delta("article_count")}</div>
    <div class="stat"><div class="v num">{n(meta["total_words"])}</div><div class="l label">Words</div>{delta("total_words")}</div>
    <div class="stat time"><div class="v num">{e(str(meta["reading_time_hours"]))}<em> hrs</em></div><div class="l label">Reading time</div>{delta("reading_time_hours")}</div>
    <div class="stat"><div class="v num">{n(longest_words)}</div><div class="l label">Longest read · words</div><div class="delta">{e(longest_title)}</div></div>
    <div class="stat"><div class="v num">{distinct_sources}</div><div class="l label">Sources</div></div>
  </div>

  <section>
    <div class="prose">
{prose_html}    </div>
{thread_html}  </section>

  <section>
    <div class="label viz-title">When the reading happened · words per day</div>
    <div class="days">
{day_html}    </div>
  </section>

  <section>
    <div class="label viz-title">The {len(arts)} article{"s" if len(arts) != 1 else ""} · scaled by length</div>
    <div class="roster">
{roster_html}    </div>
  </section>

  <section>
    <div class="facets">
      <div class="facet">
        <div class="l label">Recurring topics</div>
{chips(meta.get("top_topics") or [], "none this week")}      </div>
      <div class="facet">
        <div class="l label">Recurring sources</div>
{chips([{"name": h, "count": c} for h, c in repeat_sources], "none — every source once")}      </div>
      <div class="facet">
        <div class="l label">Recurring people</div>
{chips(meta.get("top_people") or [], "none this week")}      </div>
    </div>
  </section>

{nav}  <footer>
    <span class="label">Synthesized by {e(str(meta.get("model") or "local model"))} · on-device</span>
    <span class="label num">Generated {e(str(meta.get("generated") or ""))} · {e(DOMAIN)}</span>
  </footer>"""
    return page(f"{week} — {SITE_TITLE}", body, depth=2, under="weeks")


def render_hero(corpus_data):
    """The all-time stat row and the era split, both from the Parquet index.

    Two things this must not do. It must not present the archive's totals as if
    the weekly syntheses below added up to them - the weeks are a view of the
    same index, not its sum, and Phase 4's backfill moves that relationship
    week by week. And it must not print "16,346 articles" as though they were
    all tracked reading: roughly two thirds of this archive predates any
    read-it-later service and arrived as files whose dates came out of a
    filename. The era split is the footnote, drawn rather than written.
    """
    rows = corpus_data.rows
    st = corpus_mod.stats(rows)
    eras = corpus_mod.era_split(rows)
    years = [int(y) for y in corpus_data.years]
    span = f"{years[0]}–{years[-1]}" if years else ""

    bar, labels = "", ""
    # Oldest era darkest through newest brightest: the ramp encodes the
    # ordering, so the segments never rely on hue to be told apart, and each
    # one is named in text directly beneath it. Generated from the number of
    # eras present rather than a fixed list of three - the real index carries a
    # fourth ("Unattributed", 1 row), and clamping to the last step handed it
    # and Matter the same shade, which is the one thing the ramp must not do.
    ramp = max(len(eras) - 1, 1)
    for i, era in enumerate(eras):
        shade = round(0.30 + (1.0 - 0.30) * (i / ramp), 3)
        unit = "article" if era["articles"] == 1 else "articles"
        tip = (f"{era['label']} — {n(era['articles'])} {unit}, "
               f"{era['share']:.1f}% of the archive")
        bar += (f'      <span style="width:{era["share"]:.2f}%;--i:{shade}" '
                f'data-tip="{e(tip)}"></span>\n')
        labels += (f'      <div class="era"><span class="ei" style="--i:{shade}"></span>'
                   f'<span class="el label">{e(era["label"])}</span>'
                   f'<span class="ev num">{n(era["articles"])}</span>'
                   f'<span class="ep num">{era["share"]:.1f}%</span></div>\n')

    return f"""  <div class="stats">
    <div class="stat"><div class="v num">{n(st["articles"])}</div><div class="l label">Articles</div><div class="delta">{e(span)}</div></div>
    <div class="stat"><div class="v num">{st["words"]/1e6:,.1f}<em>M</em></div><div class="l label">Words read</div><div class="delta">{n(st["words"])}</div></div>
    <div class="stat time"><div class="v num">{st["hours"]:,.0f}<em> hrs</em></div><div class="l label">Reading time</div><div class="delta">at 238 words a minute</div></div>
    <div class="stat"><div class="v num">{n(st["median_words"])}</div><div class="l label">Median length · words</div></div>
  </div>

  <section>
    <div class="label viz-title">Three ways of saving · how the archive was made</div>
    <div class="erabar">
{bar}    </div>
    <div class="eralabels">
{labels}    </div>
  </section>
"""


def render_index(weeks, year_pages=(), facets=False, excluded=0,
                 corpus_data=None, facet_names=(), depth=0, canonical="", stale=None):
    """The weeks index - the page that was the whole site until 2026-09-08.

    It moved from `/` to `/weeks/` when the cover took the root, and `depth`
    is the entire difference between the two renderings: every internal href
    gains one `../`, the stylesheet link gains one, and the page row marks
    WEEKS from a directory further down. Nothing else about the page changes,
    which is a claim `test_site_cover.py` holds against a build of the
    generator as it stood before the move.
    """
    root = "../" * depth
    total_articles = sum(int(m["article_count"]) for m in weeks)
    total_words = sum(int(m["total_words"]) for m in weeks)
    total_hours = round(sum(float(m["reading_time_hours"]) for m in weeks), 1)
    first, last = weeks[0], weeks[-1]

    peak = max(int(m["total_words"]) for m in weeks) or 1

    # Words per YEAR - the chart doubles as the page's year navigation
    # (anchor jumps). 854 weekly bars at this width were sub-pixel; weekly
    # granularity now lives inside each year's own strip.
    ystats = {}
    for m in weeks:
        y = str(m["week"]).split("-")[0]
        st = ystats.setdefault(y, {"words": 0, "articles": 0, "weeks": 0})
        st["words"] += int(m["total_words"])
        st["articles"] += int(m["article_count"])
        st["weeks"] += 1
    ypeak = max(st["words"] for st in ystats.values()) or 1
    trend = ""
    for y in sorted(ystats):
        st = ystats[y]
        pct = max((st["words"] / ypeak) ** 0.5 * 100, 4)
        cls = ' class="latest"' if y == max(ystats) else ""
        tip = (f"{y} — {n(st['words'])} words, {n(st['articles'])} articles, "
               f"{st['weeks']} weeks")
        trend += (f'    <a href="#y{e(y)}" data-tip="{e(tip)}"{cls} '
                  f'style="height:{pct:.1f}%"><span class="yl num">{e(y[2:])}</span></a>\n')

    by_week = {str(m["week"]): m for m in weeks}
    max_words = peak

    def year_strip(year):
        """52/53 cells, one per ISO week of the year - the calendar itself as
        a chart. Present weeks are amber scaled by words and link through;
        absent weeks are faint stubs. GitHub-contribution grammar, one row."""
        try:
            n_weeks = dt.date(int(year), 12, 28).isocalendar()[1]
        except ValueError:
            n_weeks = 52
        year_weeks = [by_week[f"{year}-W{i:02d}"] for i in range(1, n_weeks + 1)
                      if f"{year}-W{i:02d}" in by_week]
        wpeak = max((int(m2["total_words"]) for m2 in year_weeks), default=1) or 1
        cells = ""
        for i in range(1, n_weeks + 1):
            wk = f"{year}-W{i:02d}"
            m2 = by_week.get(wk)
            if m2 is None:
                cells += "      <span></span>\n"
            else:
                # Height carries words-per-week within the year; the top
                # chart carries the cross-year comparison.
                hp = max((int(m2["total_words"]) / wpeak) ** 0.5 * 100, 8)
                peak_cls = " peakw" if int(m2["total_words"]) == wpeak else ""
                tip = f"{wk} — {n(m2['total_words'])} words"
                cells += (f'      <a class="wb{peak_cls}" href="{root}weeks/{wk}/" data-tip="{e(tip)}" '
                          f'style="height:{hp:.0f}%"></a>\n')
        return f'  <div class="ystrip">\n{cells}  </div>\n'

    # The two most recent years stay expanded; older years keep their head
    # and weekly chart always visible (the data is never hidden) with the
    # week ROWS behind a native <details> - 854 rows was unreadable scroll.
    open_years = set(sorted(ystats, reverse=True)[:2])
    year_row_counts = {}
    for m in weeks:
        y = str(m["week"]).split("-")[0]
        year_row_counts[y] = year_row_counts.get(y, 0) + 1

    rows = ""
    year_seen = None
    open_details = False
    for m in reversed(weeks):
        w = str(m["week"])
        year = w.split("-")[0]
        if year != year_seen:
            if open_details:
                rows += "  </details>\n"
                open_details = False
            # The year head is the doorway to the rollup page - but only when
            # that page exists (no index parquet = weeks-only build).
            head = (f'<a href="{root}years/{e(year)}/">{e(year)}</a>'
                    if year in year_pages else e(year))
            rows += f'  <div class="yearhead num" id="y{e(year)}">{head}</div>\n'
            rows += year_strip(year)
            if year not in open_years:
                rows += (f'  <details class="yweeks"><summary class="label">'
                         f'{year_row_counts[year]} weeks</summary>\n')
                open_details = True
            year_seen = year
        topics = m.get("top_topics") or []
        if topics and isinstance(topics[0], dict):
            top = topics[0].get("name", "")
        elif topics and isinstance(topics[0], (list, tuple)):
            top = topics[0][0]
        else:
            top = str(topics[0]) if topics else ""
        ws = dt.date.fromisoformat(str(m["week_start"]))
        we = dt.date.fromisoformat(str(m["week_end"]))
        span = f"{ws.strftime('%b')} {ws.day}–{we.day}" if ws.month == we.month \
            else f"{ws.strftime('%b')} {ws.day}–{we.strftime('%b')} {we.day}"
        # The row's background IS the words bar - sqrt-scaled amber wash.
        pct = (int(m["total_words"]) / max_words) ** 0.5 * 100
        bg = (f'style="background:linear-gradient(90deg,rgba(251,191,36,.08) '
              f'{pct:.1f}%,transparent {pct:.1f}%)"')
        rows += (f'  <a class="wrow" href="{root}weeks/{w}/" {bg}>'
                 f'<span class="wk2 num">{w.split("-")[1]}<em>{e(span)}</em></span>'
                 f'<span class="topic">{e(str(top))}</span>'
                 f'<span class="c2 num">{n(m["article_count"])} art</span>'
                 f'<span class="w2 num">{n(m["total_words"])} w</span></a>\n')
    if open_details:
        rows += "  </details>\n"

    facet_nav = ""
    if facets:
        years_html = "".join(
            f'<a href="{root}years/{e(y)}/">{e(y)}</a>' for y in sorted(year_pages))
        # Built from the facets that ACTUALLY exist rather than hardcoded, so
        # a page can never ship unreachable again. /concepts/ and /together/
        # did exactly that: rendered, deployed, and linked from nowhere on the
        # site — a closed loop with no entrance.
        # Iterate over what is ON DISK and look up a label, rather than over a
        # label list filtered by disk. The direction matters: filtering a
        # hardcoded list guards against linking to a page that does not exist,
        # which was never the failure. The failure was a page that exists and
        # is linked from nowhere — and a list-first loop cannot see that, so a
        # new facet would ship unreachable exactly as /concepts/ did.
        FACET_LABELS = {"trends": "Trends", "orgs": "Organizations",
                        "people": "People", "locations": "Places",
                        "concepts": "Concepts",
                        "together": "What travels together",
                        "articles": "Every article",
                        "unread": "What I meant to read"}
        FACET_ORDER = list(FACET_LABELS)
        facet_links = "".join(
            f'<a href="{root}{e(name)}/">{e(FACET_LABELS.get(name, name.title()))}</a>'
            for name in sorted(facet_names,
                               key=lambda x: (FACET_ORDER.index(x)
                                              if x in FACET_ORDER else len(FACET_ORDER), x)))
        facet_nav = f"""
  <section>
    <div class="label viz-title">Beyond the week</div>
    <div class="yearheads">{facet_links}</div>
    <div class="label viz-title" style="margin-top:22px">Year rollups</div>
    <div class="yearheads">{years_html}</div>
  </section>
"""

    if corpus_data is not None and len(corpus_data):
        hero = render_hero(corpus_data)
        # The weeks are a VIEW of the index above, not a second measurement of
        # it. Printing the week-sum totals next to the archive totals was worse
        # than useless: as of the Phase 4 backfill they are the same numbers
        # (16,346 articles, 17,259,758 words), so the row read as a redundant
        # echo. What a reader actually cannot tell from the hero is COVERAGE -
        # how much of the archive has been written about - so that is what this
        # line reports, and it is measured rather than assumed, because a
        # partial backfill makes the two diverge again.
        archive_articles = corpus_mod.stats(corpus_data.rows)["articles"]
        if total_articles >= archive_articles:
            covered = (f"Every one of these articles sits in one of the "
                       f"{n(len(weeks))} weekly syntheses below")
        else:
            covered = (f"{n(len(weeks))} weekly syntheses below cover "
                       f"{n(total_articles)} of these {n(archive_articles)} articles")
        weeks_line = (f'  <div class="provenance label" style="margin-top:26px">'
                      f'{e(covered)}</div>\n')
    else:
        hero = f"""  <div class="stats">
    <div class="stat"><div class="v num">{n(len(weeks))}</div><div class="l label">Weeks</div></div>
    <div class="stat"><div class="v num">{n(total_articles)}</div><div class="l label">Articles</div></div>
    <div class="stat"><div class="v num">{n(total_words)}</div><div class="l label">Words read</div></div>
    <div class="stat time"><div class="v num">{total_hours:,.1f}<em> hrs</em></div><div class="l label">Reading time</div></div>
  </div>
"""
        weeks_line = ""

    # Only where this page prints the index's totals: with no corpus hero the
    # page holds nothing from the index for the note to qualify.
    note = htmlkit.stale_note(stale) if corpus_data is not None and len(corpus_data) else ""

    body = f"""  <header>
    <span class="label kicker">{e(DOMAIN)}</span>
    <h1>{e(SITE_TITLE)}</h1>
    <div class="daterange">Weekly syntheses of one reader's article diet, {first["week"]} — {last["week"]}, written by a local model from the reading archive.</div>
{note}  </header>

{hero}{weeks_line}
  <section>
    <div class="label viz-title">Words per year · {first["week"]} → {last["week"]} · click to jump</div>
    <div class="trend">
{trend}    </div>
  </section>

{facet_nav}
  <section>
{rows}  </section>

  <footer>
    <span class="label">Synthesized on-device · qwen · one page per ISO week{f" · {excluded} pre-{SITE_EPOCH_WEEK[:4]} publication-dated weeks excluded" if excluded else ""}</span>
    <span class="label num">Generated {dt.date.today().isoformat()}</span>
  </footer>"""
    return page(SITE_TITLE, body, depth=depth, here="weeks", canonical=canonical)


def render_years_index(corpus_data, weeks, year_pages):
    """A directory of the year rollups, at /years/.

    It exists because the page row Adam specified names YEARS, and until now
    the year pages had no door of their own - they were reachable only from the
    year heads on the weeks index. A row item that 404s on every page of the
    site is worse than one more page, and this is the smallest page that makes
    it honest: the same rows the weeks index draws, one per year, in the same
    idiom, with no new stylesheet rules.
    """
    weeks_per_year = {}
    for m in weeks:
        y = str(m["week"]).split("-")[0]
        weeks_per_year[y] = weeks_per_year.get(y, 0) + 1
    years = sorted((str(y) for y in year_pages), reverse=True)

    stats_by_year = {}
    for y in years:
        rows = corpus_data.year(int(y))
        st = corpus_mod.stats(rows)
        stats_by_year[y] = st
    peak = max((st["words"] for st in stats_by_year.values()), default=1) or 1

    body_rows = ""
    for y in years:
        st = stats_by_year[y]
        wk = weeks_per_year.get(y, 0)
        pct = (st["words"] / peak) ** 0.5 * 100
        bg = (f'style="background:linear-gradient(90deg,rgba(251,191,36,.08) '
              f'{pct:.1f}%,transparent {pct:.1f}%)"')
        body_rows += (f'  <a class="wrow" href="{e(y)}/" {bg}>'
                      f'<span class="wk2 num">{e(y)}</span>'
                      f'<span class="topic">{wk} '
                      f'{"week" if wk == 1 else "weeks"} written</span>'
                      f'<span class="c2 num">{n(st["articles"])} art</span>'
                      f'<span class="w2 num">{n(st["words"])} w</span></a>\n')

    total = corpus_mod.stats(corpus_data.rows)
    # The footer names the weeks index in its own text, so it resolves through
    # the same helper the other twenty-two chrome anchors use. It was the last
    # hardcoded hop on the site, and it broke in exactly the shape the helper
    # exists for: with no cover, /years/ still ships and /weeks/ does not.
    index_href = htmlkit.weeks_index_href(1)
    index_label = "/weeks/" if index_href.endswith("weeks/") else "the home page"
    body = f"""  <header>
    <span class="label kicker">{e(DOMAIN)}</span>
    <h1>Year rollups</h1>
    <div class="daterange">One page per year of the archive: what was read, how long it
    ran, and which subjects and sources carried it.</div>
  </header>

  <div class="stats">
    <div class="stat"><div class="v num">{n(len(years))}</div><div class="l label">Years</div></div>
    <div class="stat"><div class="v num">{n(total["articles"])}</div><div class="l label">Articles</div></div>
    <div class="stat"><div class="v num">{total["words"]/1e6:,.1f}<em>M</em></div><div class="l label">Words read</div></div>
  </div>

  <section>
{body_rows}  </section>

  <footer>
    <span class="label">Newest first · the weekly syntheses are at <a href="{e(index_href)}">{e(index_label)}</a></span>
    <span class="label num">Generated {dt.date.today().isoformat()}</span>
  </footer>"""
    return page(f"Year rollups — {SITE_TITLE}", body, depth=1, here="years")


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

MARKER = ".reading-site"


def page_row(built, weeks_at_root=False):
    """The sticky bar's page row, narrowed to the pages this build wrote.

    `built` is the set of PAGE_ROW keys other than "weeks" that will exist -
    the weeks index is written on every build, at `/weeks/` when there is a
    cover to take the root and at `/` when there is not.

    Narrowing rather than hardcoding, for the reason the index's facet nav was
    rewritten to iterate over disk: on a build where the deep-dive leg failed
    or the taxonomy gate closed, a fixed row would put a 404 in the chrome of
    every page on the site. check_page_row_targets() holds this to the disk
    before the build is allowed to swap.
    """
    rows = []
    for key, label, target in htmlkit.PAGE_ROW:
        if key == "weeks":
            rows.append((key, label, "" if weeks_at_root else target))
        elif key in built:
            rows.append((key, label, target))
    return rows


def check_page_row_targets(root, rows):
    """Every row target resolves to a page on disk. Raises if one does not.

    The row is chrome on every page, so a target that was predicted and then
    not written is not one broken link, it is one broken link per page. This
    runs before the swap, where a failure costs a build and keeps the last good
    site, rather than after it, where it would cost the site.
    """
    missing = [target or "/" for _, _, target in rows
               if not (root / target / "index.html").exists()]
    if missing:
        raise SystemExit(
            f"Refusing to publish a broken page row: {', '.join(missing)} "
            f"{'is' if len(missing) == 1 else 'are'} named in the sticky bar "
            f"but {'was' if len(missing) == 1 else 'were'} not built.")


def load_corpus_or_none(index_path):
    """The Parquet index, or None with a loud note on stderr.

    The deep-dive pages are the only thing that needs it. A missing or
    unreadable index degrades to a weeks-only site rather than to no site -
    the same fail-open posture load_weeks() takes with a bad week file.
    """
    if index_path is None:
        return None
    path = Path(index_path)
    if not path.exists():
        print(f"no index at {path}: skipping year/orgs/article pages", file=sys.stderr)
        return None
    try:
        import corpus
        return corpus.load_corpus(path)
    except Exception as err:
        print(f"could not read {path} ({err}): skipping year/orgs/article pages",
              file=sys.stderr)
        return None


def concepts_gate(corpus_data):
    """Whether /concepts/ and /together/ may be built, decided before anything
    is rendered.

    Split out of render_deep_dives on 2026-09-08 for one reason: the sticky
    bar's page row names SUBJECTS, and a row item pointing at a page the gate
    declined to build would be a 404 in the chrome of every page on the site.
    The row therefore has to be settled before the first page is written, and
    this is the only question whose answer is not already known by then.

    The verdict is computed here rather than assumed, so the build says why on
    every run and would start building the page by itself if a normalization
    pass ever moved the number.

    THREE conditions, not one. `rankable` alone is not enough: on an index with
    no canonical column the verdict falls back to the raw `concepts` field,
    which on a small corpus trivially clears the bar - and the render path then
    dies on KeyError('canonical_entries'), taking every other deep-dive page
    down with it. The column's presence is the real precondition; the bar is
    the quality check on top of it.

    Returns (open, tax_doc): whether to build the pair, and the taxonomy the
    concepts page renders from.
    """
    report, rankable, bar = deepdives.concepts_verdict(corpus_data)
    print(f"concepts: top-{report['head_k']} coverage {report['head_coverage']:.1f}% "
          f"vs {bar:.0f}% bar, {report['vocabulary']:,} strings, "
          f"{report['singleton_share']:.1f}% singletons -> "
          f"{'RANKABLE' if rankable else 'not rankable, no /concepts/ page'}")
    joined = deepdives.CANONICAL_COLUMN in corpus_data.rows.columns
    tax_doc = vocabulary.load_taxonomy(TAXONOMY_PATH) if joined else None
    if not joined:
        print("  index has no taxonomy join -> /concepts/ and /together/ not built")
    elif not tax_doc:
        print("  no taxonomy readable -> /concepts/ and /together/ not built")
    return bool(joined and rankable and tax_doc), tax_doc


def render_deep_dives(tmp, weeks, corpus_data, gate):
    """Year rollups, the facets, and the article payload + shell.

    Returns the set of years that got a page, so the index can link its year
    heads only where a page exists. `gate` is concepts_gate()'s verdict,
    decided by the caller before the page row was installed.
    """
    weeks_by_year = {}
    for m in weeks:
        weeks_by_year.setdefault(str(m["week"]).split("-")[0], []).append(m)

    years = [str(y) for y in corpus_data.years]
    (tmp / "years").mkdir()
    for i, y in enumerate(years):
        d = tmp / "years" / y
        d.mkdir()
        (d / "index.html").write_text(
            deepdives.render_year(
                corpus_data, y, weeks_in_year=weeks_by_year.get(y, []),
                prev_year=years[i - 1] if i > 0 else None,
                next_year=years[i + 1] if i < len(years) - 1 else None,
                site_title=SITE_TITLE, domain=DOMAIN),
            encoding="utf-8")

    (tmp / "orgs").mkdir()
    (tmp / "orgs" / "index.html").write_text(
        deepdives.render_orgs(corpus_data, site_title=SITE_TITLE, domain=DOMAIN),
        encoding="utf-8")

    (tmp / "locations").mkdir()
    (tmp / "locations" / "index.html").write_text(
        deepdives.render_locations(corpus_data, site_title=SITE_TITLE, domain=DOMAIN),
        encoding="utf-8")

    (tmp / "people").mkdir()
    (tmp / "people" / "index.html").write_text(
        deepdives.render_people(corpus_data, site_title=SITE_TITLE, domain=DOMAIN),
        encoding="utf-8")

    # /concepts/ and /together/ exist only while concepts_gate() says they may.
    # The gate is a safety net against a broken join, not a formality: if the
    # taxonomy stops being applied, these pages stop being built rather than
    # rendering an empty vocabulary.
    gate_open, tax_doc = gate
    if gate_open:
        # Tallied ONCE and handed to both pages. Each computing its own cost
        # 0.36s of the 15.8s build for an identical result.
        tallied = vocabulary.tally(corpus_data.rows)
        (tmp / "concepts").mkdir()
        (tmp / "concepts" / "index.html").write_text(
            vocabulary.render_concepts(corpus_data, tax_doc, tallied=tallied,
                                       site_title=SITE_TITLE, domain=DOMAIN),
            encoding="utf-8")
        (tmp / "together").mkdir()
        (tmp / "together" / "index.html").write_text(
            vocabulary.render_together(corpus_data, tallied=tallied,
                                       site_title=SITE_TITLE, domain=DOMAIN),
            encoding="utf-8")
        print(f"  built /concepts/ and /together/ from taxonomy "
              f"v{tax_doc.get('version')} ({len(tax_doc.get('entries') or [])} entries)")

    (tmp / "trends").mkdir()
    (tmp / "trends" / "index.html").write_text(
        trends.render_trends(corpus_data, site_title=SITE_TITLE, domain=DOMAIN),
        encoding="utf-8")

    # Payload first: the size cap raises, and it must raise before the swap.
    (tmp / "articles.json").write_bytes(deepdives.payload_json(corpus_data))
    (tmp / "articles").mkdir()
    (tmp / "articles" / "index.html").write_text(
        deepdives.render_articles_page(corpus_data, site_title=SITE_TITLE,
                                       domain=DOMAIN),
        encoding="utf-8")
    return set(years)


def prepare_unread(unread_paths, index_path):
    """The unread pages' data, proven renderable, or None. Decided BEFORE the row.

    Since 2026-09-24 the unread pages are the seventh item of the sticky page
    row (Adam's call), and the row is chrome on every page, so whether /unread/
    exists has to be settled before the first page is written - the same
    discipline concepts_gate() follows. Settling it means more than loading the
    data: the three pages are rendered once into a throwaway directory, so a
    renderer that would fail on tonight's data fails HERE, while dropping the
    row item is still free, and not after every other page already names it.

    Its own failure domain, like the deep dives: the enriched corpus and the
    Matter ledger are files the rest of the site never touches, and a malformed
    line in either must cost these three pages, not the night's build.
    """
    if not unread_paths:
        return None
    try:
        data = unread_mod.load(index_path=index_path, **unread_paths)
        if data is None:
            print(f"no enriched unread corpus at {unread_paths.get('enriched')}: "
                  f"skipping /unread/")
            return None
        with tempfile.TemporaryDirectory() as scratch:
            unread_mod.write_pages(scratch, data, domain=DOMAIN)
        return data
    except Exception as err:
        print(f"unread pages failed ({err!r}): skipping /unread/", file=sys.stderr)
        return None


def generate(synthesis_dir, out_dir, index_path=None, unread_paths=None):
    """Render into a temp dir and swap only on success: a failed build must
    never leave the deploy dir empty (review blocker 1), and --out must never
    delete a directory this generator did not create (review blocker 2)."""
    weeks = load_weeks(synthesis_dir)
    pre_epoch = [m for m in weeks if str(m["week"]) < SITE_EPOCH_WEEK]
    if pre_epoch:
        print(f"Excluding {len(pre_epoch)} pre-{SITE_EPOCH_WEEK} straggler weeks "
              f"(publication-proxy dates, not reading history).")
        weeks = [m for m in weeks if str(m["week"]) >= SITE_EPOCH_WEEK]
    if not weeks:
        raise SystemExit(f"No synthesis files found in {synthesis_dir}")
    # resolve() so a symlinked --out swaps at the real path instead of
    # rendering fully and then dying mute on rmtree(symlink) (round-2 minor B).
    out = Path(out_dir).resolve()
    if out.exists() and any(out.iterdir()) and not (out / MARKER).exists():
        raise SystemExit(
            f"Refusing to overwrite {out}: it is not empty and was not "
            f"generated by this script (no {MARKER} marker). Pick another --out.")

    tmp = out.parent / (out.name + ".building")
    # Same guard as --out: the sibling temp path must never consume a foreign
    # directory either (round-2 minor A - blocker 2's hole at a sibling path).
    if tmp.exists() and any(tmp.iterdir()) and not (tmp / MARKER).exists():
        raise SystemExit(
            f"Refusing to clear {tmp}: it is not empty and was not "
            f"generated by this script (no {MARKER} marker).")
    if tmp.exists():
        shutil.rmtree(tmp)
    restore_row = None
    try:
        (tmp / "weeks").mkdir(parents=True)
        (tmp / MARKER).write_text("generated by site/generate.py\n")
        (tmp / "style.css").write_text(
            STYLE + cover.COVER_STYLE + deepdives.EXTRA_STYLE
            + trends.TRENDS_STYLE + vocabulary.VOCAB_STYLE
            + unread_mod.UNREAD_STYLE, encoding="utf-8")
        corpus_data = load_corpus_or_none(index_path)
        # Whether the nightly's last index rebuild failed (issue #32). The site
        # still builds from the last good index - that is the point of keeping
        # it - but the home page then says how old it is instead of printing
        # the numbers "as of" today.
        stale = index_status.staleness(index_path) if corpus_data is not None else None
        if stale is not None:
            print(f"index is stale: last rebuilt {stale.as_dict()['last_rebuilt']}, "
                  f"failing since {stale.as_dict()['failing_since']} "
                  f"({stale.reason}); the home page says so")
        # Before any row is installed: /unread/ is a row item now.
        unread_data = prepare_unread(unread_paths, index_path)
        unread_keys = {"unread"} if unread_data else set()
        year_pages = set()
        if corpus_data is not None and len(corpus_data):
            try:
                # The gate first, then the row, then the pages. The row is
                # chrome on EVERY page, so what it names has to be settled
                # before the first page is written - and /concepts/ is the one
                # destination whose existence is not already known here.
                gate = concepts_gate(corpus_data)
                built = {"years", "orgs", "articles"} | unread_keys
                if gate[0]:
                    built.add("concepts")
                if cover.can_render(corpus_data):
                    built.add("cover")
                restore_row = htmlkit.set_page_row(
                    page_row(built, weeks_at_root="cover" not in built))
                year_pages = render_deep_dives(tmp, weeks, corpus_data, gate)
            except SystemExit:
                raise  # the payload cap is a deliberate abort, not drift
            except Exception as err:
                # Schema drift in the index (a renamed column, a numeric
                # column arriving as strings) must not cost the week pages,
                # which do not read the index at all. Fail this leg only.
                print(f"deep-dive pages failed ({err!r}): rendering weeks only",
                      file=sys.stderr)
                year_pages = set()
                # Every facet the deep-dive leg can write must be listed, or a
                # build that "rendered weeks only" still deploys a survivor with
                # broken outbound links — /concepts/ did, pointing at a
                # /together/ that was never written.
                for stale in ("years", "orgs", "people", "locations", "trends",
                              "articles", "articles.json", "concepts", "together"):
                    p = tmp / stale
                    if p.is_dir():
                        shutil.rmtree(p, ignore_errors=True)
                    elif p.exists():
                        p.unlink()

        # A cover only when the deep-dive leg SUCCEEDED. It is drawn entirely
        # from the index, so a corpus that blew up mid-render must not still be
        # feeding it - and with no cover there is no root page for the weeks
        # index to move out of, so the site falls back to exactly the shape it
        # had before 2026-09-08: the index at `/`, its weeks below it.
        # Three shapes, not two. With a cover, it takes the root and the weeks
        # index moves to /weeks/. Without one but with the deep-dive pages, the
        # site keeps the shape it had before 2026-09-08 and the row still names
        # the facets that were built. With neither, the row is the weeks index
        # alone. The row predicted before the leg ran already covers the first
        # two shapes; only a FAILED leg needs a new one, and by then nothing
        # the old row named is on disk.
        covered = bool(year_pages) and cover.can_render(corpus_data)
        if not year_pages:
            previous = htmlkit.set_page_row(page_row(unread_keys, weeks_at_root=True))
            restore_row = previous if restore_row is None else restore_row
        # After the row is final, so the unread pages carry the same row as
        # every other page on the site whichever shape the build took. The data
        # already rendered once in prepare_unread(); a failure here is a disk
        # fault, and check_page_row_targets() then refuses the build rather
        # than ship a row item that goes nowhere.
        if unread_data is not None:
            unread_mod.write_pages(tmp, unread_data, domain=DOMAIN)
        # The names of the facet dirs actually on disk. `year_pages` only says
        # the leg ran; the nav has to know WHICH pages exist or it links to
        # 404s (or, as /concepts/ did, silently omits a page that shipped with
        # no entrance anywhere on the site).
        facet_names = [d.name for d in sorted(tmp.iterdir())
                       if d.is_dir() and (d / "index.html").exists()]
        index_html = render_index(
            weeks, year_pages=year_pages, facets=bool(year_pages),
            excluded=len(pre_epoch), facet_names=facet_names,
            corpus_data=corpus_data if year_pages else None,
            depth=1 if covered else 0,
            canonical=f"https://{DOMAIN}/weeks/" if covered else "",
            # The note goes on the home page only, as the mockup proposes:
            # this page is the home page exactly when there is no cover.
            stale=None if covered else stale)
        if year_pages:
            (tmp / "years" / "index.html").write_text(
                render_years_index(corpus_data, weeks, year_pages),
                encoding="utf-8")
        if covered:
            (tmp / "weeks" / "index.html").write_text(index_html, encoding="utf-8")
            (tmp / "index.html").write_text(
                cover.render_cover(
                    corpus_data, weeks,
                    deep_dives={"years": len(year_pages),
                                "facets": len(facet_names),
                                "total": len(year_pages) + len(facet_names)},
                    site_title=SITE_TITLE, domain=DOMAIN, stale=stale),
                encoding="utf-8")
        else:
            (tmp / "index.html").write_text(index_html, encoding="utf-8")
        for i, m in enumerate(weeks):
            w = str(m["week"])
            prev_wk = str(weeks[i - 1]["week"]) if i > 0 else None
            next_wk = str(weeks[i + 1]["week"]) if i < len(weeks) - 1 else None
            d = tmp / "weeks" / w
            d.mkdir()
            prev_meta = weeks[i - 1] if i > 0 else None
            (d / "index.html").write_text(
                render_week(m, prev_wk, next_wk, prev_meta), encoding="utf-8")

        check_page_row_targets(tmp, htmlkit._page_row)

        # Retire the old site by RENAME, not rmtree-then-replace. A kill
        # during an rmtree leaves _site half-deleted, and a half-deleted site
        # can still carry index.html + the marker - which is exactly what the
        # nightly's deploy guard inspects before publishing. Renaming means
        # _site is only ever the old site, briefly absent, or the new one:
        # never partial. (It survived rmtree only by accident of APFS
        # unlinking index.html first - an invariant nobody chose.)
        retired = out.parent / (out.name + ".retiring")
        if retired.exists():
            shutil.rmtree(retired, ignore_errors=True)
        if out.exists():
            os.replace(out, retired)
        os.replace(tmp, out)
        shutil.rmtree(retired, ignore_errors=True)
    finally:
        # A failed swap must not strand a full rendered site on disk.
        if tmp.exists():
            shutil.rmtree(tmp, ignore_errors=True)
        # The page row is module state on htmlkit, installed for the duration
        # of one build. Restoring it here means a build cannot leak its row
        # into the next one, or into a renderer called on its own.
        if restore_row is not None:
            htmlkit.set_page_row(restore_row)
    return len(weeks)


def main(argv=None):
    # `argv` so the entry point itself is testable. The nightly leg runs this
    # script rather than calling generate(), so which build shape the flags
    # dispatch to is a claim only a test that goes through here can make.
    ap = argparse.ArgumentParser()
    default_dir = None
    vault = os.environ.get("INSTAPAPER_VAULT_PATH")
    if vault:
        default_dir = str(Path(vault) / "synthesis")
    ap.add_argument("--synthesis-dir", default=default_dir,
                    help="Week files (default: $INSTAPAPER_VAULT_PATH/synthesis)")
    ap.add_argument("--out", default="_site")
    ap.add_argument("--index", default=str(DEFAULT_INDEX),
                    help="Parquet archive index for the year/orgs/article pages")
    ap.add_argument("--no-index", action="store_true",
                    help="Skip the deep-dive pages; render weeks only")
    # The unread pages (study step 6). Defaults are the files the nightly legs
    # already write, so the nightly rebuild regenerates these with no new
    # arguments on the plist.
    ap.add_argument("--unread-enriched", default=str(unread_mod.DEFAULT_ENRICHED),
                    help="Enriched unread corpus (JSONL) for /unread/")
    ap.add_argument("--matter-daily", default=str(unread_mod.DEFAULT_DAILY_CSV),
                    help="Matter queue ledger, one row per night")
    ap.add_argument("--matter-ledger", default=str(unread_mod.DEFAULT_LEDGER),
                    help="Matter queue snapshots (JSONL); only the last line is read")
    ap.add_argument("--no-unread", action="store_true",
                    help="Skip the private /unread/ pages")
    # The second build shape, added 2026-09-09. It shares this generator's data
    # loading and the cover's arithmetic and nothing else: the public record is
    # the cover alone, redacted at the data layer, self-contained, and it never
    # touches the private site's output path. See site/public_shape.py.
    ap.add_argument("--public", action="store_true",
                    help="Build the public record for data.adamthede.com/reading/ "
                         "instead of the private site")
    ap.add_argument("--no-thumbnail", action="store_true",
                    help="With --public: skip the Playwright capture")
    args = ap.parse_args(argv)
    if not args.synthesis_dir:
        sys.exit("Set INSTAPAPER_VAULT_PATH or pass --synthesis-dir.")
    if args.public:
        if args.no_index:
            sys.exit("--public needs the index: the cover IS the record.")
        import public_shape
        public_shape.build(args.synthesis_dir, args.out, index_path=args.index,
                           thumbnail=not args.no_thumbnail)
        return
    unread_paths = None if args.no_unread else {
        "enriched": args.unread_enriched, "daily_csv": args.matter_daily,
        "ledger": args.matter_ledger}
    count = generate(args.synthesis_dir, args.out,
                     index_path=None if args.no_index else args.index,
                     unread_paths=unread_paths)
    out = Path(args.out)
    years = len(list((out / "years").glob("*/index.html"))) if (out / "years").exists() else 0
    payload = (out / "articles.json")
    extra = f", {years} year pages" if years else ""
    # `concepts` and `together` are listed here so the summary stops claiming
    # five facets on a build that produced seven — and so a night where the
    # gate declines to build them shows up in the one line most likely to be
    # read, not only in the verdict further up.
    facets = [name for name in ("trends", "orgs", "people", "locations", "articles",
                                "concepts", "together")
              if (out / name / "index.html").exists()]
    if facets:
        extra += f", {len(facets)} facet pages ({', '.join(facets)})"
    unread_built = [p for p in ("unread", "unread/versus", "unread/worth")
                    if (out / p / "index.html").exists()]
    if unread_built:
        extra += f", {len(unread_built)} unread pages"
    if payload.exists():
        extra += f", articles.json ({payload.stat().st_size/1e6:.2f} MB)"
    print(f"Rendered {count} week pages + index{extra} into {args.out}/")


if __name__ == "__main__":
    main()
