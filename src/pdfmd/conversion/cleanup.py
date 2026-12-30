"""Repairs of the engine's Markdown that need the PDF text layer as a reference.

The layout engine joins lines, list items and table cells without knowing the
language or the exact positions of the words. Every repair here is checked
against the words of the page, so nothing is added that the PDF does not contain.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, field
from typing import NamedTuple

# Words that continue a compound after a hanging hyphen: "sjuk- och tandvård",
# "Vor- und Nachname", "pre- and post-war".
CONJUNCTIONS = frozenset(
    [
        "och",
        "eller",
        "samt",
        "respektive",
        "resp",
        "till",
        "og",
        "und",
        "oder",
        "bzw",
        "sowie",
        "bis",
        "and",
        "or",
        "to",
        "en",
        "of",
        "ja",
        "tai",
    ]
)
_WORD = r"[^\W_]"
_SPACED_ADDRESS = re.compile(r"(?<=[\w]-)\s(?=[\w.+-]+@[\w-]+\.)")
_BREAK = re.compile(rf"([^\s]*{_WORD})-[ \t]*\n[ \t]*({_WORD}[^\s]*)")
_LIST_MARKS = "–−•▪◦‣●■"


class Word(NamedTuple):
    x0: float
    y0: float
    x1: float
    y1: float
    text: str


@dataclass
class ListStart:
    """The marker and first words of a list item as printed on the page."""

    marker: str
    words: tuple[str, ...]


@dataclass
class PageText:
    """The words of one page and what follows from their positions."""

    text: str = ""
    words: list[Word] = field(default_factory=list)
    has_highlight: bool = False
    bold_lines: list[str] = field(default_factory=list)
    titles: list[str] = field(default_factory=list)  # lines in very large print

    def rows(self) -> list[list[Word]]:
        """Words grouped into printed lines, top to bottom and left to right."""
        rows: list[list[Word]] = []
        for word in sorted(self.words, key=lambda w: ((w.y0 + w.y1) / 2, w.x0)):
            middle = (word.y0 + word.y1) / 2
            if rows:
                first = rows[-1][0]
                if abs(middle - (first.y0 + first.y1) / 2) <= 0.3 * (first.y1 - first.y0):
                    rows[-1].append(word)
                    continue
            rows.append([word])
        return [sorted(row, key=lambda w: w.x0) for row in rows]


# ---- hyphens at line ends --------------------------------------------------------


def join_hyphen(left: str, right: str, hyphenated: Collection[str] = ()) -> str:
    """Join two parts of a word that was divided at a line end.

    The hyphen is kept where it belongs to the spelling: before a conjunction
    (``fram- och``), after an abbreviation (``ABS-broms``), next to digits, before
    a capital (``Cykel-ABS``), in addresses, and in words that the document
    also writes with a hyphen in the middle of a line. ``till-lämpa`` becomes
    ``tillämpa`` if the document has that word: a triple letter is often reduced.
    """
    bare_right = re.split(r"[^\w]", right)[0]
    tail = re.split(r"[-/(–]", left)[-1]
    if bare_right.casefold() in CONJUNCTIONS and right.rstrip(".,;:") == bare_right:
        return f"{left}- {right}"
    keep = (
        "@" in left + right
        or "://" in left
        or left.startswith("www.")
        or tail[-1:].isdigit()
        or right[:1].isdigit()
        or (tail.isupper() and right[:1].islower())
        or (right[:1].isupper() and not (tail.isupper() and bare_right.isupper()))
        or f"{tail}-{bare_right}".casefold() in hyphenated
    )
    if keep:
        return f"{left}-{right}"
    if tail[-2:] == right[:1] * 2 and (tail + bare_right[1:]).casefold() in hyphenated:
        return left + right[1:]
    return left + right


def hyphenated_words(texts: Iterable[str]) -> set[str]:
    """Spellings seen inside a line that :func:`join_hyphen` needs.

    These are compounds with a hyphen and words with a double letter.
    """
    found: set[str] = set()
    for text in texts:
        doubled = re.finditer(rf"(?<!\S){_WORD}*([^\W\d_])\1{_WORD}+(?![-\w])", text)
        found.update(m[0].casefold() for m in doubled)
        found.update(m.casefold() for m in re.findall(rf"(?<!\S){_WORD}+-{_WORD}+", text))
    return found


def fix_hyphens(md: str, page: PageText, hyphenated: Collection[str]) -> str:
    """Correct words that were divided at a line end in the PDF."""
    md = _SPACED_ADDRESS.sub("", md)
    for left, right in dict.fromkeys(_BREAK.findall(page.text)):
        a = re.split(r"[^\w]", left)[-1]
        b = re.split(r"[^\w]", right)[0]
        if not a or not b:
            continue
        wanted = join_hyphen(left, right, hyphenated)
        reduced = len(wanted) < len(left) + len(right)
        separator = "" if reduced else wanted[len(left) : len(wanted) - len(right)]
        middle = r"(?:-?(?:\*\*|_)?<br>(?:\*\*|_)?|-[ ]?|)"
        pattern = rf"(?<!\w)({re.escape(a)}){middle}({re.escape(b)})(?!\w)"
        # A joined form that is printed on the page as such is right already.
        printed = re.search(rf"(?<!\w){re.escape(a + b)}(?!\w)", page.text) is not None

        joined = a + b if printed else None

        def replace(
            match: re.Match[str],
            sep: str = separator,
            right: str | None = joined,
            skip: int = int(reduced),
        ) -> str:
            return match[0] if match[0] == right else match[1] + sep + match[2][skip:]

        md = _outside_comments(md, re.compile(pattern), replace)
    return md


def _outside_comments(
    md: str, pattern: re.Pattern[str], replace: Callable[[re.Match[str]], str]
) -> str:
    """Substitute everywhere except in comments and link targets."""
    parts = re.split(r"(<!--.*?-->|\]\([^)\s]*\))", md, flags=re.S)
    return "".join(p if i % 2 else pattern.sub(replace, p) for i, p in enumerate(parts))


# ---- soft line breaks in table cells ---------------------------------------------


def _reflow(text: str, hyphenated: Collection[str]) -> str:
    text = re.sub(r"(\*\*|(?<!\w)_|_(?!\w))[ ]?<br>[ ]?\1", "<br>", text)
    parts = text.split("<br>")
    if len(parts) > 2 and all(len(p.split()) == 1 for p in parts):
        return text  # a column of single words is a list, not a sentence
    out = parts[0]
    for part in parts[1:]:
        previous, following = out.rstrip(), part.lstrip()
        first = re.sub(r"^[*_(\"”']+", "", following)
        if re.search(rf"{_WORD}{_WORD}-$", previous) and re.match(_WORD, following):
            left, right = previous[:-1].split()[-1], following.split()[0]
            joined = join_hyphen(left, right, hyphenated)
            out = previous[: -len(left) - 1] + joined + following[len(right) :]
        elif re.search(rf"{_WORD}/$", previous) and re.match(_WORD, first):
            out = previous + following
        elif first[:1].islower() and not re.match(r"[a-zåäö][.)]\s", first):
            out = f"{previous} {following}"
        else:
            out = f"{out}<br>{part}"
    return out


def reflow_cells(md: str, hyphenated: Collection[str]) -> str:
    """Join lines that were wrapped inside a table cell or a text box.

    A break is kept when the next line starts with a capital, digit or list
    marker, because it may then be a separate entry.
    """
    out: list[str] = []
    in_picture = False
    for source in md.splitlines():
        line = source
        if line.startswith("<!-- Start of picture text"):
            in_picture = True
        if "<br>" in line and line.lstrip().startswith("|"):
            line = "|".join(_reflow(c, hyphenated) for c in re.split(r"(?<!\\)\|", line))
        elif "<br>" in line and in_picture:
            line = _reflow(line, hyphenated)
        if "End of picture text -->" in line:
            in_picture = False
        out.append(line)
    return "\n".join(out)


# ---- lists -----------------------------------------------------------------------


def list_starts(page: PageText) -> list[ListStart]:
    """List items recognised by a marker at the start of a printed line."""
    found: list[tuple[ListStart, float, bool]] = []
    for row in page.rows():
        for i, word in enumerate(row[:-1]):
            if not re.fullmatch(rf"[{_LIST_MARKS}-]|[a-zåäö]\.|\d{{1,2}}[.)]", word.text):
                continue
            height = word.y1 - word.y0
            if i and word.x0 - row[i - 1].x1 < 1.5 * height:
                continue  # inside a sentence
            following = tuple(w.text for w in row[i + 1 : i + 3])
            wide = row[i + 1].x0 - word.x1 >= 0.35 * height
            if not wide and not following[0][:1].isupper():
                continue
            found.append((ListStart(word.text, following), round(word.x0), wide))
    aligned = Counter((start.marker[-1:], x) for start, x, _ in found)
    return [s for s, x, wide in found if wide or aligned[s.marker[-1:], x] >= 2]


def fix_lists(md: str, page: PageText) -> str:
    """Give every printed list item its own line and a Markdown bullet."""
    starts = list_starts(page)
    lines: list[str] = []
    for line in md.splitlines():
        if line.lstrip().startswith(("|", "<!--", ">", "```")):
            lines.append(line)
            continue
        lines.extend(_split_items(line, starts))
    md = "\n".join(lines)
    marks = rf"[{_LIST_MARKS}]"
    md = re.sub(rf"^(\s*)-\s+(?:{marks}|-)\s+(?=\S)", r"\1- ", md, flags=re.M)
    md = re.sub(rf"^#{{1,6}}\s+{marks}\s+(?=\S)", "- ", md, flags=re.M)
    for start in starts:
        if start.marker in _LIST_MARKS:
            pattern = rf"^{re.escape(start.marker)}\s+(?={_flexible(start.words)})"
            md = re.sub(pattern, "- ", md, flags=re.M)
    return md


def _flexible(tokens: Sequence[str]) -> str:
    """Pattern for words that may carry Markdown emphasis."""
    return r"[*_]*\s+[*_]*".join(re.escape(t) for t in tokens)


def _split_items(line: str, starts: Sequence[ListStart]) -> list[str]:
    cuts: dict[int, int] = {}
    for start in starts:
        bullet = start.marker in _LIST_MARKS + "-"
        mark = rf"[{_LIST_MARKS}-]" if bullet else re.escape(start.marker)
        # The engine moves emphasis marks around: "**4. Service** a. Kedjor".
        pattern = rf"(?<=\S)\s+(?=[*_]*{mark}\s+[*_]*{_flexible(start.words)})"
        for match in re.finditer(pattern, line):
            before = line[: match.start()]
            if before.count("**") % 2 == 0 and not re.fullmatch(r"\s*([-+*]|#+)", before):
                cuts[match.start()] = match.end()
    if not cuts:
        return [line]
    out: list[str] = []
    position = 0
    for begin, end in sorted(cuts.items()):
        out.append(line[position:begin])
        position = end
    out.append(line[position:])
    result = [out[0]]
    for item in out[1:]:
        bulleted = re.sub(rf"^[{_LIST_MARKS}-]\s+", "- ", item)
        if not (bulleted.startswith("- ") and result[-1].lstrip().startswith("- ")):
            result.append("")
        result.append(bulleted)
    return result


# ---- tables of contents ----------------------------------------------------------

_LEADER = re.compile(r"\s*(?:\.[ ]?){4,}\s*")
_ENTRY = re.compile(r"^(?P<title>.*?\S)\s*(?:\.[ ]?){4,}\s*(?P<page>\d{1,4}|[ivxlc]{1,7})$")
# A long title leaves room for few dots or none.
_SHORT_ENTRY = re.compile(r"^(?P<title>.*?[^\s.])(?:\s*\.{2,3}\s*|\s+)(?P<page>\d{1,4})$")


def nested_entries(entries: Sequence[tuple[str, str]]) -> str:
    """``(title, page)`` pairs as a list, nested by section number."""
    out: list[str] = []
    parents: list[int] = []
    for title, number in entries:
        section = re.match(r"^(\d+(?:\.\d+)*)\.?\s", title)
        depth = section[1].count(".") if section else 0
        while parents and parents[-1] >= depth:
            parents.pop()
        out.append(f"{'  ' * len(parents)}- {title}" + (f" … {number}" if number else ""))
        parents.append(depth)
    return "\n".join(out)


def fix_contents(md: str, page: PageText) -> str:
    """Rebuild a table of contents with dot leaders as a nested list."""
    lines = md.splitlines()
    dotted = [i for i, line in enumerate(lines) if _LEADER.search(line)]
    if len(dotted) < 4:
        return md
    rows = [" ".join(w.text for w in row) for row in page.rows()]
    with_leader = [i for i, row in enumerate(rows) if _ENTRY.match(row)]
    if len(with_leader) < 4:
        return md
    first = with_leader[0]
    # A long title can start on the line before its dots.
    if first and re.match(r"^\d+(\.\d+)*\s+\S", rows[first - 1]):
        first -= 1
    entries: list[tuple[str, str]] = []
    pending = ""
    for row in rows[first : with_leader[-1] + 1]:
        text = f"{pending} {row}".strip()
        match = _ENTRY.match(text)
        if not match and (short := _SHORT_ENTRY.match(text)):
            last = int(entries[-1][1]) if entries and entries[-1][1].isdigit() else 0
            if last <= int(short["page"]) <= last + 40:
                match = short
        if match:
            entries.append((match["title"], match["page"]))
            pending = ""
        else:
            pending = text
    start, end = dotted[0], dotted[-1]
    while start and lines[start - 1].lstrip().startswith("|"):
        start -= 1
    while end + 1 < len(lines) and lines[end + 1].lstrip().startswith("|"):
        end += 1
    return "\n".join([*lines[:start], "", nested_entries(entries), "", *lines[end + 1 :]])


# ---- headings, highlights and single cells ---------------------------------------


def split_headings(md: str) -> str:
    """Separate ``8.1 Title 8.1.1 Subtitle``, two printed headings on one line."""

    def split(match: re.Match[str]) -> str:
        level, first, title, second, rest = match.groups()
        a, b = first.split("."), second.split(".")
        child = b[:-1] == a and b[-1] == "1"
        sibling = len(a) == len(b) and a[:-1] == b[:-1] and int(b[-1]) == int(a[-1]) + 1
        if not child and not sibling:
            return match.group()
        deeper = "#" * min(6, len(level) + len(b) - len(a))
        return f"{level} {first} {title}\n\n{deeper} {second} {rest}"

    return re.sub(
        r"^(#{1,6}) (\d+(?:\.\d+)*) (\S.*?) (\d+(?:\.\d+)+) (\S.*)$", split, md, flags=re.M
    )


def fix_highlights(md: str, page: PageText) -> str:
    """Remove highlight tags caused by the page background, and mend split words.

    A white or shaded box behind the text looks like a marker pen to the engine,
    which can then split words: ``verksta <mark>d</mark>``.
    """
    if "<mark>" not in md or page.has_highlight:
        return md
    vocabulary = {re.sub(r"^\W+|\W+$", "", w.text).casefold() for w in page.words}
    cut = re.sub(r"(?:_ _|[ ])?</?mark>(?:_ _|[ ])?", "\0", md)
    cut = re.sub(r"^(\s*(?:#{1,6}|[-+*]|\d{1,3}[.)]))\0", r"\1 \0", cut, flags=re.M)

    def mend(match: re.Match[str]) -> str:
        parts = match.group().split("\0")
        out = parts[0]
        current = parts[0]
        for i, part in enumerate(parts[1:], start=1):
            # The word may need more than one further part to be complete.
            tail = "".join(parts[i:])
            joins = any(
                (current + tail[:n]).casefold() in vocabulary
                for n in range(len(part), len(tail) + 1)
            )
            if joins or not current or not part:
                out, current = out + part, current + part
            else:
                out, current = f"{out} {part}", part
        return out

    mended = re.sub(rf"{_WORD}*(?:\0{_WORD}*)+", mend, cut)
    return re.sub(r"[ ]{2,}", " ", mended.replace("\0", " "))


def tidy_markup(md: str) -> str:
    """Unwrap one-cell tables, underlined headings and unmatched ``<u>`` tags."""
    md = re.sub(
        r"^\|([^|\n]*)\|\n\|\s*:?-{3,}:?\s*\|(?!\n\s*\|)",
        lambda m: m[1].replace("<br>", "\n").strip(),
        md,
        flags=re.M,
    )
    lines = md.splitlines()
    for i, line in enumerate(lines):
        if line.startswith("#") or line.count("<u>") != line.count("</u>"):
            lines[i] = re.sub(r"</?u>", "", line)
    return "\n".join(lines)


# ---- running headers -------------------------------------------------------------


def _generalised(text: str) -> str:
    return re.sub(r"\d+", "#", " ".join(re.sub(r"[*_#|<>]", " ", text).split())).casefold()


def running_lines(pages: Sequence[PageText]) -> set[str]:
    """First and last lines that repeat on many pages, with numbers as ``#``."""
    seen: Counter[str] = Counter()
    for page in pages:
        rows = page.rows()
        if len(rows) > 2:
            edge = {_generalised(" ".join(w.text for w in row)) for row in (rows[0], rows[-1])}
            seen.update(edge)
    needed = max(4, len(pages) * 0.2)
    return {text for text, count in seen.items() if count >= needed and text}


def without_running_lines(page: PageText, running: Collection[str]) -> str:
    """The page's text without its running header and footer."""
    rows = [" ".join(w.text for w in row) for row in page.rows()]
    for i in (0, -1):
        if rows and _generalised(rows[i]) in running:
            rows.pop(i)
    return "\n".join(rows)


def fix_running_lines(md: str, running: Collection[str], *, keep: bool) -> str:
    """Never show a running header or page number as a heading; drop it on request."""
    lines = md.splitlines()
    filled = [i for i, line in enumerate(lines) if line.strip()]
    for i in {filled[0], filled[-1]} if filled else set():
        text = lines[i]
        if _generalised(re.sub(r"^#{1,6}\s+", "", text)) in running:
            lines[i] = re.sub(r"^#{1,6}\s+", "", text).strip() if keep else ""
    return "\n".join(lines).strip()


# ---- all repairs -----------------------------------------------------------------


@dataclass
class DocumentText:
    """What the repairs need to know about the whole document."""

    pages: dict[int, PageText]
    hyphenated: set[str] = field(default_factory=set)
    running: set[str] = field(default_factory=set)

    @classmethod
    def build(cls, pages: dict[int, PageText]) -> DocumentText:
        return cls(
            pages,
            hyphenated_words(p.text for p in pages.values()),
            running_lines(list(pages.values())),
        )


def repair(md: str, document: DocumentText, number: int, *, keep_running: bool = True) -> str:
    """Apply every repair to the Markdown of one page."""
    page = document.pages.get(number)
    if page is None or not md.strip():
        return md
    if "```" in md:  # leave pages with code alone, where every character counts
        return fix_running_lines(md, document.running, keep=keep_running)
    md = tidy_markup(md)
    md = fix_running_lines(md, document.running, keep=keep_running)
    md = fix_contents(md, page)
    md = fix_highlights(md, page)
    md = split_headings(md)
    md = fix_lists(md, page)
    md = fix_hyphens(md, page, document.hyphenated)
    return reflow_cells(md, document.hyphenated)
