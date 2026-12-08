#!/usr/bin/env python3
"""Mockup generator: the stale-index note on the reading cover (issue #32).

Reads a BUILT site (index.html + style.css, read-only) and writes one
self-contained HTML file showing the cover with the note in place, at desktop
(1400 px) and phone (390 px) widths, with the decisions it asks of Adam.

    python3 site/mockup_stale_note.py _site docs/mockups/2026-12-08-index-stale-note.html

Tracked for the reason the other site/mockup_*.py generators are: the output
under docs/mockups/ is gitignored, the generator is the source.
"""
import html
import re
import sys
from pathlib import Path

site = Path(sys.argv[1])
out = Path(sys.argv[2])

page = (site / "index.html").read_text(encoding="utf-8")
css = (site / "style.css").read_text(encoding="utf-8")

NOTE_CSS = """
/* ---- mockup: the stale-index note (issue #32) ---- */
:root { --rose:#fb7185; }
.stale { margin-top:16px; max-width:820px; padding:11px 0 12px 14px;
  border-left:2px solid var(--rose); }
.stale .sk { display:block; font-family:var(--mono); font-size:11.5px;
  letter-spacing:.1em; text-transform:uppercase; color:var(--rose); }
.stale .sd { display:block; margin-top:5px; font-family:var(--mono);
  font-size:10.5px; line-height:1.7; letter-spacing:.02em; color:var(--ink-2); }
"""

NOTE = """    <p class="dateline num">2005 to 2026 &nbsp;&middot;&nbsp; 16,807 articles held in
    one index &nbsp;&middot;&nbsp; as of 4 December 2026</p>
    <div class="stale" role="status">
      <span class="sk num">Index last rebuilt 4 December 2026 &nbsp;&middot;&nbsp; failing since 5 December</span>
      <span class="sd">The nightly index rebuild has not finished since then, so every count and
      chart on this page stops on 4 December. It clears itself on the next good rebuild.</span>
    </div>
"""

dateline = re.compile(r'    <p class="dateline num">.*?</p>\n', re.S)
assert dateline.search(page), "dateline not found"
page = dateline.sub(lambda _m: NOTE, page, count=1)
page = page.replace('<link rel="stylesheet" href="style.css">',
                    "<style>\n" + css + NOTE_CSS + "</style>")
# Links inside the frames go nowhere in a mockup.
page = page.replace("<head>", '<head>\n<base target="_blank" href="https://reading.adamthede.com/">', 1)

src = html.escape(page, quote=True)
doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Mockup: the stale-index note on the reading cover (issue #32)</title>
<style>
:root {{ --bg:#1c1917; --raise:#292524; --ink:#e7e5e4; --ink-2:#a8a29e; --ink-3:#78716c;
  --rule:#44403c; --amber:#fbbf24; --rose:#fb7185;
  --mono:ui-monospace,"SF Mono",Menlo,Consolas,monospace; }}
* {{ box-sizing:border-box; margin:0; padding:0; }}
body {{ background:#0f0d0c; color:var(--ink); font-family:-apple-system,"Helvetica Neue",sans-serif;
  padding:40px 32px 80px; }}
h1 {{ font-weight:300; font-size:30px; letter-spacing:-.01em; }}
.k {{ font-family:var(--mono); font-size:11px; letter-spacing:.14em; text-transform:uppercase;
  color:var(--ink-3); }}
.lede {{ max-width:900px; margin-top:12px; color:var(--ink-2); line-height:1.6; font-size:15px; }}
.lede b {{ color:var(--ink); font-weight:500; }}
.decisions {{ max-width:900px; margin-top:22px; border-top:1px solid var(--rule); }}
.decisions li {{ list-style:none; padding:12px 0; border-bottom:1px dotted var(--rule);
  color:var(--ink-2); line-height:1.55; font-size:14px; }}
.decisions li b {{ color:var(--amber); font-weight:500; }}
.frames {{ display:flex; gap:40px; align-items:flex-start; margin-top:36px; flex-wrap:wrap; }}
figure {{ margin:0; }}
figcaption {{ margin-bottom:10px; }}
.desk {{ width:1000px; height:720px; overflow:hidden; border:1px solid var(--rule); }}
.desk iframe {{ width:1400px; height:1008px; border:0; transform:scale(.714286);
  transform-origin:0 0; }}
.phone {{ width:390px; height:844px; border:1px solid var(--rule); border-radius:28px;
  overflow:hidden; }}
.phone iframe {{ width:390px; height:844px; border:0; }}
</style>
</head>
<body>
<span class="k">Mockup &middot; Tuesday, December 8, 2026 &middot; project-instapaper-archive issue #32</span>
<h1>The stale-index note, in place on the reading cover</h1>
<p class="lede">When the nightly <b>build_index.py</b> leg fails or times out, the site is still
rebuilt and published from the last good index. Until now it said nothing about that, and the
dateline read <b>"as of"</b> the day the page was generated. This is the note that would have
appeared on the mornings of 5 to 8 December. The cover is the real home page as built today; only
the masthead changes: the dateline's "as of" date becomes the index's own date, and a note in a
new rose token sits under it. On a normal night neither change is visible.</p>
<ul class="decisions">
  <li><b>Colour.</b> Rose (#fb7185, Command Center's "blockers" hue) is a new token on the site's
  :root; amber is already the site's accent and would read as data, not as a warning.
  Recommendation: rose.</li>
  <li><b>Date style.</b> The note follows the dateline's own style ("4 December 2026"), not the
  essay style ("Friday, December 4, 2026"), so one line never carries two date formats.
  Recommendation: keep the page's style.</li>
  <li><b>Where it shows.</b> The home page only (the cover, or the weeks index when there is no
  cover). The deep-dive pages are built from the same index and do not carry it. Recommendation:
  home page only, so the warning stays one thing in one place.</li>
</ul>
<div class="frames">
  <figure>
    <figcaption class="k">Desktop &middot; 1400 px, shown at 71%</figcaption>
    <div class="desk"><iframe title="Cover at 1400px with the stale note" srcdoc="{src}"></iframe></div>
  </figure>
  <figure>
    <figcaption class="k">Phone &middot; 390 px</figcaption>
    <div class="phone"><iframe title="Cover at 390px with the stale note" srcdoc="{src}"></iframe></div>
  </figure>
</div>
</body>
</html>
"""
out.write_text(doc, encoding="utf-8")
print(f"wrote {out} ({out.stat().st_size/1e3:.0f} kB)")
