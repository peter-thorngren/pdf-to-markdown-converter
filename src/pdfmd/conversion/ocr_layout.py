"""Turn OCR lines into Markdown.

Tesseract returns words with positions and a size per line. That is enough to
recover headings, lists, paragraphs, divided words, tables of contents and simple
tables whose columns are separated by white space.
"""

from __future__ import annotations

import itertools
import re
import statistics
from collections import Counter
from collections.abc import Collection, Sequence
from dataclasses import dataclass

from pdfmd.conversion.cleanup import join_hyphen, nested_entries
from pdfmd.conversion.markdown import table_to_markdown
from pdfmd.conversion.ocr import OcrLine, OcrResult, OcrWord

# How Tesseract tends to read round and square bullets.
_BULLET_READINGS = {"e", "o", "«", "»", "°", "·", "¢", "+", "s", "©"}
_DASHES = re.compile(r"^[-–—=•*~]{1,3}$")
_NUMBERED = re.compile(r"^\d{1,2}[.)]$")
_SECTION = re.compile(r"^(\d{1,2}(?:\.\d{1,2})*)\.?\s+[^\W\d]")
_COLUMN_GAP = 1.4  # in line sizes; a space between words is about 0.3


def body_size(results: Sequence[OcrResult]) -> float:
    """The most common line size, weighted by the amount of text."""
    weights: Counter[float] = Counter()
    for result in results:
        for line in result.lines:
            weights[round(line.size * 2) / 2] += len(line.text)
    return weights.most_common(1)[0][0] if weights else 0.0


def join_lines(lines: Sequence[str], hyphenated: Collection[str] = ()) -> str:
    """Join wrapped lines and undo the division of words at line ends."""
    out = ""
    for line in lines:
        if re.search(r"[^\W\d_]{2}[-‐¬]$", out) and re.match(r"[^\W_]", line):
            left, right = out[:-1].rsplit(maxsplit=1)[-1], line.split()[0]
            joined = join_hyphen(left, right, hyphenated)
            out = out[: -len(left) - 1] + joined + line[len(right) :]
        else:
            out = f"{out} {line}" if out else line
    return out


# ---- lines -----------------------------------------------------------------------


def _without_specks(line: OcrLine) -> OcrLine:
    """Drop rules and dots that were read as punctuation between the words."""
    words = [
        w
        for i, w in enumerate(line.words)
        if any(c.isalnum() for c in w.text)
        or (w.text.strip("|_[]") and (i == 0 or len(w.text) > 3 or w.confidence >= 85))
    ]
    return OcrLine(words, line.size, line.paragraph)


def _segments(line: OcrLine) -> list[list[OcrWord]]:
    """Parts of a line that are separated by the space between two columns."""
    parts = [[line.words[0]]]
    for word in line.words[1:]:
        if word.box.x0 - parts[-1][-1].box.x1 > _COLUMN_GAP * line.size:
            parts.append([])
        parts[-1].append(word)
    return parts


def _text(words: Sequence[OcrWord]) -> str:
    return " ".join(w.text for w in words)


def _printed_rows(lines: Sequence[OcrLine]) -> list[OcrLine]:
    """Join the pieces of one printed row when all of them are short columns.

    Tesseract often returns the columns of a table one after the other.
    """
    rows: list[OcrLine] = []
    for line in sorted(lines, key=lambda ln: (ln.box.y0 + ln.box.y1) / 2):
        box = line.box
        for row in rows[-3:]:
            other = row.box
            shared = min(box.y1, other.y1) - max(box.y0, other.y0)
            if shared > 0.6 * min(box.y1 - box.y0, other.y1 - other.y0):
                row.words = sorted([*row.words, *line.words], key=lambda w: w.box.x0)
                break
        else:
            rows.append(OcrLine(list(line.words), line.size, line.paragraph))
    return rows


# ---- tables and contents ---------------------------------------------------------


def _contents(rows: Sequence[OcrLine]) -> str | None:
    """A table of contents: section titles with a page number at the right edge."""
    entries: list[tuple[str, str]] = []
    pending = ""
    for row in rows:
        *title, last = row.words
        number = last.text.strip(".")
        gap = last.box.x0 - title[-1].box.x1 if title else 0.0
        text = f"{pending} {_text(title)}".strip(" .")
        if title and number.isdigit() and gap > _COLUMN_GAP * row.size:
            entries.append((text, number))
            pending = ""
        else:
            pending = f"{text} {last.text}".strip()
    numbered = sum(1 for title, _ in entries if _SECTION.match(title))
    pages = [int(page) for _, page in entries]
    rising = sum(1 for a, b in itertools.pairwise(pages) if b >= a)
    if len(entries) < 4 or numbered < len(entries) / 2 or rising < (len(pages) - 1) * 0.7:
        return None
    out = nested_entries(entries)
    return f"{out}\n\n{pending}" if pending else out


def _table(rows: Sequence[OcrLine], hyphenated: Collection[str]) -> str | None:
    """A Markdown table when the same white columns run through all rows."""
    pieces = [_segments(row) for row in rows]
    columns: list[tuple[float, float]] = []
    for x0, x1 in sorted((p[0].box.x0, p[-1].box.x1) for row in pieces for p in row):
        if columns and x0 <= columns[-1][1]:
            columns[-1] = (columns[-1][0], max(columns[-1][1], x1))
        else:
            columns.append((x0, x1))
    if len(columns) < 2:
        return None
    full = sum(1 for row in pieces if row[0][0].box.x0 <= columns[0][1])
    typical = statistics.median(len(p) for row in pieces for p in row)
    if full > 0.6 * len(pieces) and typical > 3:
        return None  # running text in columns
    table: list[list[list[str]]] = []
    for row in pieces:
        cells: list[list[str]] = [[] for _ in columns]
        for piece in row:
            x0 = piece[0].box.x0
            index = next(i for i, (a, b) in enumerate(columns) if a <= x0 <= b)
            cells[index].append(_text(piece))
        if table and not cells[0]:  # a wrapped line belongs to the row above
            for above, cell in zip(table[-1], cells, strict=True):
                above.extend(cell)
        else:
            table.append(cells)
    filled = sum(1 for row_cells in table if sum(1 for c in row_cells if c) >= 2)
    if len(table) < 3 or filled < len(table) * 0.7:
        return None
    return table_to_markdown([[join_lines(c, hyphenated) for c in r] for r in table])


def _tabular_runs(rows: Sequence[OcrLine]) -> list[tuple[int, int]]:
    """Ranges of rows that have several columns, with the wrapped lines of their cells."""
    runs: list[tuple[int, int]] = []
    start: int | None = None
    columns: set[int] = set()
    for i, row in enumerate(rows):
        bullet = _DASHES.match(row.words[0].text) or _NUMBERED.match(row.words[0].text)
        begins = {round(part[0].box.x0) for part in _segments(row)}
        if len(begins) >= 2 and not bullet:
            start = i if start is None else start
            columns |= begins
            continue
        x = min(begins)
        wrapped = any(abs(x - c) <= 3 for c in columns) and x > min(columns, default=x) + 3
        if start is not None and not wrapped:
            runs.append((start, i))
            start, columns = None, set()
    if start is not None:
        runs.append((start, len(rows)))
    return [(a, b) for a, b in runs if b - a >= 3]


# ---- running text ----------------------------------------------------------------


@dataclass
class _Block:
    lines: list[str]
    prefix: str = ""
    heading: int = 0
    text_x: float = 0.0

    def render(self, hyphenated: Collection[str]) -> str:
        text = join_lines(self.lines, hyphenated)
        if self.heading:
            return "#" * self.heading + " " + text
        if not self.prefix and text[:1] in {"#", ">", "|"}:
            return "\\" + text
        return self.prefix + text


def _forced_break(previous: OcrLine, line: OcrLine, lines: Sequence[OcrLine]) -> bool:
    """Whether the first word would have fitted on the previous line.

    A new line that was not needed for lack of space starts a new paragraph.
    """
    if previous.words[-1].text.endswith("-"):
        return False
    start = previous.box.x0
    ends = sorted(
        ln.box.x1 for ln in lines if abs(ln.box.x0 - start) < 2.5 * line.size and len(ln.words) >= 5
    )
    right = ends[int(len(ends) * 0.75)] if ends else max(ln.box.x1 for ln in lines)
    word = line.words[0].box
    return previous.box.x1 + (word.x1 - word.x0) + 0.6 * line.size < right


def _marker(line: OcrLine) -> tuple[str, int, float] | None:
    """``(marker, number of words it takes, gap)`` when the line may be a list item."""
    count = 0
    while count < len(line.words) - 1 and _DASHES.match(line.words[count].text):
        count += 1
    if count:
        gap = line.words[count].box.x0 - line.words[count - 1].box.x1
        return "- ", count, gap
    if len(line.words) < 2:
        return None
    first = line.words[0]
    gap = line.words[1].box.x0 - first.box.x1
    if _NUMBERED.match(first.text) and gap > 0.25 * line.size:
        return first.text.replace(")", ".") + " ", 1, gap
    if first.text in _BULLET_READINGS and gap > 0.4 * line.size:
        return "- ", 1, gap
    return None


def _heading_level(line: OcrLine, body: float) -> int:
    """1-6 for a heading, 0 for normal text."""
    text = line.text
    letters = sum(c.isalpha() for c in text)
    if not body or letters < 3 or len(text.split()) > 14 or text.endswith((".", ",", ";", ":")):
        return 0
    ratio = line.size / body
    number = _SECTION.match(text)
    if number and "." in number[1] and ratio >= 0.95 and re.search(r"\s[A-ZÀ-Þ]", text):
        return min(6, number[1].count(".") + 2)
    if ratio >= 1.8:
        return 1
    if ratio >= 1.4 or (number and ratio >= 1.2):
        return 2
    return 3 if ratio >= 1.2 else 0


def _running_text(lines: Sequence[OcrLine], body: float, hyphenated: Collection[str]) -> list[str]:
    marks = [_marker(line) for line in lines]
    # A letter such as "e" or "o" is a bullet only if several lines start alike.
    starts = Counter(round(line.box.x0 / 4) for line, m in zip(lines, marks, strict=True) if m)
    blocks: list[_Block] = []
    previous: OcrLine | None = None
    for line, mark in zip(lines, marks, strict=True):
        box = line.box
        near = round(box.x0 / 4)
        repeated = sum(starts[near + d] for d in (-1, 0, 1)) >= 2
        certain = bool(mark) and bool(_DASHES.match(line.words[0].text))
        if mark and (repeated or (certain and mark[2] > 0.4 * line.size)):
            content = line.words[mark[1] :]
            blocks.append(_Block([_text(content)], mark[0], text_x=content[0].box.x0))
            previous = line
            continue
        level = _heading_level(line, body)
        joined = False
        if previous is not None and blocks:
            block = blocks[-1]
            gap = box.y0 - previous.box.y1
            close = -line.size < gap < 0.9 * line.size
            first = line.words[0].text[:1]
            forced = _forced_break(previous, line, lines)
            unfinished = first.islower() and not previous.text.endswith((".", ":", "!", "?"))
            related = line.paragraph == previous.paragraph or unfinished
            if block.prefix:
                aligned = abs(box.x0 - block.text_x) <= line.size
                joined = close and not level and aligned and not forced and related
            elif level or block.heading:
                joined = (
                    level == block.heading
                    and line.paragraph == previous.paragraph
                    and not _SECTION.match(line.text)
                )
            else:
                joined = close and not forced and related
        if joined:
            blocks[-1].lines.append(line.text)
        else:
            blocks.append(_Block([line.text], heading=level))
        previous = line
    return [block.render(hyphenated) for block in blocks]


def page_to_markdown(result: OcrResult, body: float, hyphenated: Collection[str] = ()) -> str:
    """Markdown for one page that was read by OCR."""
    lines = [line for line in map(_without_specks, result.lines) if line.words]
    if not lines:
        return ""
    rows = _printed_rows(lines)
    tables: list[tuple[float, float, str]] = []
    for start, end in _tabular_runs(rows):
        part = rows[start:end]
        text = _contents(part) or _table(part, hyphenated)
        if text:
            tables.append((part[0].box.y0, part[-1].box.y1, text))

    blocks: list[str] = []
    pending: list[OcrLine] = []

    def flush() -> None:
        if pending:
            blocks.extend(_running_text(pending, body, hyphenated))
            pending.clear()

    for line in lines:
        middle = (line.box.y0 + line.box.y1) / 2
        index = next((i for i, (y0, y1, _) in enumerate(tables) if y0 <= middle <= y1), None)
        if index is None:
            pending.append(line)
        elif tables[index][2]:
            flush()
            blocks.append(tables[index][2])
            tables[index] = (*tables[index][:2], "")
    flush()
    return _join_blocks(blocks)


def _join_blocks(blocks: Sequence[str]) -> str:
    """Blank lines between blocks, none between the items of a list."""
    item = re.compile(r"^(- |\d{1,2}\. )")
    out = ""
    for block in blocks:
        tight = item.match(block) and item.match(out.rsplit("\n", 1)[-1])
        out += ("\n" if tight else "\n\n" if out else "") + block
    return out


def figure_to_markdown(result: OcrResult, hyphenated: Collection[str] = ()) -> str:
    """The labels of a figure as a quoted list, one item per label."""
    labels: dict[int, list[str]] = {}
    for line in result.lines:
        labels.setdefault(line.paragraph, []).append(line.text)
    items = [join_lines(lines, hyphenated) for lines in labels.values()]
    return "\n".join(f"> - {item}" for item in items)
