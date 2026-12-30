"""Markdown post-processing and document assembly."""

from __future__ import annotations

import itertools
import re
from collections import Counter
from collections.abc import Sequence
from datetime import datetime
from typing import Any
from urllib.parse import unquote

from pdfmd import __version__
from pdfmd.utils.text import normalise, strip_markdown, words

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
    md = _HEADING_BOLD.sub(lambda m: f"{m[1]} {m[2]}" if "**" not in m[2] else m[0], md)
    md = _HEADING_TRAIL.sub(r"\1", md)
    md = fix_numbered_lists(md)
    md = "\n".join(line.rstrip() for line in md.splitlines())
    md = _space_headings(md)
    md = _tighten_lists(md)
    md = re.sub(r"\n{3,}", "\n\n", md)
    return md.strip()


_LIST_ITEM = re.compile(r"^\s*(?:[-*+]|\d{1,3}[.)])\s+\S")


def _code_lines(lines: Sequence[str]) -> set[int]:
    """Indices of lines inside (or delimiting) fenced code blocks."""
    inside: set[int] = set()
    fence = ""
    for i, line in enumerate(lines):
        match = re.match(r"^\s*(`{3,}|~{3,})", line)
        if fence:
            inside.add(i)
            if match and match.group(1).startswith(fence):
                fence = ""
        elif match:
            fence = match.group(1)
            inside.add(i)
    return inside


def _space_headings(md: str) -> str:
    """Ensure a blank line before and after every ATX heading."""
    out: list[str] = []
    lines = md.splitlines()
    code = _code_lines(lines)
    for i, line in enumerate(lines):
        if i not in code and re.match(r"^#{1,6}\s", line):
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


def is_table_separator(line: str) -> bool:
    return bool(_TABLE_SEPARATOR.match(line))


def count_tables(md: str) -> int:
    return len(_TABLE_SEPARATOR.findall(md))


def heading_lines(md: str) -> list[tuple[int, str]]:
    out = []
    lines = md.splitlines()
    code = _code_lines(lines)
    for i, line in enumerate(lines):
        m = re.match(r"^(#{1,6})\s+(.*)$", line)
        if m and i not in code:
            out.append((len(m.group(1)), m.group(2).strip()))
    return out


_LINK = re.compile(r"(?<!!)\[((?:[^\[\]]|\[[^\[\]]*\])*)\]\(((?:[^()\s]|\([^()\s]*\))+)\)")
_BARE_URI = re.compile(r"[a-z][a-z0-9+.\-]*:[^\s<>\[\]|]+", re.I)


# Encoded reserved characters: "a%2Fb" and "a/b" are different addresses.
_RESERVED_ESCAPE = re.compile(r"(%(?:2[1346-7A-CF]|25|3[ABDF]|40|5[BD]))", re.I)


def canonical_uri(uri: str) -> str:
    """Comparable form: ``Foo_(bar)`` equals ``Foo_%28bar%29``; reserved escapes stay."""
    parts = _RESERVED_ESCAPE.split(uri.strip())
    return "".join(p.upper() if i % 2 else unquote(p) for i, p in enumerate(parts))


_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def link_targets(md: str) -> set[str]:
    """Canonical targets of all Markdown links plus URIs that are visible as plain text."""
    targets = {canonical_uri(m.group(2)) for m in _LINK.finditer(md)}
    bare = _LINK.sub(lambda m: m.group(1), md)
    for match in _BARE_URI.finditer(bare):
        targets |= {canonical_uri(match.group()), canonical_uri(match.group().rstrip(".,;:!?)*_"))}
    # Markdown viewers turn a visible e-mail address into a link as well.
    targets |= {"mailto:" + address for address in _EMAIL.findall(bare)}
    return targets


def _merge_split_anchors(
    anchors: Sequence[Sequence[Any]],
) -> list[tuple[str, str, tuple[str, ...]]]:
    """Join neighbouring anchors with one target: a link wrapped over several lines."""
    merged: list[tuple[str, str, tuple[str, ...]]] = []
    for uri, text, *rest in anchors:
        before = tuple(rest[0]) if rest else ()
        if merged and merged[-1][0] == uri and text and merged[-1][1]:
            tail = words(merged[-1][1])[-4:]
            if before and list(before)[-len(tail) :] == tail:
                merged[-1] = (uri, f"{merged[-1][1]} {text}", merged[-1][2])
                continue
        merged.append((uri, text, before))
    return merged


def _find_anchor(md: str, text: str, before: tuple[str, ...]) -> tuple[int, int] | None:
    """Locate an anchor as whole words, outside links, comments and code.

    When the text occurs more than once, the occurrence whose preceding words
    match those in the PDF wins.
    """
    protected = [m.span() for m in re.finditer(r"<!--.*?-->|^```.*?^```", md, re.M | re.S)]
    protected += [m.span() for m in _LINK.finditer(md)]
    protected += [m.span() for m in re.finditer(r"!\[[^\]]*\]\([^)]*\)", md)]  # images
    pattern = r"\s+".join(re.escape(part) for part in text.split())
    pattern = (r"(?<!\w)" if text[0].isalnum() else "") + pattern
    pattern += r"(?!\w)" if text[-1].isalnum() else ""
    best: tuple[int, int] | None = None
    best_score = -1
    for match in re.finditer(pattern, md):
        if any(a < match.end() and match.start() < b for a, b in protected):
            continue
        preceding = words(strip_markdown(md[max(0, match.start() - 120) : match.start()]))
        score = 0
        for left, right in zip(reversed(before), reversed(preceding), strict=False):
            if left != right:
                break
            score += 1
        if score > best_score:
            best, best_score = match.span(), score
    return best


def restore_links(md: str, anchors: Sequence[Sequence[Any]]) -> tuple[str, list[str], list[str]]:
    """Make the page's URI links match the PDF.

    ``anchors`` holds ``(uri, anchor text[, preceding words])`` taken from the PDF.
    Links the engine put on the wrong text (it may link a whole paragraph to its
    first target) are unwrapped first. Every missing link is then attached to its
    exact anchor text; nothing is invented.

    Returns ``(markdown, restored_uris, unresolved_uris)``.
    """
    merged = _merge_split_anchors(anchors)
    expected: dict[str, set[str]] = {}
    for uri, text, _ in merged:
        expected.setdefault(canonical_uri(uri), set()).add(" ".join(words(text)))
    # Text such as "here" that belongs to several targets is always placed by context.
    owners: dict[str, set[str]] = {}
    for target, labels in expected.items():
        for label in labels:
            owners.setdefault(label, set()).add(target)
    original = md
    kept: Counter[tuple[str, str]] = Counter()

    def unwrap(match: re.Match[str]) -> str:
        texts = expected.get(canonical_uri(match.group(2)))
        label = " ".join(words(strip_markdown(match.group(1))))
        if texts is None or not any(texts):
            return match.group()
        if label in texts and len(owners[label]) == 1:
            kept[canonical_uri(match.group(2)), label] += 1
            return match.group()
        return match.group(1)

    md = _LINK.sub(unwrap, md)
    restored: list[str] = []
    unresolved: list[str] = []
    for uri, text, before in merged:
        key = (canonical_uri(uri), " ".join(words(text)))
        if kept[key]:
            kept[key] -= 1
            continue
        if text == uri and canonical_uri(uri) in link_targets(md):
            continue  # a visible URL is already a link in Markdown viewers
        span = _find_anchor(md, text, before) if len(text) >= 2 else None
        if span is not None:
            target = uri.replace("(", "%28").replace(")", "%29").replace(" ", "%20")
            target = target.replace("|", "%7C")  # would split a table cell
            md = f"{md[: span[0]]}[{md[span[0] : span[1]]}]({target}){md[span[1] :]}"
            restored.append(uri)
        elif canonical_uri(uri) not in link_targets(md):
            unresolved.append(uri)
    if md == original:
        restored = []  # the engine's links were right already
    return md, restored, unresolved


# ---- table rows ------------------------------------------------------------------


def row_cells(line: str) -> list[str]:
    return re.split(r"(?<!\\)\|", line.strip().removeprefix("|").removesuffix("|"))


def malformed_table_rows(md: str) -> list[tuple[int, str, int]]:
    """``(line index, line, table width)`` of rows with more cells than the separator row."""
    out: list[tuple[int, str, int]] = []
    width = 0
    lines = md.splitlines()
    for i, line in enumerate(lines):
        if not line.lstrip().startswith("|"):
            width = 0
        elif _TABLE_SEPARATOR.match(line):
            width = len(row_cells(line))
            header = lines[i - 1] if i else ""
            if header.lstrip().startswith("|") and len(row_cells(header)) > width:
                out.append((i - 1, header, width))
        elif width and len(row_cells(line)) > width:
            out.append((i, line, width))
    return out


def _letters(text: str) -> Counter[str]:
    text = strip_markdown(re.sub(r"<br\s*/?>", " ", text))
    return Counter("".join(normalise(text).replace("-", "").split()))


def _respaced(line: str, printed: Sequence[str]) -> str:
    """The line with the spaces of the ``printed`` words; parsers place some wrongly."""
    wanted = "".join(normalise(line).split())
    for start, first in enumerate(printed):
        if not wanted.startswith(first):
            continue
        seen = ""
        for end in range(start, len(printed)):
            seen += printed[end]
            if seen == wanted:
                return " ".join(printed[start : end + 1])
            if not wanted.startswith(seen):
                break
    return line


def join_merged_cells(
    md: str, tables: Sequence[Sequence[Sequence[str | None]]], printed: Sequence[str] = ()
) -> str:
    """Put the text of a merged cell back into one cell.

    The engine cuts such a text where the column lines would run, even inside a
    word. The independent parser returns it whole, with ``None`` for the
    positions it covers. A row is changed only when both have the same letters.
    ``printed`` holds the words of the page in reading order.
    """
    printed = [normalise(word) for word in printed]
    wanted: list[list[str]] = []
    for table in tables:
        for row in table:
            if None in row and any((c or "").strip() for c in row):
                wanted.append([(c or "").strip() for c in row if (c or "").strip()])
    if not wanted:
        return md
    lines = md.splitlines()
    for i, line in enumerate(lines):
        if not line.lstrip().startswith("|") or _TABLE_SEPARATOR.match(line):
            continue
        cells = row_cells(line)
        letters = [_letters(c) for c in cells]
        for texts in wanted:
            joined = list(cells)
            at = 0
            for text in texts:
                target, have, first = _letters(text), Counter[str](), -1
                while at < len(cells) and have != target:
                    if letters[at]:
                        have += letters[at]
                        if first < 0:
                            first = at
                        else:
                            bold = all(
                                c.strip().startswith("**") for c in (joined[first], cells[at])
                            )
                            whole = "<br>".join(
                                _respaced(t.strip(), printed)
                                for t in text.splitlines()
                                if t.strip()
                            )
                            whole = whole.replace("|", "\\|")
                            joined[first] = f"**{whole}**" if bold else whole
                            joined[at] = ""
                    at += 1
                if have != target:
                    break
            else:
                if joined != cells and not any(letters[at:]):
                    lines[i] = "|" + "|".join(joined) + "|"
                    break
    return "\n".join(lines)


def repair_table_rows(md: str, tables: Sequence[Sequence[Sequence[str | None]]]) -> str:
    """Escape literal ``|`` in cells that split a row into too many cells.

    A row is replaced only when the independent parser returned a row with the
    same text and the right number of cells, and only
    if that row is unambiguous.
    """
    bad = malformed_table_rows(md)
    if not bad:
        return md

    def key(text: str) -> str:
        text = strip_markdown(re.sub(r"<br\s*/?>", " ", text))
        return "".join(normalise(text).replace("|", "").replace("\\", "").split())

    known: dict[tuple[str, int], set[tuple[str, ...]]] = {}
    for table in tables:
        for row in table:
            cells = tuple(" ".join((c or "").split()) for c in row)
            if any("|" in c for c in cells):
                known.setdefault((key("".join(cells)), len(cells)), set()).add(cells)
    lines = md.splitlines()
    for index, line, width in bad:
        candidates = known.get((key(line), width), set())
        if len(candidates) == 1:
            escaped = [c.replace("|", "\\|") for c in next(iter(candidates))]
            lines[index] = "|" + "|".join(escaped) + "|"
    return "\n".join(lines)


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


MAX_TITLE_LENGTH = 300
_PLACEHOLDER_TITLES = {"(anonymous)", "anonymous", "untitled", "(untitled)", "unspecified"}


def clean_title(title: str | None) -> str | None:
    """One-line title of sane length, or ``None`` for empty and placeholder titles."""
    flat = " ".join(_single_line(title or "").split())
    if flat.casefold() in _PLACEHOLDER_TITLES:
        return None
    if len(flat) > MAX_TITLE_LENGTH:
        flat = flat[: MAX_TITLE_LENGTH - 1].rstrip() + "…"
    return flat or None


def _single_line(value: str) -> str:
    """Replace control characters and line separators, which are invalid in YAML strings."""
    return re.sub(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]+", " ", value)


def _yaml_str(value: str) -> str:
    value = _single_line(value)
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
        f"title: {_yaml_str(title or re.sub(r'(?i)[.]pdf$', '', source_name))}",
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
