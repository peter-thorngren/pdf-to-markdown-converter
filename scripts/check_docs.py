"""Validate the HTML documentation: structure, accessibility basics, links.

Usage: python scripts/check_docs.py   (exit code 1 on problems)
"""

from __future__ import annotations

import sys
from html.parser import HTMLParser
from pathlib import Path

DOCS = Path(__file__).resolve().parents[1] / "docs"
REQUIRED = [
    "index.html",
    "installation.html",
    "getting-started.html",
    "configuration.html",
    "oauth-clients.html",
    "cli-reference.html",
    "architecture.html",
    "conversion.html",
    "quality-reports.html",
    "local-output.html",
    "troubleshooting.html",
    "testing.html",
]
VOID = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "source",
    "track",
    "wbr",
}


class PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.stack: list[str] = []
        self.errors: list[str] = []
        self.links: list[str] = []
        self.ids: set[str] = set()
        self.lang = False
        self.has_main = self.has_nav = self.has_viewport = self.has_title = False
        self.h1 = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = dict(attrs)
        if tag == "html" and a.get("lang"):
            self.lang = True
        if tag == "main":
            self.has_main = True
        if tag == "nav" and a.get("aria-label"):
            self.has_nav = True
        if tag == "meta" and a.get("name") == "viewport":
            self.has_viewport = True
        if tag == "title":
            self.has_title = True
        if tag == "h1":
            self.h1 += 1
        if a.get("id"):
            self.ids.add(a["id"] or "")
        for key in ("href", "src"):
            if a.get(key):
                self.links.append(a[key] or "")
        if tag not in VOID:
            self.stack.append(tag)

    def handle_endtag(self, tag: str) -> None:
        if tag in VOID:
            return
        if not self.stack or self.stack[-1] != tag:
            self.errors.append(f"unexpected </{tag}> (open: {self.stack[-3:]})")
            if tag in self.stack:
                while self.stack and self.stack.pop() != tag:
                    pass
            return
        self.stack.pop()


def check() -> list[str]:
    problems: list[str] = []
    parsed: dict[str, PageParser] = {}
    for name in REQUIRED:
        path = DOCS / name
        if not path.is_file():
            problems.append(f"missing page {name}")
            continue
        text = path.read_text(encoding="utf-8")
        if not text.startswith("<!DOCTYPE html>"):
            problems.append(f"{name}: missing doctype")
        p = PageParser()
        p.feed(text)
        parsed[name] = p
        problems += [f"{name}: {e}" for e in p.errors]
        if p.stack:
            problems.append(f"{name}: unclosed tags {p.stack}")
        for flag, label in [
            (p.lang, "html lang"),
            (p.has_main, "<main>"),
            (p.has_nav, "labelled <nav>"),
            (p.has_viewport, "viewport meta"),
            (p.has_title, "<title>"),
        ]:
            if not flag:
                problems.append(f"{name}: missing {label}")
        if p.h1 != 1:
            problems.append(f"{name}: expected exactly one <h1>, found {p.h1}")
    for name, p in parsed.items():
        for link in p.links:
            if link.startswith(("http://", "https://", "mailto:")):
                continue
            target, _, frag = link.partition("#")
            target_name = target or name
            if not (DOCS / target_name).exists():
                problems.append(f"{name}: broken link {link}")
            elif frag and target_name in parsed and frag not in parsed[target_name].ids:
                problems.append(f"{name}: missing anchor {link}")
    for asset in ("assets/style.css", "assets/site.js"):
        if not (DOCS / asset).is_file():
            problems.append(f"missing {asset}")
    return problems


def main() -> int:
    problems = check()
    for p in problems:
        print(p)
    print("documentation OK" if not problems else f"{len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
