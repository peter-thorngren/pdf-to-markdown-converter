"""Markdown post-processing and document assembly."""

from __future__ import annotations

import itertools
import re
from collections.abc import Sequence
from datetime import datetime

from pdfmd import __version__
from pdfmd.utils.text import normalise

_HEADING_BOLD = re.compile(r"^(#{1,6})\s+\*\*(.+?)\*\*\s*$", re.M)
_HEADING_TRAIL = re.compile(r"^(#{1,6}\s+.*?)\s+$", re.M)
_NUMBERED_BULLET = re.compile(r"^(\s*)[-*+]\s+(\d{1,3})[.)]?\s+(\S.*)$")
_TABLE_SEPARATOR = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$", re.M)
PAGE_MARKER = "<!-- pdfmd:page {n} -->"
_LIGATURES = {"ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl", "ﬃ": "ffi", "ﬄ": "ffl"}


def postprocess(md: str) -> str:
    """Clean up engine output without changing its content."""
    for lig, rep in _LIGATURES.items():
        md = md.replace(lig, rep)
    md = _HEADING_BOLD.sub(r"\1 \2", md)
    md = _HEADING_TRAIL.sub(r"\1", md)
    md = fix_numbered_lists(md)
    md = "\n".join(line.rstrip() for line in md.splitlines())
    md = _space_headings(md)
    md = _tighten_lists(md)
    md = re.sub(r"\n{3,}", "\n\n", md)
    return md.strip()


_LIST_ITEM = re.compile(r"^\s*(?:[-*+]|\d{1,3}[.)])\s+\S")


def _space_headings(md: str) -> str:
    """Ensure a blank line before and after every ATX heading."""
    out: list[str] = []
    lines = md.splitlines()
    for i, line in enumerate(lines):
        if re.match(r"^#{1,6}\s", line):
            if out and out[-1].strip():
                out.append("")
            out.append(line)
            if i + 1 < len(lines) and lines[i + 1].strip():
                out.append("")
        else:
            out.append(line)
    return "\n".join(out)


def _tighten_lists(md: str) -> str:
    """Remove single blank lines between consecutive list items (tight lists)."""
    lines = md.splitlines()
    out: list[str] = []
    for i, line in enumerate(lines):
        if (
            not line.strip()
            and out
            and _LIST_ITEM.match(out[-1])
            and i + 1 < len(lines)
            and _LIST_ITEM.match(lines[i + 1])
        ):
            continue
        out.append(line)
    return "\n".join(out)


def fix_numbered_lists(md: str) -> str:
    """Turn bullet items like ``- 1 Step`` into ``1. Step`` for sequential runs."""
    lines = md.splitlines()
    i = 0
    while i < len(lines):
        match = _NUMBERED_BULLET.match(lines[i])
        if not match:
            i += 1
            continue
        run = [(i, match)]
        j = i + 1
        while j < len(lines):
            if not lines[j].strip():
                j += 1
                continue
            nxt = _NUMBERED_BULLET.match(lines[j])
            if not nxt or nxt.group(1) != match.group(1):
                break
            run.append((j, nxt))
            j += 1
        numbers = [int(m.group(2)) for _, m in run]
        sequential = all(b == a + 1 for a, b in itertools.pairwise(numbers))
        if len(run) >= 2 and sequential:
            for idx, m in run:
                lines[idx] = f"{m.group(1)}{m.group(2)}. {m.group(3)}"
        i = run[-1][0] + 1
    return "\n".join(lines)


def count_tables(md: str) -> int:
    return len(_TABLE_SEPARATOR.findall(md))


def heading_lines(md: str) -> list[tuple[int, str]]:
    out = []
    for line in md.splitlines():
        m = re.match(r"^(#{1,6})\s+(.*)$", line)
        if m:
            out.append((len(m.group(1)), m.group(2).strip()))
    return out


def restore_links(md: str, anchors: Sequence[tuple[str, str]]) -> tuple[str, list[str], list[str]]:
    """Re-attach URI links lost by the engine.

    Returns ``(markdown, restored_uris, unresolved_uris)``. A link is restored
    only when its exact anchor text (taken from the PDF) is found in the page
    Markdown and is not already part of a link; nothing is invented.
    """
    restored: list[str] = []
    unresolved: list[str] = []
    for uri, anchor in anchors:
        if uri in md:
            continue
        if anchor and len(anchor) >= 2:
            pattern = re.compile(r"(?<!\[)" + re.escape(anchor) + r"(?!\]\()")
            replacement = f"[{anchor}]({uri})"
            new_md, n = pattern.subn(replacement.replace("\\", "\\\\"), md, count=1)
            if n:
                md = new_md
                restored.append(uri)
                continue
        unresolved.append(uri)
    return md, restored, unresolved


def table_to_markdown(rows: Sequence[Sequence[str | None]]) -> str:
    width = max(len(r) for r in rows)

    def cell(value: str | None) -> str:
        return " ".join(normalise(value or "").split()).replace("|", "\\|")

    norm = [[cell(c) for c in r] + [""] * (width - len(r)) for r in rows]
    lines = ["| " + " | ".join(norm[0]) + " |", "|" + "|".join(["---"] * width) + "|"]
    lines += ["| " + " | ".join(r) + " |" for r in norm[1:]]
    return "\n".join(lines)


def plain_text_to_markdown(text: str) -> str:
    """Convert plain extracted text into Markdown paragraphs (no structure guessed)."""
    paragraphs: list[str] = []
    current: list[str] = []
    for raw in normalise(text).splitlines():
        line = raw.strip()
        if not line:
            if current:
                paragraphs.append(" ".join(current))
                current = []
            continue
        current.append(line)
        if line.endswith((".", "!", "?", ":")):
            paragraphs.append(" ".join(current))
            current = []
    if current:
        paragraphs.append(" ".join(current))
    return "\n\n".join(_escape_leading(p) for p in paragraphs)


def _escape_leading(paragraph: str) -> str:
    # Avoid accidental headings/lists from plain text that starts with # or -.
    if paragraph[:1] in {"#", ">"}:
        return "\\" + paragraph
    return paragraph


def assemble(pages: Sequence[tuple[int, str]], *, page_markers: bool) -> str:
    parts = []
    for number, md in pages:
        if page_markers:
            parts.append(PAGE_MARKER.format(n=number))
        if md.strip():
            parts.append(md.strip())
    return "\n\n".join(parts).strip() + "\n"


def _yaml_str(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def render_converted_document(
    *,
    body: str,
    title: str | None,
    source_name: str,
    source_key: str,
    drive_file_id: str | None,
    generated: datetime,
    assessment: str,
    report_relpath: str,
    partial: bool,
    page_count: int,
) -> str:
    """Wrap the converted body with provenance front matter."""
    fm = [
        "---",
        f"title: {_yaml_str(title or source_name.removesuffix('.pdf'))}",
        f"source_file: {_yaml_str(source_name)}",
    ]
    if drive_file_id:
        fm.append(f"google_drive_file_id: {_yaml_str(drive_file_id)}")
    fm += [
        f"pdfmd_source_key: {source_key}",
        f"pages: {page_count}",
        f"converted_at: {_yaml_str(generated.isoformat(timespec='seconds'))}",
        f"converter: {_yaml_str('pdfmd ' + __version__)}",
        f"quality_assessment: {_yaml_str(assessment)}",
        f"quality_report: {_yaml_str(report_relpath)}",
        "---",
        "",
    ]
    banner = ""
    if partial:
        banner = (
            "> [!WARNING]\n"
            "> **Partial conversion.** This document failed automated quality checks. "
            "Some content may be missing or incorrect. See the conversion quality report: "
            f"`{report_relpath}`.\n\n"
        )
    return "\n".join(fm) + "\n" + banner + body
