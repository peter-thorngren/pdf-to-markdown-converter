"""Turn OCR lines into Markdown.

Tesseract returns words with positions and a size per line. That is enough to
recover headings, lists, paragraphs, divided words, tables of contents and tables
whose columns are separated by white space. Ruled tables, pictures, bullets and bold
print were found in the image by :mod:`pdfmd.conversion.ocr_image`.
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
from pdfmd.conversion.ocr import BULLET, BULLET_READINGS, OcrLine, OcrResult, OcrWord
from pdfmd.conversion.ocr_image import Grid

FIGURE_MARKER = "<!-- pdfmd: text in the figure, read by local OCR (Tesseract, mean confidence {conf:.1f}%); verify against the original -->"

_DASHES = re.compile(r"^[-–—=•*~]{1,3}$")
_BOLD, _PLAIN = "\x01", "\x02"  # stand for ** until the lines are joined
_DASH_WORDS = frozenset("-–—")
_NUMBERED = re.compile(r"^\d{1,2}[.)]$")
_SECTION = re.compile(r"^(\d{1,2}(?:\.\d{1,2})*)\.?\s+[^\W\d]")
_COLUMN_GAP = 1.4  # in line sizes; a space between words is about 0.3


def body_size(results: Sequence[OcrResult]) -> float:
    """The most common line size, weighted by the amount of text."""
    weights: Counter[float] = Counter()
    for result in results:
        for line in result.lines:
            if not any(_cell_of(grid, line.words[0]) for grid in result.grids):
                weights[round(line.size * 2) / 2] += len(line.text)
    if not weights:
        return 0.0
    # Tesseract measures lines without tall letters a little smaller.
    near = {size: sum(weights[size + d] for d in (-0.5, 0, 0.5)) for size in list(weights)}
    return max(near, key=lambda size: (near[size], weights[size]))


def join_lines(lines: Sequence[str], hyphenated: Collection[str] = ()) -> str:
    """Join wrapped lines and undo the division of words at line ends."""
    out = ""
    for line in lines:
        if out.endswith(_PLAIN) and line.startswith(_BOLD):  # bold goes on
            out, line = out[:-1], line[1:]  # noqa: PLW2901
        bold_end = _PLAIN if out.endswith(_PLAIN) else ""  # bold up to the middle of a word
        if re.search(rf"[^\W\d_]{{2}}[-‐¬]{bold_end}$", out) and re.match(r"[^\W_]", line):
            out = out.removesuffix(_PLAIN)
            left, right = out[:-1].rsplit(maxsplit=1)[-1], line.split()[0]
            line = f"{right}{bold_end}{line[len(right) :]}"  # noqa: PLW2901
            joined = join_hyphen(left, right, hyphenated)
            out = out[: -len(left) - 1] + joined + line[len(right) :]
        else:
            out = f"{out} {line}" if out else line
    return out


def _marked(words: Sequence[OcrWord]) -> str:
    """Text of the words with marks around the bold ones."""
    out: list[str] = []
    for bold, group in itertools.groupby(words, key=lambda w: w.bold):
        text = _text(list(group))
        out.append(f"{_BOLD}{text}{_PLAIN}" if bold and re.search(r"\w{2}", text) else text)
    return " ".join(out)


def _with_emphasis(text: str) -> str:
    return re.sub(rf"{_BOLD}(.*?){_PLAIN}", r"**\1**", text, flags=re.S)


def _without_marks(text: str) -> str:
    return re.sub(rf"[{_BOLD}{_PLAIN}]", "", text)


# ---- lines -----------------------------------------------------------------------


def _without_specks(line: OcrLine) -> OcrLine:
    """Drop rules and dots that were read as punctuation between the words."""
    words = [
        w
        for i, w in enumerate(line.words)
        if any(c.isalnum() for c in w.text)
        or (w.text.strip("|_[]") and (i == 0 or len(w.text) > 3 or w.confidence >= 85))
        or (
            w.text in _DASH_WORDS
            and 0 < i < len(line.words) - 1
            and 0.2 <= (w.box.x1 - w.box.x0) / line.size <= 1.3
        )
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
        own = re.sub(r"\s*\S*[.…·_]{4,}.*$", "", _text(title))  # dots read as letters
        if pending and _SECTION.match(own):  # the page number above was not read
            entries.append((pending, ""))
            pending = ""
        text = f"{pending} {own}".strip(" .")
        dotted = len(own) < len(_text(title))
        if title and number.isdigit() and (dotted or gap > _COLUMN_GAP * row.size):
            entries.append((text, number))
            pending = ""
        else:
            pending = f"{text} {last.text}".strip(" .")
    numbered = sum(1 for title, _ in entries if _SECTION.match(title))
    pages = [int(page) for _, page in entries if page]
    rising = sum(1 for a, b in itertools.pairwise(pages) if b >= a)
    if len(pages) < 4 or numbered < len(entries) / 2 or rising < (len(pages) - 1) * 0.7:
        return None
    out = nested_entries(_with_section_dots(entries))
    return f"{out}\n\n{pending}" if pending else out


def _with_section_dots(entries: Sequence[tuple[str, str]]) -> list[tuple[str, str]]:
    """Correct ``21 Title`` between ``2`` and ``2.2``: a dot that was not read."""
    out: list[tuple[str, str]] = []
    chapter = 0
    for title, page in entries:
        number = re.match(r"^(\d+)((?:\.\d+)*)\.?(?=\s)", title)
        fixed = title
        if number and not number[2]:
            value = number[1]
            if chapter and value.startswith(str(chapter)) and int(value) > chapter + 1:
                fixed = f"{chapter}.{value[len(str(chapter)) :]}{title[len(value) :]}"
            else:
                chapter = int(value)
        elif number:
            chapter = int(number[1])
        out.append((fixed, page))
    return out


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
    return table_to_markdown([[_entries(c, hyphenated) for c in r] for r in table])


def _entries(lines: Sequence[str], hyphenated: Collection[str]) -> str:
    """The lines of a cell; one that starts with a capital may be a separate entry."""
    parts: list[list[str]] = []
    for line in lines:
        if parts and not (_without_marks(line)[:1].isupper() and not parts[-1][-1].endswith("-")):
            parts[-1].append(line)
        else:
            parts.append([line])
    return "<br>".join(join_lines(part, hyphenated) for part in parts)


def whitespace_table(rows: Sequence[OcrLine], hyphenated: Collection[str] = ()) -> str | None:
    """A table for rows that are known to belong together."""
    divided = sum(1 for row in rows if len(_segments(row)) >= 2)
    return _table(rows, hyphenated) if divided >= max(3, len(rows) / 2) else None


def _ruled_table(grid: Grid, lines: Sequence[OcrLine], hyphenated: Collection[str]) -> str | None:
    """A table with ruled lines. Merged cells keep their text in the first position."""
    rows, columns = len(grid.ys) - 1, len(grid.xs) - 1
    content: dict[tuple[int, int], list[OcrLine]] = {}
    for line in lines:
        parts: dict[tuple[int, int], list[OcrWord]] = {}
        for word in line.words:
            at = _cell_of(grid, word)
            if at:
                parts.setdefault(at, []).append(word)
        for at, words in parts.items():
            content.setdefault(at, []).append(OcrLine(words, line.size, line.paragraph))
    table = [["" for _ in range(columns)] for _ in range(rows)]
    for (r, c), cell in content.items():
        last = max(i for i in range(columns) if grid.cells[r][i] == grid.cells[r][c])
        table[r][c] = _cell_text(cell, grid.xs[last + 1], hyphenated)

    # A header of two rows, such as one title above three narrow columns, becomes one.
    top = grid.cells[0]
    if rows > 2 and any(top[c] == grid.cells[1][c] for c in range(columns)):
        titles = list(table[0])
        for c in range(columns):
            spanned = next(i for i in range(columns) if top[i] == top[c])
            title = titles[spanned]
            table[0][c] = title if top[c] == grid.cells[1][c] else f"{title} {table[1][c]}".strip()
            if top[c] == grid.cells[1][c] and spanned != c:
                table[0][c] = ""
        del table[1]
    caption = ""
    if len(set(top)) == 1 and table[0][0]:
        caption = f"**{table[0][0]}**\n\n"
        del table[0]
    table = [row for row in table if any(row)]
    used = [c for c in range(columns) if any(row[c] for row in table)]
    filled = sum(1 for row in table for cell in row if cell)
    if len(table) < 2 or len(used) < 2 or filled < 0.25 * len(table) * len(used):
        return None
    return caption + table_to_markdown([[row[c] for c in used] for row in table])


def _cell_of(grid: Grid, word: OcrWord) -> tuple[int, int] | None:
    return grid.position((word.box.x0 + word.box.x1) / 2, (word.box.y0 + word.box.y1) / 2)


def _cell_text(lines: Sequence[OcrLine], right: float, hyphenated: Collection[str]) -> str:
    """The text of a cell, with a line break where the print starts a new entry."""
    parts: list[list[str]] = []
    bottom = end = 0.0
    for row in _printed_rows(lines):
        words = [w for w in row.words if w.text.strip("|[]_")]
        # A real dash at the start was found in the image and is a bullet by now.
        while len(words) > 1 and words[-1].text in _DASH_WORDS:
            words.pop()
        while len(words) > 1 and words[0].text in _DASH_WORDS:
            words.pop(0)
        if not words:
            continue
        entry = bool(_DASHES.match(words[0].text) or _NUMBERED.match(words[0].text))
        text = _text(words)
        if words[0].text == BULLET:
            text = "- " + _text(words[1:])
        first = words[0].box
        unforced = end + (first.x1 - first.x0) + 0.8 * row.size < right  # it would have fitted
        entry = entry or (unforced and not text[:1].islower())
        if not parts or entry or row.box.y0 - bottom > 0.8 * row.size:
            parts.append([])
        parts[-1].append(text)
        bottom, end = row.box.y1, row.box.x1
    return "<br>".join(join_lines(p, hyphenated) for p in parts)


def _tabular_runs(rows: Sequence[OcrLine]) -> list[tuple[int, int]]:
    """Ranges of rows that have several columns, with the wrapped lines of their cells."""
    runs: list[tuple[int, int]] = []
    start: int | None = None
    columns: set[int] = set()
    for i, row in enumerate(rows):
        bullet = _DASHES.match(row.words[0].text) or _NUMBERED.match(row.words[0].text)
        if start is not None and row.box.y0 - rows[i - 1].box.y1 > 2 * row.size:
            runs.append((start, i))
            start, columns = None, set()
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
    x: float = 0.0

    def render(self, hyphenated: Collection[str]) -> str:
        text = join_lines(self.lines, hyphenated)
        if self.heading:
            return "#" * self.heading + " " + _without_marks(text)
        text = _with_emphasis(text)
        if not self.prefix and text[:1] in {"#", ">", "|"}:
            return "\\" + text
        return self.prefix + text


def _forced_break(previous: OcrLine, line: OcrLine, lines: Sequence[OcrLine]) -> bool:
    """Whether the first word would have fitted on the previous line.

    A new line that was not needed for lack of space starts a new paragraph.
    """
    if previous.words[-1].text.endswith("-"):
        return False
    end = previous.words[-1].text
    if line.words[0].text[:1].islower() and end[-1:].isalnum():
        return False  # the middle of a sentence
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
    if first.text in BULLET_READINGS and gap > 0.4 * line.size:
        return "- ", 1, gap
    return None


def _heading_level(line: OcrLine, body: float) -> int:
    """1-6 for a heading, 0 for normal text."""
    text = line.text
    letters = sum(c.isalpha() for c in text)
    if not body or letters < 3 or len(text.split()) > 14 or text.endswith((".", ",", ";", ":")):
        return 0
    if sum(w.confidence for w in line.words) / len(line.words) < 60:
        return 0  # a picture or a stamp rather than a title
    ratio = line.size / body
    number = _SECTION.match(text)
    if number and "." in number[1] and ratio >= 0.95 and re.search(r"\s[A-ZÀ-Þ]", text):
        return min(6, number[1].count(".") + 2)
    if ratio >= 2.3:
        return 1
    if ratio >= 1.4 or (number and ratio >= 1.2):
        return 2
    return 3 if ratio >= 1.2 and any(w.bold for w in line.words) else 0


def _running_text(lines: Sequence[OcrLine], body: float, hyphenated: Collection[str]) -> list[str]:
    marks = [_marker(line) for line in lines]
    all_bold = [all(w.bold or not w.text.isalpha() for w in ln.words) for ln in lines]
    all_bold = [b and any(w.bold for w in ln.words) for b, ln in zip(all_bold, lines, strict=True)]
    # A letter such as "e" or "o" is a bullet only if several lines start alike.
    starts = Counter(round(line.box.x0 / 4) for line, m in zip(lines, marks, strict=True) if m)
    blocks: list[_Block] = []
    previous: OcrLine | None = None
    for i, (line, mark) in enumerate(zip(lines, marks, strict=True)):
        box = line.box
        title = i > 0 and all_bold[i - 1] and not all_bold[i]  # a bold line above plain text
        near = round(box.x0 / 4)
        repeated = sum(starts[near + d] for d in (-1, 0, 1)) >= 2
        certain = bool(mark) and bool(_DASHES.match(line.words[0].text))
        if mark and (repeated or (certain and mark[2] > 0.4 * line.size)):
            content = line.words[mark[1] :]
            blocks.append(_Block([_marked(content)], mark[0], text_x=content[0].box.x0, x=box.x0))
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
                if len(block.lines) == 1 or abs(previous.box.x0 - block.x) <= line.size:
                    # "1. Text" can also go on below the number.
                    aligned |= unfinished and abs(box.x0 - block.x) <= line.size
                joined = close and not level and aligned and not forced and related
            elif level or block.heading:
                divided = previous.text.endswith("-") and close and bool(block.heading)
                alike = abs(line.size - previous.size) <= 0.15 * previous.size
                same = level == block.heading and line.paragraph == previous.paragraph
                joined = not _SECTION.match(line.text) and ((divided and alike) or same)
            else:
                joined = close and not forced and related and not title
        if joined:
            blocks[-1].lines.append(_marked(line.words))
        else:
            blocks.append(_Block([_marked(line.words)], heading=level, x=box.x0))
        previous = line
    return [block.render(hyphenated) for block in blocks]


def page_to_markdown(
    result: OcrResult, body: float, hyphenated: Collection[str] = (), running: Running | None = None
) -> str:
    """Markdown for one page that was read by OCR."""
    lines = [line for line in map(_without_specks, result.lines) if line.words]
    header, footer = "", ""
    if running:
        lines, header, footer = running.split(lines)
    tables: list[tuple[Grid | None, float, float, str]] = []
    for grid in result.grids:
        text = _ruled_table(grid, lines, hyphenated)
        if text:
            tables.append((grid, grid.ys[0], grid.ys[-1], text))

    def table_at(word: OcrWord) -> int | None:
        middle = (word.box.y0 + word.box.y1) / 2
        for i, (grid, y0, y1, _) in enumerate(tables):
            if (_cell_of(grid, word) is not None) if grid else y0 <= middle <= y1:
                return i
        return None

    rows = _printed_rows([ln for ln in lines if table_at(ln.words[0]) is None])
    for start, end in _tabular_runs(rows):
        part = rows[start:end]
        found = _contents(part)
        if not found and not any(_heading_level(row, body) for row in part):
            found = _table(part, hyphenated)
        if found:
            tables.append((None, part[0].box.y0, part[-1].box.y1, found))

    blocks: list[str] = []
    pending: list[OcrLine] = []

    def flush() -> None:
        if pending:
            blocks.extend(_running_text(pending, body, hyphenated))
            pending.clear()

    pictures = [p for p in result.pictures if p.text.word_count]

    def above(line: OcrLine | None) -> None:
        """Put the labels of a picture in front of the caption below it."""
        for picture in list(pictures):
            box = picture.box
            if line is None or (
                line.box.y0 >= box.y1 - line.size
                and min(line.box.x1, box.x1) > max(line.box.x0, box.x0)
            ):
                flush()
                pictures.remove(picture)
                marker = FIGURE_MARKER.format(conf=picture.text.mean_confidence)
                blocks.append(f"{marker}\n\n{figure_to_markdown(picture.text, hyphenated)}")

    written: set[int] = set()
    for line in _in_reading_order(lines):
        above(line)
        outside: list[OcrWord] = []
        for word in line.words:
            index = table_at(word)
            if index is None:
                outside.append(word)
            elif index not in written:
                written.add(index)
                flush()
                blocks.append(tables[index][3])
        if outside:
            pending.append(OcrLine(outside, line.size, line.paragraph))
    flush()
    above(None)
    return _join_blocks([b for b in [header, *blocks, footer] if b])


def _in_reading_order(lines: Sequence[OcrLine]) -> list[OcrLine]:
    """Sort the lines of a page without text columns from top to bottom.

    Tesseract can read a column of labels first: ``H1 H2 H3`` and then the three
    texts beside them. A label is put in front of its text.
    """
    rows: list[list[OcrLine]] = []
    for line in sorted(lines, key=lambda ln: (ln.box.y0 + ln.box.y1) / 2):
        box = line.box
        for row in rows[-3:]:
            other = row[-1].box
            shared = min(box.y1, other.y1) - max(box.y0, other.y0)
            if shared > 0.6 * min(box.y1 - box.y0, other.y1 - other.y0):
                row.append(line)
                break
        else:
            rows.append([line])
    if sum(1 for row in rows if sum(len(ln.words) >= 4 for ln in row) >= 2) >= 3:
        return list(lines)  # text in columns
    out: list[OcrLine] = []
    for row in rows:
        row.sort(key=lambda ln: ln.box.x0)
        for i, line in enumerate(row):
            left = row[i - 1]
            if i and len(left.words) <= 2 and len(line.words) >= 3 and out[-1] is left:
                joined = [*left.words, *line.words]
                out[-1] = OcrLine(joined, line.size, line.paragraph)
            else:
                out.append(line)
    return out


# ---- running headers and footers -------------------------------------------------


@dataclass
class Running:
    """Where the running header and footer stand on the scanned pages of a document."""

    top: float | None = None
    bottom: float | None = None
    keep: bool = True

    @classmethod
    def find(cls, results: Sequence[OcrResult], *, keep: bool) -> Running:
        """Lines at the same height on many pages, apart from the text."""
        tops: Counter[int] = Counter()
        bottoms: Counter[int] = Counter()
        pages = 0
        for result in results:
            rows = _printed_rows([ln for ln in map(_without_specks, result.lines) if ln.words])
            if len(rows) < 3:
                continue
            pages += 1
            if _stands_apart(rows[0], rows[1]):
                tops[round(rows[0].box.y1 / 4)] += 1
            if _stands_apart(rows[-1], rows[-2]):
                bottoms[round(rows[-1].box.y0 / 4)] += 1
        needed = max(3, pages * 0.4)

        def common(counts: Counter[int]) -> float | None:
            if not counts:
                return None
            at = max(counts, key=lambda k: sum(counts[k + d] for d in (-1, 0, 1)))
            return at * 4.0 if sum(counts[at + d] for d in (-1, 0, 1)) >= needed else None

        return cls(common(tops), common(bottoms), keep)

    def split(self, lines: Sequence[OcrLine]) -> tuple[list[OcrLine], str, str]:
        """The text of a page, its header and its footer."""
        header = [ln for ln in lines if self.top is not None and ln.box.y1 <= self.top + 6]
        footer = [ln for ln in lines if self.bottom is not None and ln.box.y0 >= self.bottom - 6]
        edge = {id(ln) for ln in [*header, *footer]}
        body = [ln for ln in lines if id(ln) not in edge]
        if not self.keep:
            return body, "", ""
        texts = [" ".join(row.text for row in _printed_rows(part)) for part in (header, footer)]
        return body, texts[0], texts[1]


def _stands_apart(row: OcrLine, neighbour: OcrLine) -> bool:
    a, b = row.box, neighbour.box
    return max(a.y0, b.y0) - min(a.y1, b.y1) > row.size and len(row.words) <= 8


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
