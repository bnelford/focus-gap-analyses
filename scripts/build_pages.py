#!/usr/bin/env python3
"""Build the GitHub Pages site for focus-gap-analyses into docs/.

Usage (from anywhere):
    python3 scripts/build_pages.py

Reads analyses/*.md, index/*.html, design/, assets/, and DISCLAIMER.md. Writes only
under docs/, which it empties and rebuilds on every run. Source files are
never modified. No network calls, no git commands.

Pages use the bf design system (design/bf.css and design/bf.js, copied from
https://github.com/bnelford/bf-design-system). The shared chrome (head
lines, unofficial notice, nav, footer) lives in this file. Index sources mark
where it goes with <!--bf:head-->, <!--bf:notice-->, <!--bf:nav:KEY--> and
<!--bf:footer-->. Each report's readiness band is read from the dashboard
scorecard, which is the single source of truth for ratings.

Every page loads assets/agent-toggle.js, the "Human | Machine" view toggle.
Each report and the disclaimer also get a Markdown twin next to their HTML
page (analyses/X.md beside analyses/X.html), and llms.txt lists every report.

The ratings and their change history are published as JSON under docs/data/ (see
ratings.py). The build fails if a rating change is missing from the history.

Requires Python 3.9+ and the `markdown` package.
"""
from __future__ import annotations

import argparse
import html
import json
import posixpath
import re
import shutil
import sys
from datetime import date, datetime, timezone
from email.utils import format_datetime
from pathlib import Path
from string import Template
from urllib.parse import quote, unquote

import ratings

try:
    import markdown
except ImportError:
    sys.exit("error: the 'markdown' package is required (pip install markdown)")

SITE_URL = "https://bnelford.github.io/focus-gap-analyses/"
REPO_URL = "https://github.com/bnelford/focus-gap-analyses"
BLOB_URL = REPO_URL + "/blob/main/"
TREE_URL = REPO_URL + "/tree/main/"
EXPECTED_ANALYSES = 99

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"

DASHBOARD_SRC = "index/FOCUS-Readiness-Dashboard.html"
BY_COMPANY_SRC = "index/gap-analyses-by-company.html"
LOOKUP_SRC = "index/lookup.html"
DISCLAIMER_SRC = "DISCLAIMER.md"
DESIGN_FILES = ("design/bf.css", "design/bf.js")
AGENT_FILES = ("assets/agent-toggle.js",)
# Loaded by lookup.html. Script tags are not link-rewritten, so its src is docs-relative.
LOOKUP_FILES = ("assets/lookup.js",)

# Repo-relative source path -> docs-relative output path.
STATIC_MAP = {
    DASHBOARD_SRC: "index.html",
    BY_COMPANY_SRC: "by-company.html",
    LOOKUP_SRC: "lookup.html",
    DISCLAIMER_SRC: "DISCLAIMER.html",
}

MD_EXTENSIONS = ["tables", "fenced_code", "sane_lists", "smarty", "toc"]

ATTR_RE = re.compile(r"""(\s(?:href|src)\s*=\s*)(["'])(.*?)\2""", re.IGNORECASE | re.DOTALL)
SCRIPT_RE = re.compile(r"(<script\b[^>]*>.*?</script\s*>)", re.IGNORECASE | re.DOTALL)
SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
H1_RE = re.compile(r"<h1\b[^>]*>(.*?)</h1>", re.IGNORECASE | re.DOTALL)
TAG_RE = re.compile(r"<[^>]+>")
PLACEHOLDER_RE = re.compile(r"<!--bf:(head|notice|footer|nav:[a-z-]+)-->")
RUN_DATE_RE = re.compile(r"<p><em>Analysis run:\s*([^<]+?)\s*</em></p>\s*", re.IGNORECASE)
ABOUT_RE = re.compile(r"<blockquote>\s*(<p><strong>About this report\.</strong>.*?)</blockquote>",
                      re.IGNORECASE | re.DOTALL)
MD_LINK_RE = re.compile(r"(\]\()([^)\s]+)(\))")
ROW_LINK_RE = re.compile(r'href="(?:\.\./)?analyses/([^"#?]+)\.md"')
CELL_RE = re.compile(r'<td class="bf-cell--(\w+)[^"]*"[^>]*>(.*?)</td>', re.DOTALL)

# Left slot of the global bar: Nelford Consulting, as in focus/scripts/sync_chrome.py.
BRAND_URL = "https://nelfordconsulting.com"
WORDMARK_IMG = (
    '<img src="https://bnelford.github.io/focus/assets/nelford-consulting-logo.png" alt="" width="22" height="22"'
    ' style="display:block;flex:none;width:22px;height:22px;padding:2px;box-sizing:border-box;'
    'border-radius:5px;background:#fff;object-fit:contain">'
)

HEAD = """<meta name="theme-color" content="#0a0a0b">
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'%3E%3Crect width='24' height='24' rx='6' fill='%23c5f24a'/%3E%3Crect x='6' y='6' width='3' height='12' rx='1.5' fill='%230a0a0b'/%3E%3Crect x='10.5' y='9' width='3' height='9' rx='1.5' fill='%230a0a0b'/%3E%3Crect x='15' y='12' width='3' height='6' rx='1.5' fill='%230a0a0b'/%3E%3C/svg%3E">
<script>document.documentElement.classList.add('bf-js')</script>
<link rel="alternate" type="application/rss+xml" title="FOCUS gap analyses: rating changes" href="{base}feed.xml">
<link rel="stylesheet" href="{base}design/bf.css">
<script src="{base}design/bf.js" defer></script>
<script src="{base}assets/agent-toggle.js?v=1" defer></script>"""

NOTICE = """<a class="bf-skip" href="#main">Skip to content</a>
<aside class="bf-notice" role="note" aria-label="Unofficial project notice">
  <b>Unofficial community project.</b> A personal and community project by Beau Nelford. Not an official FOCUS, FinOps Foundation, or Linux Foundation publication. If a report and the specification disagree, the specification is right. <a href="{base}DISCLAIMER.html">Disclaimer</a>
</aside>"""

# The footer and the head tags below follow the shared chrome that
# focus/scripts/sync_chrome.py writes into the hand-built
# sites. The first paragraph is this section's own note; the rest is standard.
FOOTER = """<footer class="bf-footer">
  <div class="bf-wrap">
    <p>These reports are readings of public documentation. They are not a certification result. Official certification, where it exists, is labeled separately as FinOps Certified FOCUS Conformant. Vendors and others are welcome to correct a report.</p>
    <p>Unofficial community project by Beau Nelford. Not an official FOCUS, FinOps Foundation, or Linux Foundation publication. The published specification at <a href="https://focus.finops.org">focus.finops.org</a> is authoritative.</p>
    <p>Code, HTML, and JavaScript are licensed under MIT. Written documentation is licensed under <a href="https://creativecommons.org/licenses/by/4.0/">CC BY 4.0</a>. Product names and marks belong to their owners.</p>
    <div class="bf-footer__row">
      <a href="{repo}">Source and issues</a>
      <a href="{repo}/issues/new?template=vendor-correction.yml">Report a correction</a>
      <a href="{base}DISCLAIMER.html">Disclaimer</a>
      <a href="https://focus.finops.org/feedback/">Specification feedback</a>
    </div>
  </div>
</footer>"""

SITE_NAME = "FOCUS community (unofficial)"
SECTION_TITLE = "Gap analyses | " + SITE_NAME
OG_IMAGE = "https://bnelford.github.io/focus/assets/og-default.png"


def social_meta(title: str, description: str, url: str) -> str:
    """Canonical URL plus Open Graph and Twitter card tags, as sync_chrome.py writes them."""
    def a(v: str) -> str:
        return html.escape(v, quote=True)
    return "\n".join([
        f'<link rel="canonical" href="{a(url)}">',
        '<meta property="og:type" content="website">',
        f'<meta property="og:site_name" content="{SITE_NAME}">',
        f'<meta property="og:title" content="{a(title)}">',
        f'<meta property="og:description" content="{a(description)}">',
        f'<meta property="og:url" content="{a(url)}">',
        f'<meta property="og:image" content="{OG_IMAGE}">',
        '<meta property="og:image:width" content="1200">',
        '<meta property="og:image:height" content="630">',
        '<meta property="og:image:alt" content="FOCUS community, unofficial: explainers, tools, gap analyses, and ecosystem">',
        '<meta name="twitter:card" content="summary_large_image">',
    ])


def report_description(md_text: str, name: str) -> str:
    """About 160 characters from the report's executive summary, for meta and social tags."""
    m = re.search(r"^##[^\n]*[Ee]xecutive[^\n]*\n+((?:(?!#)[^\n]+\n?)+)", md_text, re.M)
    if not m:
        return f"Unofficial FOCUS gap analysis of {name}: how its billing data lines up with the specification, column by column."
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", m.group(1))
    text = " ".join(re.sub(r"[`*_]", "", text).split())
    if len(text) <= 160:
        return text
    out = ""
    for sentence in re.split(r"(?<=[.!?])\s+", text):
        if len(out) + len(sentence) + 1 > 160:
            break
        out = (out + " " + sentence).strip()
    if len(out) >= 80:
        return out
    return text[:157].rsplit(" ", 1)[0].rstrip(",;:") + "\u2026"


NAV_ITEMS = (
    ("index.html", "Scorecard", "scorecard"),
    ("lookup.html", "Look up", "lookup"),
    ("by-company.html", "By company", "by-company"),
    ("DISCLAIMER.html", "Disclaimer", "disclaimer"),
)

# The shared FOCUS community nav. It mirrors SECTIONS in
# focus/scripts/sync_chrome.py, which writes the same markup
# into the hand-built sites; change the two together.
SITE_BASE = "https://bnelford.github.io/"
ROOT_URL = SITE_BASE + "focus/"
SUITE_SECTIONS = (
    ("explainers", "Explainers", SITE_BASE + "focus-explainers/"),
    ("tools", "Tools", SITE_BASE + "focus-tools/"),
    ("gap-analyses", "Gap analyses", SITE_BASE + "focus-gap-analyses/"),
    ("ecosystem", "Ecosystem", SITE_BASE + "focus-ecosystem/"),
)
SUITE_KEY = "gap-analyses"
SPEC_URL = "https://focus.finops.org"

PAGE_TEMPLATE = Template("""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>$title</title>
<meta name="description" content="$description">
$social
$head
<link rel="alternate" type="text/markdown" href="$twin" title="Markdown version">
</head>
<body>
$notice
$nav
<div class="bf-light">
<div class="bf-doc">
<main id="main" class="bf-doc__main">
<header class="bf-doc__head">
$crumbs
<span class="bf-eyebrow">$eyebrow</span>
<h1 class="bf-doc__title">$h1</h1>
$meta
</header>
<article class="bf-prose">
__ARTICLE__
</article>
$pager
</main>
$toc
</div>
</div>
$footer
</body>
</html>
""")


class BuildError(Exception):
    pass


class Builder:
    def __init__(self) -> None:
        self.written: set[str] = set()
        self.assets: set[str] = set()
        self.warnings: list[str] = []
        # report stem -> list of (status variant, label), from the dashboard
        self.bands: dict[str, list[tuple[str, str]]] = {}
        # docs-relative twin path -> (title, band labels), for llms.txt
        self.twins: dict[str, tuple[str, list[str]]] = {}

    # ---- paths and links -------------------------------------------------

    def output_for(self, target: str) -> str | None:
        """Map a repo-relative source path to a docs-relative output path."""
        if target in STATIC_MAP:
            return STATIC_MAP[target]
        if target.startswith("analyses/") and target.endswith(".md") and target.count("/") == 1:
            return target[:-3] + ".html"
        if target.startswith(("assets/", "design/")) and (ROOT / target).is_file():
            self.assets.add(target)
            return target
        return None

    def rewrite_url(self, url: str, src_dir: str, out_dir: str) -> str:
        raw = html.unescape(url).strip()
        if not raw or raw.startswith(("#", "/", "?")) or SCHEME_RE.match(raw):
            return url
        path, has_frag, frag = raw.partition("#")
        path, has_query, query = path.partition("?")
        target = posixpath.normpath(posixpath.join(src_dir, unquote(path)))
        if target == ".." or target.startswith("../"):
            return url
        out = self.output_for(target)
        if out is not None:
            new = quote(posixpath.relpath(out, out_dir or "."), safe="/")
        elif target == ".":
            new = REPO_URL
        else:
            new = (TREE_URL if (ROOT / target).is_dir() else BLOB_URL) + quote(target, safe="/")
        if has_query:
            new += "?" + query
        if has_frag:
            new += "#" + frag
        return html.escape(new, quote=True)

    def rewrite_html(self, text: str, src_dir: str, out_dir: str, label: str) -> str:
        """Rewrite href/src values outside <script> blocks."""
        parts = SCRIPT_RE.split(text)
        for i in range(0, len(parts), 2):
            parts[i] = ATTR_RE.sub(
                lambda m: m.group(1) + m.group(2)
                + self.rewrite_url(m.group(3), src_dir, out_dir) + m.group(2),
                parts[i],
            )
        for i in range(1, len(parts), 2):
            if ".md" in parts[i] or "analyses/" in parts[i]:
                self.warnings.append(f"{label}: a <script> block mentions .md or analyses/; it was not rewritten")
        return "".join(parts)

    # ---- output ----------------------------------------------------------

    def write(self, rel: str, text: str) -> None:
        dest = DOCS / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        with open(dest, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        self.written.add(rel)

    def copy(self, src_rel: str, rel: str) -> None:
        src = ROOT / src_rel
        if not src.is_file():
            raise BuildError(f"missing source file: {src_rel}")
        dest = DOCS / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
        self.written.add(rel)

    # ---- chrome ----------------------------------------------------------

    @staticmethod
    def base(out_dir: str) -> str:
        rel = posixpath.relpath(".", out_dir or ".")
        return "" if rel == "." else rel + "/"

    @staticmethod
    def nav(out_dir: str, current: str) -> str:
        """The global FOCUS community bar, then this section's own row."""
        base = Builder.base(out_dir)
        home = current == "scorecard"
        sections = []
        for key, label, url in SUITE_SECTIONS:
            cur = (' aria-current="page"' if home else ' aria-current="true"') if key == SUITE_KEY else ""
            sections.append(f'<li><a href="{url}"{cur}>{label}</a></li>')
        sections.append(f'<li><a href="{SPEC_URL}">Specification</a></li>')
        local = []
        for href, label, key in NAV_ITEMS:
            cur = ' aria-current="page"' if key == current else ""
            local.append(f'<li><a href="{base}{href}"{cur}>{label}</a></li>')
        local = "".join(local)
        return (
            '<header class="bf-nav bf-nav--suite bf-nav--compact">\n'
            '  <nav class="bf-wrap bf-nav__in" aria-label="FOCUS community sites">\n'
            f'    <a class="bf-wordmark" href="{BRAND_URL}">{WORDMARK_IMG}'
            ' <span class="bf-wordmark__name">Nelford Consulting</span></a>\n'
            '    <ul class="bf-nav__links">' + "".join(sections) + "</ul>\n"
            "  </nav>\n"
            "</header>\n"
            '<nav class="bf-subnav" aria-label="Gap analyses">\n'
            '  <div class="bf-wrap bf-subnav__in">\n'
            # The scorecard is this section's home; its own link carries aria-current.
            f'    <a class="bf-subnav__label" href="{base}index.html">Gap analyses</a>\n'
            f'    <ul class="bf-subnav__links">{local}</ul>\n'
            f'    <div class="bf-subnav__aside"><a href="{REPO_URL}">GitHub</a></div>\n'
            "  </div>\n"
            "</nav>"
        )

    def fill_chrome(self, text: str, out_dir: str, label: str) -> str:
        base = self.base(out_dir)
        seen = set()

        def sub(m: re.Match) -> str:
            key = m.group(1)
            seen.add(key.split(":")[0])
            if key == "head":
                return HEAD.format(base=base)
            if key == "notice":
                return NOTICE.format(base=base)
            if key == "footer":
                return FOOTER.format(base=base, repo=REPO_URL)
            return self.nav(out_dir, key.split(":", 1)[1])

        text = PLACEHOLDER_RE.sub(sub, text)
        missing = {"head", "notice", "nav", "footer"} - seen
        if missing:
            raise BuildError(f"{label}: missing chrome placeholder(s): {', '.join(sorted(missing))}")
        return text

    # ---- ratings ---------------------------------------------------------

    def load_bands(self) -> None:
        """Read each report's overall band from the dashboard scorecard rows."""
        text = read(DASHBOARD_SRC)
        for row in re.split(r"<tr\b", text)[1:]:
            link = ROW_LINK_RE.search(row)
            cells = CELL_RE.findall(row)
            if not link or not cells:
                continue
            variant, label = cells[-1]
            label = " ".join(TAG_RE.sub("", label).split())
            entry = (variant, label)
            bucket = self.bands.setdefault(unquote(link.group(1)), [])
            if entry not in bucket:
                bucket.append(entry)
        if not self.bands:
            raise BuildError(f"{DASHBOARD_SRC}: no scorecard rows found")

    def band_chips(self, stem: str, wrap: bool = False) -> str:
        # Wrapping chips drop the dot: bf v1.1 sets the dot on its own line when the label wraps.
        mods = " bf-status--wrap" if wrap else " bf-status--dot"
        return " ".join(
            f'<span class="bf-status bf-status--{v}{mods}">{html.escape(l)}</span>'
            for v, l in self.bands.get(stem, [])
        )

    # ---- pages -----------------------------------------------------------

    def build_index_page(self, src_rel: str, out_rel: str, fill: dict[str, str] | None = None) -> None:
        text = read(src_rel)
        text = self.rewrite_html(text, posixpath.dirname(src_rel), posixpath.dirname(out_rel), src_rel)
        text = self.fill_chrome(text, posixpath.dirname(out_rel), src_rel)
        text = self.index_titles(text, out_rel, src_rel)
        if src_rel == BY_COMPANY_SRC:
            text = self.add_card_bands(text)
        for name, value in (fill or {}).items():
            mark = f"<!--lookup:{name}-->"
            if text.count(mark) != 1:
                raise BuildError(f"{src_rel}: needs exactly one {mark}")
            text = text.replace(mark, value)
        self.write(out_rel, text)

    def index_titles(self, text: str, out_rel: str, label: str) -> str:
        """Shared title format, then social tags after the description."""
        home = out_rel == "index.html"
        og_title = SECTION_TITLE if home else {"by-company.html": "By company", "lookup.html": "Look up a provider"}[out_rel]
        title = SECTION_TITLE if home else f"{og_title} | {SECTION_TITLE}"
        text, n = re.subn(r"<title>.*?</title>", f"<title>{html.escape(title)}</title>", text, count=1, flags=re.S)
        d = re.search(r'<meta name="description" content="([^"]*)">\n?', text)
        if not n or not d:
            raise BuildError(f"{label}: needs a <title> and a meta description")
        url = SITE_URL + ("" if home else out_rel)
        social = social_meta(og_title, html.unescape(d.group(1)), url) + "\n"
        return text[:d.end()] + social + text[d.end():]

    def add_card_bands(self, text: str) -> str:
        """Add each company's band chip to its card on the by-company page."""
        def sub(m: re.Match) -> str:
            stem = unquote(Path(m.group(2)).name)
            chips = self.band_chips(stem, wrap=True)
            if not chips:
                self.warnings.append(f"{BY_COMPANY_SRC}: no dashboard band for {stem}")
                return m.group(0)
            return m.group(1) + m.group(3) + f"<span>{chips}</span>" + m.group(4)
        # Links are already rewritten to analyses/*.html at this point.
        pattern = re.compile(r'(<a class="bf-card" href="analyses/([^"#?]+)\.html">)(.*?)(</a>)', re.DOTALL)
        return pattern.sub(sub, text)

    def build_md_page(self, src_rel: str, out_rel: str, current: str, eyebrow: str, suffix: str,
                      crumbs: list[tuple[str, str]], source_url: str,
                      pager: tuple[tuple[str, str] | None, tuple[str, str] | None] | None = None) -> None:
        src_dir = posixpath.dirname(src_rel)
        out_dir = posixpath.dirname(out_rel)
        base = self.base(out_dir)
        stem = Path(src_rel).stem
        md = markdown.Markdown(extensions=MD_EXTENSIONS, output_format="html")
        body = md.convert(read(src_rel))
        body = self.rewrite_html(body, src_dir, out_dir, src_rel)

        h1 = H1_RE.search(body)
        title_html = h1.group(1).strip() if h1 else html.escape(stem)
        title_text = " ".join(html.unescape(TAG_RE.sub("", title_html)).split()) or stem
        if h1:
            body = body[: h1.start()] + body[h1.end():]

        meta = []
        run = RUN_DATE_RE.search(body)
        if run:
            meta.append(("Analysis run", html.escape(html.unescape(run.group(1)))))
            body = body[: run.start()] + body[run.end():]
        chips = self.band_chips(stem)
        if chips:
            meta.append(("Readiness band", chips))
        meta.append(("Source", f'<a href="{html.escape(source_url, quote=True)}">Markdown on GitHub</a>'))
        meta_html = '<dl class="bf-meta">' + "".join(
            f"<div><dt>{k}</dt><dd>{v}</dd></div>" for k, v in meta) + "</dl>"

        body = ABOUT_RE.sub(
            lambda m: '<div class="bf-callout bf-callout--note"><div class="bf-callout__body">'
                      + m.group(1).strip() + "</div></div>",
            body, count=1,
        )

        crumbs_html = ('<nav class="bf-crumbs" aria-label="Breadcrumb"><ol>'
                       f'<li><a href="{ROOT_URL}">FOCUS community</a></li>') + "".join(
            f'<li><a href="{base}{href}">{html.escape(label)}</a></li>' for href, label in crumbs
        ) + f'<li aria-current="page">{html.escape(title_text)}</li></ol></nav>'

        toc_items = []
        for tok in md.toc_tokens:
            if tok["level"] == 1:
                children = tok.get("children", [])
            else:
                children = [tok]
            for h2 in children:
                if h2["level"] != 2:
                    continue
                sub = "".join(
                    f'<li><a href="#{c["id"]}">{c["name"]}</a></li>'
                    for c in h2.get("children", []) if c["level"] == 3
                )
                toc_items.append(f'<li><a href="#{h2["id"]}">{h2["name"]}</a>'
                                 + (f"<ol>{sub}</ol>" if sub else "") + "</li>")
        toc_html = ('<nav class="bf-toc" aria-label="On this page"><b>On this page</b><ol>'
                    + "".join(toc_items) + "</ol></nav>") if toc_items else ""

        pager_html = ""
        if pager:
            links = []
            for (item, cls, word) in ((pager[0], "prev", "Previous"), (pager[1], "next", "Next")):
                if item:
                    href, label = item
                    links.append(f'<a class="bf-pager__{cls}" href="{href}"><small>{word}</small>'
                                 f"<b>{html.escape(label)}</b></a>")
            pager_html = '<nav class="bf-pager" aria-label="Previous and next report">' + "".join(links) + "</nav>"

        twin = self.write_twin(src_rel, out_rel, title_text + suffix, source_url)
        self.twins[twin] = (title_text, [label for _, label in self.bands.get(stem, [])])

        if src_rel == DISCLAIMER_SRC:
            description = "What the FOCUS community gap analyses are and are not: unofficial readings of public documentation, not certification results."
        else:
            description = report_description(read(src_rel), title_text)

        page = PAGE_TEMPLATE.substitute(
            title=html.escape(title_text + suffix),
            description=html.escape(description, quote=True),
            social=social_meta(title_text, description, SITE_URL + out_rel),
            head=HEAD.format(base=base),
            twin=html.escape(posixpath.basename(twin), quote=True),
            notice=NOTICE.format(base=base),
            nav=self.nav(out_dir, current),
            crumbs=crumbs_html,
            eyebrow=html.escape(eyebrow),
            h1=title_html,
            meta=meta_html,
            pager=pager_html,
            toc=toc_html,
            footer=FOOTER.format(base=base, repo=REPO_URL),
        )
        # Insert the article after Template.substitute so a "$" in a report
        # body cannot be treated as a placeholder.
        self.write(out_rel, page.replace("__ARTICLE__", body.strip()))

    # ---- Markdown twins --------------------------------------------------

    def write_twin(self, src_rel: str, out_rel: str, title: str, source_url: str) -> str:
        """Write the source Markdown beside its HTML page; return the twin's docs-relative path."""
        twin = out_rel[:-5] + ".md"
        src_dir = posixpath.dirname(src_rel)

        # Twins mirror the source layout, so links between twins resolve as-is.
        # Anything else points at GitHub.
        def sub(m: re.Match) -> str:
            raw = m.group(2)
            if raw.startswith(("#", "/", "?")) or SCHEME_RE.match(raw):
                return m.group(0)
            path, has_frag, frag = raw.partition("#")
            target = posixpath.normpath(posixpath.join(src_dir, unquote(path)))
            if target == DISCLAIMER_SRC or (target.startswith("analyses/") and target.endswith(".md")):
                return m.group(0)
            new = (TREE_URL if (ROOT / target).is_dir() else BLOB_URL) + quote(target, safe="/")
            return m.group(1) + new + (("#" + frag) if has_frag else "") + m.group(3)

        body = MD_LINK_RE.sub(sub, read(src_rel)).strip()
        front = "\n".join([
            "---",
            "title: " + json.dumps(title),
            "url: " + json.dumps(SITE_URL + out_rel),
            "source: " + json.dumps(source_url),
            "---",
        ])
        self.write(twin, front + "\n\n" + body + "\n")
        return twin

    # ---- checks ----------------------------------------------------------

    def broken_links(self) -> list[str]:
        problems = []
        for rel in sorted(self.written):
            if not rel.endswith(".html"):
                continue
            page_dir = posixpath.dirname(rel)
            parts = SCRIPT_RE.split((DOCS / rel).read_text(encoding="utf-8"))
            for part in parts[0::2]:
                for m in ATTR_RE.finditer(part):
                    raw = html.unescape(m.group(3)).strip()
                    if not raw or raw.startswith(("#", "/", "?")) or SCHEME_RE.match(raw):
                        continue
                    path = unquote(raw.split("#", 1)[0].split("?", 1)[0])
                    target = posixpath.normpath(posixpath.join(page_dir, path))
                    if path.endswith("/"):
                        target = posixpath.join(target, "index.html")
                    if target not in self.written:
                        problems.append(f"{rel}: {raw}")
        return problems


DIMENSION_LABELS = {"cost": "Cost", "granularity": "Granularity", "allocation": "Allocation",
                    "coverage": "Coverage", "focus_shape": "FOCUS shape", "overall": "Overall"}
SCORE_VARIANTS = {"Strong": "ok", "Partial": "warn", "Gap": "bad"}
BAND_VARIANTS = {"Certified Conformant": "ok", "Supported": "info", "Aligned": "ok",
                 "Partially aligned": "warn", "Not yet aligned (per public docs)": "bad"}
BASIS_LABELS = {"new_reading": "Report run again", "foundation_status": "FinOps Foundation status updated",
                "scorecard_edit": "Scorecard edited"}


def long_date(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d:%B} {d.day}, {d.year}"


def lookup_history(events: list[dict]) -> str:
    """One provider's history, newest first. Its first event is always the one that added it."""
    items = []
    for e in reversed(events):
        if e["event"] == "added":
            text = "Added to the scorecard"
        elif e["event"] == "reviewed":
            text = f"{BASIS_LABELS[e['basis']]}, no rating changed"
        else:
            text = BASIS_LABELS[e["basis"]]
        lines = "".join(
            f"<span>{DIMENSION_LABELS[f]}: {html.escape(c['from'])} to {html.escape(c['to'])}</span>"
            for f, c in e.get("changes", {}).items())
        items.append(f"<li><b>{long_date(e['date'])}</b><span>{text}</span>{lines}</li>")
    n = len(events) - 1
    label = "No changes since it was added" if n == 0 else f"History: {n} update{'s' if n > 1 else ''}"
    return f'<details><summary>{label}</summary><ul class="lk-hist">{"".join(items)}</ul></details>'


def lookup_parts(rows: list[dict], events: list[dict], providers: dict[str, dict]) -> dict[str, str]:
    """The provider cards and filter options for the lookup page."""
    def a(v: str) -> str:
        return html.escape(v, quote=True)

    names = [r["provider"] for r in rows]
    cards, statuses = [], []
    for r in rows:
        overall = r["ratings"]["overall"]
        official = ratings.STATUS_RE.fullmatch(overall)
        status = official.group(1) if official else overall
        if status not in statuses:
            statuses.append(status)
        variant = BAND_VARIANTS[status]
        category, docs = providers[r["id"]]["category"], providers[r["id"]].get("focus_docs_url", "")
        # The report's own title carries the full name, such as Amazon Web Services for AWS.
        h1 = re.search(r"^# (.+)$", read(f"analyses/{r['stem']}.md"), re.M)
        search = " ".join([r["provider"], r["note"], r["id"], re.split(r"\bFOCUS\b", h1.group(1))[0] if h1 else ""])
        search = re.sub(r"\s(and|as a|&)\s*$", "", search)
        data = {"id": r["id"], "name": r["provider"], "search": search, "status": status, "overall": overall,
                "variant": variant, "run": r["analysis_run"],
                "category": category, "docs": docs,
                # Only providers with two rows need the note to tell them apart.
                "surface": r["note"] if names.count(r["provider"]) > 1 else "",
                **{d.replace("_", "-"): r["ratings"][d] for d in ratings.DIMENSIONS}}
        attrs = "".join(f' data-{k}="{a(v)}"' for k, v in data.items() if v)
        scores = "".join(
            f'<div class="bf-cell--{SCORE_VARIANTS[r["ratings"][d]]}"><dt>{DIMENSION_LABELS[d]}</dt><dd>{r["ratings"][d]}</dd></div>'
            for d in ratings.DIMENSIONS)
        cards.append(
            f'<li class="lk-card"{attrs}><p class="lk-cat">{html.escape(category)}</p>'
            f'<h2 id="n-{a(r["id"])}"><a href="analyses/{quote(r["stem"])}.html">{html.escape(r["provider"])}</a></h2>'
            f'<p class="lk-note">{html.escape(r["note"])}</p>'
            f'<span class="bf-status bf-status--{variant} bf-status--dot">{html.escape(overall)}</span>'
            f'<dl class="lk-scores">{scores}</dl>'
            f'<div class="lk-foot"><p>Analysis run <time datetime="{r["analysis_run"]}">{long_date(r["analysis_run"])}</time></p>'
            f'<button class="bf-btn bf-btn--ghost bf-btn--sm lk-pick lk-js" type="button" aria-pressed="false"'
            f' aria-describedby="n-{a(r["id"])}">Compare</button></div>'
            + (f'<p class="lk-docs"><a href="{a(docs)}">Provider\u2019s FOCUS documentation</a></p>' if docs else "")
            + lookup_history([e for e in events if e["id"] == r["id"]]) + "</li>")
    dims = "".join(
        f'<label class="bf-field"><span>{DIMENSION_LABELS[d]}</span><select class="bf-select" name="{d}"'
        f' data-dim="{d.replace("_", "-")}" data-label="{DIMENSION_LABELS[d]}"><option value="">Any</option>'
        + "".join(f"<option>{s}</option>" for s in ratings.SCORES) + "</select></label>"
        for d in ratings.DIMENSIONS)
    return {"cards": "\n".join(cards), "dimensions": dims,
            "categories": "".join(f"<option>{html.escape(c)}</option>"
                                  for c in sorted({p["category"] for p in providers.values()})),
            "statuses": "".join(f"<option>{html.escape(s)}</option>" for s in statuses)}


FEED_LIMIT = 100
FEED_REASONS = {
    "new_reading": "The report was run again. The provider may have changed its export, or the new reading may have"
                   " corrected the old one.",
    "foundation_status": "The FinOps Foundation status shown on the scorecard was updated. This is not a rating from"
                         " this project.",
    "scorecard_edit": "The scorecard was edited without a new analysis run.",
}


def rating_feed(rows: list[dict], events: list[dict]) -> str:
    """RSS 2.0 feed of rating changes, newest first, each with its reason.

    Leaves out the first scorecard, which would be one entry per provider, and
    runs that changed no rating. Dates come from the history, so a rebuild with
    no new events writes the same file.
    """
    def x(v: str) -> str:
        return html.escape(v, quote=False)

    def stamp(iso: str) -> str:
        # The history records days, not times; noon UTC is the same day in most time zones.
        return format_datetime(datetime.combine(date.fromisoformat(iso), datetime.min.time(), timezone.utc)
                               .replace(hour=12), usegmt=True)

    current = {r["id"]: r for r in rows}
    names = [r["provider"] for r in rows]
    items, seen = [], {}
    for e in events:
        if e["event"] == "reviewed" or (e["event"] == "added" and e["date"] == events[0]["date"]):
            continue
        # Readers use the guid to tell entries apart, so it must never change once published.
        key = f"{e['date']}/{e['id']}"
        seen[key] = seen.get(key, 0) + 1
        guid = f"tag:bnelford.github.io,2026:focus-gap-analyses/{key}" + (f"/{seen[key]}" if seen[key] > 1 else "")

        row = current.get(e["id"])
        name = e["provider"]
        if row and names.count(row["provider"]) > 1:
            name += f" ({row['note']})"
        body = []
        if e["event"] == "added":
            title = f"{name}: added to the scorecard, {e['ratings']['overall']}"
            body.append("<p>New on the scorecard.</p>")
            pairs = [f"{DIMENSION_LABELS[f]}: {v}" for f, v in e["ratings"].items()]
        elif e["event"] == "removed":
            title = f"{name}: removed from the scorecard"
            pairs = []
        else:
            pairs = [f"{DIMENSION_LABELS[f]}: {c['from']} to {c['to']}" for f, c in e["changes"].items()]
            title = f"{name}: {BASIS_LABELS[e['basis']].lower().replace('finops foundation', 'FinOps Foundation')}, " + "; ".join(
                f"{DIMENSION_LABELS[f]} {c['from']} to {c['to']}" for f, c in e["changes"].items())
            body.append(f"<p>{x(FEED_REASONS[e['basis']])}</p>")
        if pairs:
            body.append("<ul>" + "".join(f"<li>{x(p)}</li>" for p in pairs) + "</ul>")
        if "analysis_run" in e:
            was = f" (previously {long_date(e['previous_analysis_run'])})" if "previous_analysis_run" in e else ""
            body.append(f"<p>Analysis run: {long_date(e['analysis_run'])}{was}.</p>")
        body.append("<p>Unofficial community reading of public documentation. Not a certification result.</p>")
        link = SITE_URL + (f"analyses/{quote(row['stem'])}.html" if row else "")
        items.append(f"<item>\n<title>{x(title)}</title>\n<link>{x(link)}</link>\n"
                     f'<guid isPermaLink="false">{x(guid)}</guid>\n<pubDate>{stamp(e["date"])}</pubDate>\n'
                     f"<description>{x(''.join(body))}</description>\n</item>")
    newest = "\n".join(reversed(items[-FEED_LIMIT:]))
    return f"""<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">
<channel>
<title>FOCUS gap analyses: rating changes (unofficial)</title>
<link>{SITE_URL}</link>
<atom:link href="{SITE_URL}feed.xml" rel="self" type="application/rss+xml"/>
<description>Changes to the FOCUS readiness scorecard, with the reason for each. An unofficial community project by Beau Nelford, not a FOCUS, FinOps Foundation, or Linux Foundation publication.</description>
<language>en</language>
<lastBuildDate>{stamp(events[-1]["date"])}</lastBuildDate>
{newest}
</channel>
</rss>
"""


def llms_txt(b: Builder, expected: int) -> str:
    lines = [
        "# FOCUS gap analyses (unofficial)",
        "",
        "> Plain-language reports on how vendor billing and usage data lines up with the FinOps Open Cost"
        " and Usage Specification (FOCUS). An unofficial community project by Beau Nelford, based on public"
        " documentation only. Not an official FOCUS, FinOps Foundation, or Linux Foundation publication;"
        " where a report and the specification disagree, the specification is right.",
        "",
        f"There are {expected} reports. Each has an \"Analysis run\" date and a readiness band from the"
        " scorecard. Every report below links to its Markdown twin; the HTML page is the same path ending in"
        " .html. The specification itself is at https://focus.finops.org.",
        "",
        "## Indexes",
        "",
        f"- [Readiness scorecard]({SITE_URL}): Red-amber-green scorecard across all providers, rated on five readiness dimensions.",
        f"- [Look up a provider]({SITE_URL}lookup.html): Every rating with its history. Search, filter, and compare up to three.",
        f"- [By company]({SITE_URL}by-company.html): Every report, listed alphabetically.",
        f"- [Disclaimer]({SITE_URL}DISCLAIMER.md): What these reports are and are not.",
        "",
        "## Data",
        "",
        f"- [Ratings]({SITE_URL}data/ratings.json): Every scorecard row as JSON, with its run date and report links.",
        f"- [Rating history]({SITE_URL}data/rating-history.json): Dated changes since November 20, 2026, oldest first.",
        f"- [Rating changes feed]({SITE_URL}feed.xml): The same changes as RSS, newest first, each with its reason.",
        "",
        "## Reports",
        "",
    ]
    for twin, (title, bands) in sorted(b.twins.items(), key=lambda kv: kv[1][0].lower()):
        if not twin.startswith("analyses/"):
            continue
        band = f": {'; '.join(bands)}" if bands else ""
        lines.append(f"- [{title}]({SITE_URL}{quote(twin, safe='/')}){band}")
    lines += [
        "",
        "## Optional",
        "",
        f"- [Source repository]({REPO_URL}): The Markdown sources, build script, and issue tracker.",
        "- [FOCUS community sites](https://bnelford.github.io/focus/llms.txt): Explainers, tools, and ecosystem tracking from the same project.",
        "",
    ]
    return "\n".join(lines)


def read(src_rel: str) -> str:
    path = ROOT / src_rel
    if not path.is_file():
        raise BuildError(f"missing source file: {src_rel}")
    return path.read_text(encoding="utf-8")


def company_names() -> dict[str, str]:
    """Report stem -> company name, as listed on the by-company page."""
    names = {}
    for m in re.finditer(r'analyses/([^"#?]+)\.md"[^>]*>\s*<b>([^<]+)</b>', read(BY_COMPANY_SRC)):
        names[unquote(m.group(1))] = html.unescape(m.group(2)).strip()
    return names


def reset_docs() -> None:
    if DOCS.is_symlink() or (DOCS.exists() and not DOCS.is_dir()):
        raise BuildError(f"{DOCS} exists and is not a plain directory; refusing to touch it")
    DOCS.mkdir(exist_ok=True)
    for child in DOCS.iterdir():
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()


def build(expected: int) -> int:
    if not (ROOT / "analyses").is_dir():
        raise BuildError(f"{ROOT} does not look like the repo root (no analyses/ directory)")
    sources = sorted((ROOT / "analyses").glob("*.md"), key=lambda p: p.name.lower())

    try:
        rows, events = ratings.load_current(), ratings.load_events()
        providers = ratings.load_providers(rows)
        pending = ratings.unrecorded(rows, events)
    except ratings.RatingsError as exc:
        raise BuildError(str(exc)) from exc
    if pending:
        raise BuildError("rating changes not in the history: " + ", ".join(pending)
                         + ". Run python3 scripts/ratings.py record, then build again")

    reset_docs()
    b = Builder()
    b.write(".nojekyll", "")
    for f in DESIGN_FILES + AGENT_FILES + LOOKUP_FILES:
        b.copy(f, f)
    # The shared 404 page, copied here by focus/scripts/sync_chrome.py.
    b.copy("404.html", "404.html")
    b.load_bands()

    b.build_index_page(DASHBOARD_SRC, "index.html")
    b.build_index_page(BY_COMPANY_SRC, "by-company.html")
    b.build_index_page(LOOKUP_SRC, "lookup.html", lookup_parts(rows, events, providers))

    b.build_md_page(DISCLAIMER_SRC, "DISCLAIMER.html", "disclaimer", "About", " | " + SECTION_TITLE,
                    [("index.html", "Gap analyses")], BLOB_URL + DISCLAIMER_SRC)

    names = company_names()
    titles = [names.get(s.stem, s.stem.replace("-FOCUS-Gap-Analysis", "")) for s in sources]
    for i, src in enumerate(sources):
        prev = (f"{sources[i - 1].stem}.html", titles[i - 1]) if i > 0 else None
        nxt = (f"{sources[i + 1].stem}.html", titles[i + 1]) if i + 1 < len(sources) else None
        b.build_md_page(f"analyses/{src.name}", f"analyses/{src.stem}.html", "", "Gap analysis",
                        " | " + SECTION_TITLE,
                        [("index.html", "Gap analyses"), ("by-company.html", "By company")],
                        BLOB_URL + "analyses/" + quote(src.name), (prev, nxt))
        if src.stem not in b.bands:
            b.warnings.append(f"analyses/{src.name}: no band on the dashboard scorecard")

    b.write("data/ratings.json", ratings.published_ratings(rows, providers))
    b.write("data/rating-history.json", ratings.published_history(events))
    b.write("feed.xml", rating_feed(rows, events))
    b.write("llms.txt", llms_txt(b, len(sources)))

    for asset in sorted(b.assets - b.written):
        b.copy(asset, asset)

    errors = []
    html_out = sorted(p.name for p in (DOCS / "analyses").glob("*.html"))
    if len(html_out) != expected:
        errors.append(f"expected {expected} analysis HTML files, found {len(html_out)}")
    missing = [s.name for s in sources if not (DOCS / "analyses" / (s.stem + ".html")).is_file()]
    errors += [f"no HTML output for analyses/{name}" for name in missing]
    errors += [f"broken link {p}" for p in b.broken_links()]

    print(f"Repo root:        {ROOT}")
    print(f"Source reports:   {len(sources)}")
    print(f"Analysis pages:   {len(html_out)} (expected {expected})")
    print(f"Rated on board:   {len(b.bands)}")
    print(f"Files in docs/:   {len(b.written)}")
    for w in b.warnings:
        print(f"warning: {w}")
    for e in errors:
        print(f"error: {e}", file=sys.stderr)
    if errors:
        print(f"FAILED with {len(errors)} error(s).", file=sys.stderr)
        return 1
    print("OK. docs/ is ready for GitHub Pages (main branch, /docs).")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Build the GitHub Pages site into docs/.")
    parser.add_argument("--expect", type=int, default=EXPECTED_ANALYSES,
                        help=f"expected number of analysis pages (default {EXPECTED_ANALYSES})")
    args = parser.parse_args()
    try:
        return build(args.expect)
    except BuildError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
