"""Examine and extract steps.

* :func:`examine_document` gathers per-page facts with PyMuPDF (text
  availability, images, vector drawings, links, fonts, columns, heading and
  footnote candidates).
* :func:`extract_primary` runs PyMuPDF4LLM, the primary Markdown engine.
* :class:`SecondaryExtractor` wraps pdfplumber, the independent secondary
  engine used for recovery and for cross-checking tables.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple

import pymupdf

from pdfmd.models import PageAnalysis
from pdfmd.utils.logging import get_logger
from pdfmd.utils.text import words

log = get_logger("extract")

# Fonts that are (almost) only used for mathematical typesetting. Generic
# "Symbol" is excluded because it is commonly used for list bullets.
MATH_FONT_RE = re.compile(
    r"(CMMI|CMSY|CMEX|CMBSY|MSAM|MSBM|MathematicalPi|Math|Euclid|MTSY|MTMI|esint|rsfs|"
    r"txsy|pxsy|LMMath|LatinModernMath)",
    re.I,
)
BULLET_CHARS = set("•◦▪▫■□●○‣⁃∙·➢➤►▶✓✔-–")
MATH_CHARS = set("∑∫∮√∞∂∇≤≥≠≈≡±∓×÷∈∉⊂⊃⊆⊇∪∩∀∃∄∝⊕⊗⇒⇔→←↔∧∨¬ℝℕℤℚℂ∅⌈⌉⌊⌋")
FOOTNOTE_START_RE = re.compile(r"^\s*([0-9]{1,3}|[¹²³⁴⁵⁶⁷⁸⁹⁰]+|\*|†|‡)\s*\S")


@dataclass
class LineInfo:
    text: str
    size: float
    bold: bool
    y0: float
    y1: float
    block_line_count: int


class LinkAnchor(NamedTuple):
    """A hyperlink of the PDF: target, visible text and the words just before it."""

    uri: str
    text: str
    before: tuple[str, ...] = ()


def _link_anchors(page: Any) -> list[LinkAnchor]:
    anchors: list[LinkAnchor] = []
    page_words: list[Any] | None = None
    for link in page.get_links():
        if link.get("kind") != pymupdf.LINK_URI or not link.get("uri"):
            continue
        rect = link.get("from")
        text = " ".join(page.get_textbox(rect).split()).strip(" .,;:!?") if rect else ""
        before: tuple[str, ...] = ()
        if text:
            if page_words is None:
                page_words = page.get_text("words")
            for i, w in enumerate(page_words):
                if pymupdf.Point((w[0] + w[2]) / 2, (w[1] + w[3]) / 2) in rect:
                    before = tuple(words(" ".join(p[4] for p in page_words[max(0, i - 4) : i])))
                    break
        anchors.append(LinkAnchor(link["uri"], text, before))
    return anchors


@dataclass
class ExaminationResult:
    analyses: list[PageAnalysis]
    body_font_size: float
    heading_candidates: dict[int, list[str]] = field(default_factory=dict)
    footnote_candidates: dict[int, list[str]] = field(default_factory=dict)
    link_anchors: dict[int, list[LinkAnchor]] = field(default_factory=dict)
    column_blocks: dict[int, list[tuple[int, str]]] = field(default_factory=dict)
    title: str | None = None


def _image_coverage(page: Any) -> tuple[int, float]:
    page_area = abs(page.rect) or 1.0
    infos = page.get_image_info()
    covered = 0.0
    for info in infos:
        rect = pymupdf.Rect(info["bbox"]) & page.rect
        if not rect.is_empty:
            covered += abs(rect)
    return len(infos), min(1.0, covered / page_area)


def _columns(page: Any, blocks: list[Any]) -> tuple[int, list[tuple[int, str]]]:
    """Very small column detector: text blocks clearly in left vs right half."""
    width = page.rect.width
    mid = page.rect.x0 + width / 2
    left: list[Any] = []
    right: list[Any] = []
    for b in blocks:
        x0, _y0, x1, _y1, text = b[0], b[1], b[2], b[3], b[4]
        if len(text.split()) < 4:
            continue
        if x1 <= mid + width * 0.02 and (x1 - x0) < width * 0.55:
            left.append(b)
        elif x0 >= mid - width * 0.02 and (x1 - x0) < width * 0.55:
            right.append(b)
    if len(left) >= 1 and len(right) >= 1:
        ltop, lbot = min(b[1] for b in left), max(b[3] for b in left)
        rtop, rbot = min(b[1] for b in right), max(b[3] for b in right)
        overlap = min(lbot, rbot) - max(ltop, rtop)
        if overlap > 0.25 * min(lbot - ltop, rbot - rtop):
            ordered = [(0, b[4]) for b in sorted(left, key=lambda b: b[1])]
            ordered += [(1, b[4]) for b in sorted(right, key=lambda b: b[1])]
            return 2, ordered
    return 1, []


def _lines(page: Any) -> list[LineInfo]:
    out: list[LineInfo] = []
    data = page.get_text("dict", flags=pymupdf.TEXTFLAGS_TEXT)
    for block in data.get("blocks", []):
        if block.get("type") != 0:
            continue
        lines = block.get("lines", [])
        for line in lines:
            spans = [s for s in line.get("spans", []) if s.get("text", "").strip()]
            if not spans:
                continue
            text = "".join(s["text"] for s in spans).strip()
            size = max(s["size"] for s in spans)
            bold = all(
                (s.get("flags", 0) & 16) or "bold" in s.get("font", "").lower() for s in spans
            )
            out.append(
                LineInfo(text, size, bool(bold), line["bbox"][1], line["bbox"][3], len(lines))
            )
    return out


def examine_document(doc: Any) -> ExaminationResult:
    analyses: list[PageAnalysis] = []
    page_lines: dict[int, list[LineInfo]] = {}
    size_weights: Counter[float] = Counter()
    link_anchors: dict[int, list[LinkAnchor]] = {}
    column_blocks: dict[int, list[tuple[int, str]]] = {}

    for index, page in enumerate(doc):
        number = index + 1
        text = page.get_text("text")
        word_list = words(text)
        image_count, coverage = _image_coverage(page)
        try:
            drawing_count = len(page.get_drawings())
        except Exception:  # pragma: no cover - defensive, malformed content streams
            drawing_count = 0
        anchors = _link_anchors(page)
        link_anchors[number] = anchors
        fonts = sorted({f[3] for f in page.get_fonts()})
        blocks = [b for b in page.get_text("blocks") if b[6] == 0]
        columns, ordered = _columns(page, blocks)
        if columns > 1:
            column_blocks[number] = ordered
        lines = _lines(page)
        page_lines[number] = lines
        for ln in lines:
            size_weights[round(ln.size, 1)] += len(ln.text)

        is_scanned = len(word_list) < 5 and coverage >= 0.5
        analyses.append(
            PageAnalysis(
                number=number,
                native_text=text,
                native_word_count=len(word_list),
                char_count=len(text.strip()),
                image_count=image_count,
                image_coverage=round(coverage, 3),
                drawing_count=drawing_count,
                link_uris=[a.uri for a in anchors],
                is_scanned=is_scanned,
                is_empty=not text.strip() and image_count == 0 and drawing_count == 0,
                column_count=columns,
                rotation=page.rotation,
                has_math_fonts=any(MATH_FONT_RE.search(f) for f in fonts),
                fonts=fonts,
            )
        )

    body = size_weights.most_common(1)[0][0] if size_weights else 10.0
    headings: dict[int, list[str]] = {}
    footnotes: dict[int, list[str]] = {}
    for number, lines in page_lines.items():
        page_height = doc[number - 1].rect.height
        cands: list[str] = []
        notes: list[str] = []
        for ln in lines:
            n_words = len(ln.text.split())
            letters = sum(c.isalpha() for c in ln.text)
            if (
                letters >= 2
                and n_words <= 15
                and (
                    ln.size >= body * 1.15
                    or (ln.bold and ln.block_line_count == 1 and ln.size >= body)
                )
            ):
                cands.append(ln.text)
            if (
                ln.y0 > page_height * 0.75
                and ln.size <= body * 0.88
                and FOOTNOTE_START_RE.match(ln.text)
                and n_words >= 3
            ):
                notes.append(ln.text)
        if cands:
            headings[number] = cands
        if notes:
            footnotes[number] = notes

    meta_title = (doc.metadata or {}).get("title") or None
    return ExaminationResult(
        analyses=analyses,
        body_font_size=float(body),
        heading_candidates=headings,
        footnote_candidates=footnotes,
        link_anchors=link_anchors,
        column_blocks=column_blocks,
        title=meta_title.strip() if isinstance(meta_title, str) and meta_title.strip() else None,
    )


def extract_primary(doc: Any, *, include_headers_footers: bool = True) -> dict[int, str]:
    """Run PyMuPDF4LLM and return ``{page_number: markdown}`` (1-based).

    OCR inside PyMuPDF4LLM is disabled: OCR is handled explicitly by
    :mod:`pdfmd.conversion.ocr` so that OCR text can be labelled and scored.
    """
    import pymupdf4llm

    kwargs: dict[str, Any] = {
        "page_chunks": True,
        "show_progress": False,
        "use_ocr": False,
        "header": include_headers_footers,
        "footer": include_headers_footers,
    }
    try:
        chunks = pymupdf4llm.to_markdown(doc, **kwargs)
    except TypeError:  # older PyMuPDF4LLM without the layout-mode keywords
        chunks = pymupdf4llm.to_markdown(doc, page_chunks=True, show_progress=False)
    result: dict[int, str] = {}
    for position, chunk in enumerate(chunks, start=1):
        meta = chunk.get("metadata", {}) if isinstance(chunk, dict) else {}
        number = int(meta.get("page_number") or meta.get("page") or position)
        text = chunk.get("text", "") if isinstance(chunk, dict) else str(chunk)
        result[number] = result.get(number, "") + text
    return result


def extract_legacy_page(doc: Any, number: int) -> str | None:
    """Re-extract one page with PyMuPDF4LLM's legacy (column-aware) mode.

    Used to recover pages whose reading order is wrong in layout mode.
    Returns ``None`` when the legacy implementation is not available.
    """
    try:
        from pymupdf4llm.helpers import pymupdf_rag
    except ImportError:  # pragma: no cover - depends on PyMuPDF4LLM version
        return None
    text: str = pymupdf_rag.to_markdown(doc, pages=[number - 1], show_progress=False)
    return text


def _lis_length(values: list[int]) -> int:
    import bisect

    tails: list[int] = []
    for v in values:
        i = bisect.bisect_left(tails, v)
        if i == len(tails):
            tails.append(v)
        else:
            tails[i] = v
    return len(tails)


def column_order_score(blocks: list[tuple[int, str]], markdown: str) -> tuple[int, int]:
    """How many column blocks appear in the expected (column-major) order.

    Each block is located in the Markdown by an 8-word probe taken from its
    start; probes that are ambiguous (not unique) are ignored. Returns
    ``(blocks_in_order, blocks_located)`` using the longest increasing
    subsequence of positions.
    """
    from pdfmd.utils.text import strip_markdown

    md_text = " ".join(words(strip_markdown(markdown)))
    positions: list[int] = []
    for _, text in blocks:
        probe = " ".join(words(text)[:8])
        if len(probe) < 15 or md_text.count(probe) != 1:
            continue
        positions.append(md_text.find(probe))
    return _lis_length(positions), len(positions)


class SecondaryExtractor:
    """Lazy pdfplumber wrapper (independent parser: pdfminer.six)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._pdf: Any = None
        self._text: dict[int, str] = {}
        self._tables: dict[int, list[list[list[str | None]]]] = {}
        self.error: str | None = None

    def _open(self) -> Any:
        if self._pdf is None and self.error is None:
            try:
                import pdfplumber

                self._pdf = pdfplumber.open(str(self.path))
            except Exception as exc:
                self.error = f"{type(exc).__name__}: {exc}"
                log.debug("pdfplumber could not open %s: %s", self.path.name, exc)
        return self._pdf

    def page_text(self, number: int) -> str:
        if number not in self._text:
            pdf = self._open()
            try:
                self._text[number] = (pdf.pages[number - 1].extract_text() or "") if pdf else ""
            except Exception as exc:
                log.debug("pdfplumber text failed on page %d: %s", number, exc)
                self._text[number] = ""
        return self._text[number]

    def page_tables(self, number: int) -> list[list[list[str | None]]]:
        if number not in self._tables:
            pdf = self._open()
            tables: list[list[list[str | None]]] = []
            if pdf:
                try:
                    for table in pdf.pages[number - 1].extract_tables():
                        rows = [r for r in table if r and any(c not in (None, "") for c in r)]
                        if len(rows) >= 2 and max(len(r) for r in rows) >= 2:
                            tables.append(rows)
                except Exception as exc:
                    log.debug("pdfplumber tables failed on page %d: %s", number, exc)
            self._tables[number] = tables
        return self._tables[number]

    def close(self) -> None:
        if self._pdf is not None:
            try:
                self._pdf.close()
            finally:
                self._pdf = None
