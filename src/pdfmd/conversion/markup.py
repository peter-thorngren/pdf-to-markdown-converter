"""Repairs of the engine's headings, emphasis and flattened columns.

Like :mod:`pdfmd.conversion.cleanup`, every repair is checked against the text
layer of the page: it moves or removes markup, and never adds words.
"""

from __future__ import annotations

import itertools
import re

from pdfmd.conversion.cleanup import PageText, fix_highlights
from pdfmd.conversion.markdown import is_table_separator, row_cells
from pdfmd.conversion.ocr import Box, OcrLine, OcrWord
from pdfmd.conversion.ocr_layout import whitespace_table

_MARKS = re.compile(r"\*\*|(?<!\w)_|_(?!\w)|</?u>|<br>")


def _plain(text: str) -> str:
    return _MARKS.sub(" ", text)


def _compact(text: str) -> str:
    return "".join(_plain(text).split())


# ---- emphasis --------------------------------------------------------------------


def _tidy_bold(text: str) -> str:
    """``**one ** **two**`` becomes ``**one two**``; the marks must touch the words."""
    if "***" in text:
        return text
    parts = re.split(r"(?<!\\)\*\*", text)
    if len(parts) < 3 or len(parts) % 2 == 0:
        return text
    for i in range(1, len(parts), 2):
        inner = parts[i].strip()
        if not inner:
            parts[i - 1], parts[i] = parts[i - 1] + parts[i], ""
            continue
        left, right = parts[i].split(inner)[0], parts[i][parts[i].rindex(inner[-1]) + 1 :]
        parts[i - 1] += left
        parts[i], parts[i + 1] = inner, right + parts[i + 1]
    out, bold = parts[0], ""
    for i in range(1, len(parts), 2):
        bold = f"{bold}{parts[i]}"
        gap = parts[i + 1]
        last = i + 2 >= len(parts)
        if not last and gap and not gap.strip() and bold and parts[i + 2]:
            bold += " "
            continue
        out += (f"**{bold}**" if bold else "") + gap
        bold = ""
    return out


def _join_fragments(line: str, vocabulary: set[str]) -> str:
    """``**S** tund`` is one word when the page says so."""

    def bare(token: str) -> str:
        return re.sub(r"^\W+|\W+$", "", _MARKS.sub("", token))

    tokens = line.split(" ")
    out: list[str] = []
    i = 0
    while i < len(tokens):
        count = 1
        for n in (2, 3, 4):
            group = tokens[i : i + n]
            clean = [_MARKS.sub("", t) for t in group]
            if len(group) < n or not all(clean):
                break
            touching = all(a[-1].isalpha() and b[0].isalpha() for a, b in itertools.pairwise(clean))
            if not touching:
                break
            known = [bare(t) in vocabulary for t in group]
            if not all(known) and bare("".join(clean)) in vocabulary:
                count = n
                break
        out.append("".join(tokens[i : i + count]))
        i += count
    return " ".join(out)


def _fix_emphasis(md: str, page: PageText) -> str:
    vocabulary = {re.sub(r"^\W+|\W+$", "", w.text) for w in page.words}
    lines = md.splitlines()
    for i, line in enumerate(lines):
        if not line.strip() or line.startswith("<!--") or is_table_separator(line):
            continue
        cells = re.split(r"(?<!\\)\|", line) if line.lstrip().startswith("|") else [line]
        tidy = "|".join(_tidy_bold(cell) for cell in cells)
        lines[i] = _join_fragments(tidy, vocabulary) if vocabulary else tidy
    return "\n".join(lines)


# ---- headings --------------------------------------------------------------------


def _fix_headings(md: str, page: PageText) -> str:
    """Correct the space after ``##``, sentences set as headings, and a cover title."""
    bold = "".join(_compact(line) for line in page.bold_lines)
    titles = {
        "".join(_compact(t) for t in page.titles[a:b])
        for a in range(len(page.titles))
        for b in range(a + 1, min(a + 4, len(page.titles)) + 1)
    }
    lines = md.splitlines()
    has_title = any(line.startswith("# ") for line in lines)
    for i, source in enumerate(lines):
        line = re.sub(r"^(#{2,6})(?=[^#\s])", r"\1 ", source)
        lines[i] = line
        heading = re.match(r"^#{1,6}\s+(.*)$", line)
        if heading:
            text = heading[1].strip()
            bare = _plain(text).strip()
            sentence = bare.endswith((";", ",")) or (
                bare.endswith(".") and not bare.endswith("..") and len(bare.split()) >= 4
            )
            if sentence and not bare[:1].isdigit():
                plain = text.replace("**", "")
                lines[i] = f"**{plain}**" if _compact(plain) in bold else plain
        elif titles and not line.startswith(("|", "<", ">", "-")) and _compact(line) in titles:
            lines[i] = f"{'##' if has_title else '#'} {line.replace('**', '')}"
            has_title = True
    return "\n".join(lines)


# ---- tables ----------------------------------------------------------------------


def _join_header_rows(md: str) -> str:
    """Join a table header that the engine cut in two rows inside a divided word."""
    lines = md.splitlines()
    for i in range(1, len(lines) - 1):
        if not is_table_separator(lines[i]) or not lines[i + 1].lstrip().startswith("|"):
            continue
        head, below = row_cells(lines[i - 1]), row_cells(lines[i + 1])
        if len(head) != len(below) or not any(
            re.search(r"[^\W\d_]-$", _plain(a).strip()) and _plain(b).strip()[:1].islower()
            for a, b in zip(head, below, strict=True)
        ):
            continue
        joined = [f"{a}<br>{b}" if a and b else a or b for a, b in zip(head, below, strict=True)]
        lines[i - 1] = "|" + "|".join(joined) + "|"
        lines[i + 1] = ""
        following = i + 2
        if following < len(lines) and lines[following].lstrip().startswith("|"):
            del lines[i + 1]
            lines.append("")  # keeps the loop's range valid
    return "\n".join(lines)


def _is_lettered(table: str) -> bool:
    """Whether the first column only numbers the lines: then it is a list."""
    first = [row_cells(line)[0].strip() for line in table.splitlines()]
    numbers = [cell for cell in first if re.fullmatch(r"\w{1,2}[.)]", cell)]
    return len(numbers) >= len(first) - 1  # all rows but the separator


def _rebuild_columns(md: str, page: PageText) -> str:
    """Rebuild short columns without ruled lines that became one paragraph."""
    rows = page.rows()
    printed = ["".join(w.text for w in row).replace(" ", "") for row in rows]
    everything = "".join(printed)
    blocks = md.split("\n\n")
    for i, block in enumerate(blocks):
        if len(block.split()) < 6 or re.match(r"\s*(?:[|<>#`]|- |\d+[.)] )", block):
            continue
        wanted = _compact(block)
        run = None
        for start in range(len(printed)):
            if not wanted.startswith(printed[start]):
                continue
            end, seen = start, ""
            while end < len(printed) and len(seen) < len(wanted):
                seen += printed[end]
                end += 1
            if seen == wanted:
                run = rows[start:end]
                break
        if not run or len(run) < 3:
            continue
        lines = [
            OcrLine(
                [OcrWord(w.text, 100.0, Box(w.x0, w.y0, w.x1, w.y1)) for w in row],
                (row[0].y1 - row[0].y0) / 1.3,
            )
            for row in run
        ]
        table = whitespace_table(lines)
        if not table or _is_lettered(table):
            continue
        blocks[i] = table
        before = _compact(blocks[i - 1]) if i else ""
        if before and wanted.startswith(before) and everything.count(before) == 1:
            blocks[i - 1] = ""  # the engine gave the first cell twice
    return "\n\n".join(block for block in blocks if block)


def fix_markup(md: str, page: PageText | None) -> str:
    """Apply the repairs of this module to the Markdown of one page."""
    if page is None or not md.strip() or "```" in md:
        return md
    md = _fix_emphasis(fix_highlights(md, page), page)
    md = _fix_headings(md, page)
    md = _join_header_rows(md)
    return _rebuild_columns(md, page)
