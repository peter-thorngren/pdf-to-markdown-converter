"""Build the static HTML documentation in docs/ from fragments in docs/_src/.

Usage:
    python scripts/build_docs.py          # (re)build docs/*.html
    python scripts/build_docs.py --check  # fail if docs/*.html are out of date

The output is plain HTML/CSS/JS with no external dependencies, so it works
when opened directly from disk and on GitHub Pages.
"""

from __future__ import annotations

import argparse
import html
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
SRC = DOCS / "_src"

PAGES: list[tuple[str, str, str]] = [
    ("index.html", "Home", "PDF to Markdown Converter"),
    ("installation.html", "Installation", "Installation"),
    ("getting-started.html", "Getting started", "Getting Started"),
    ("configuration.html", "Configuration", "Configuration & Authentication"),
    ("oauth-clients.html", "OAuth clients", "OAuth Clients & Authentication"),
    ("cli-reference.html", "CLI reference", "CLI Reference"),
    ("architecture.html", "Architecture", "Architecture"),
    ("conversion.html", "Conversion", "PDF Conversion"),
    ("quality-reports.html", "Quality reports", "Quality Reports"),
    ("local-output.html", "Local output", "Local Output"),
    ("testing.html", "Testing", "Testing"),
    ("troubleshooting.html", "Troubleshooting", "Troubleshooting"),
]

TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="description" content="pdfmd documentation: {title}">
<title>{title} · pdfmd</title>
<link rel="stylesheet" href="assets/style.css">
<script src="assets/site.js" defer></script>
</head>
<body>
<a class="skip-link" href="#content">Skip to content</a>
<header class="topbar">
  <button id="nav-toggle" class="icon-btn" type="button" aria-controls="sidebar" aria-expanded="false">☰ Menu</button>
  <a class="brand" href="index.html">pdf<span>md</span></a>
  <span class="spacer"></span>
  <button id="theme-toggle" class="icon-btn" type="button" aria-pressed="false">☾ Dark</button>
</header>
<div class="layout">
<nav id="sidebar" class="sidebar" aria-label="Documentation">
<ul>
{nav}
</ul>
</nav>
<main id="content" tabindex="-1">
<h1>{title}</h1>
{body}
<footer class="page-footer">
  <span>pdfmd {version} · Local-first output; Drive upload is opt-in.</span>
  <span>{pager}</span>
</footer>
</main>
</div>
</body>
</html>
"""


def _version() -> str:
    for line in (ROOT / "src" / "pdfmd" / "__init__.py").read_text(encoding="utf-8").splitlines():
        if line.startswith("__version__"):
            return line.split("=")[1].strip().strip('"')
    return "unknown"


def render(index: int) -> str:
    filename, _label, title = PAGES[index]
    current = ' aria-current="page"'
    nav = "\n".join(
        f'<li><a href="{f}"{current if f == filename else ""}>{html.escape(lbl)}</a></li>'
        for f, lbl, _ in PAGES
    )
    pager = []
    if index > 0:
        pager.append(f'<a href="{PAGES[index - 1][0]}">← {html.escape(PAGES[index - 1][1])}</a>')
    if index < len(PAGES) - 1:
        pager.append(f'<a href="{PAGES[index + 1][0]}">{html.escape(PAGES[index + 1][1])} →</a>')
    body = (SRC / filename).read_text(encoding="utf-8").strip()
    return TEMPLATE.format(
        title=html.escape(title), nav=nav, body=body, version=_version(), pager=" · ".join(pager)
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="verify built files are current")
    args = parser.parse_args()
    stale = []
    for i, (filename, _, _) in enumerate(PAGES):
        content = render(i)
        target = DOCS / filename
        if args.check:
            if not target.is_file() or target.read_text(encoding="utf-8") != content:
                stale.append(filename)
        else:
            target.write_text(content, encoding="utf-8", newline="\n")
    if stale:
        print("Out of date (run python scripts/build_docs.py): " + ", ".join(stale))
        return 1
    print("docs are up to date" if args.check else f"built {len(PAGES)} pages")
    return 0


if __name__ == "__main__":
    sys.exit(main())
