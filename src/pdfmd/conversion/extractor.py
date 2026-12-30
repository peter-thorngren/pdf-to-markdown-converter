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

from pdfmd.conversion.cleanup import PageText, Word
from pdfmd.conversion.ocr import Box
from pdfmd.models import PageAnalysis
from pdfmd.utils.errors import ConfigurationError
from pdfmd.utils.logging import get_logger
from pdfmd.utils.text import corrupted_char_count, words

log = get_logger("extract")

# Fonts that are (almost) only used for mathematical typesetting. Generic
# "Symbol" is excluded because it is commonly used for list bullets.
MATH_FONT_RE = re.compile(
    r"(CMMI|CMSY|CMEX|CMBSY|MSAM|MSBM|MathematicalPi|Math|Euclid|MTSY|MTMI|esint|rsfs|"
    r"txsy|pxsy|LMMath|LatinModernMath)",
    re.I,
)
BULLET_CHARS = set("•◦▪▫■□●○‣⁃∙·➢➤►▶✓✔-–−")
MATH_CHARS = set("∑∫∮√∞∂∇≤≥≠≈≡±∓×÷∈∉⊂⊃⊆⊇∪∩∀∃∄∝⊕⊗⇒⇔→←↔∧∨¬ℝℕℤℚℂ∅⌈⌉⌊⌋")
BARCODE_FONT_RE = re.compile(r"barcode|3of9|code\s?(?:39|128)|ean-?13", re.I)
# "Table 3: Parts", "Bild 2.1", "Abb. 4": a caption is not a heading.
CAPTION_RE = re.compile(
    r"\s*(?:table|figure|fig\.|tabell|bild|figur|tabelle|abbildung|abb\.)\s*\d", re.I
)
FOOTNOTE_START_RE = re.compile(r"^\s*([0-9]{1,3}|[¹²³⁴⁵⁶⁷⁸⁹⁰]+|\*|†|‡)\s*\S")


@dataclass
class LineInfo:
    text: str
    size: float
    bold: bool
    y0: float
    y1: float
    block_line_count: int
    barcode: bool = False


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
    page_texts: dict[int, PageText] = field(default_factory=dict)
    language: str | None = None
    title: str | None = None


def _document_language(doc: Any) -> str | None:
    """Language declared in the PDF catalogue, such as ``sv-SE``."""
    try:
        kind, value = doc.xref_get_key(doc.pdf_catalog(), "Lang")
    except Exception:  # pragma: no cover - damaged catalogue
        return None
    return value if kind == "string" and value else None


def _has_highlight(page: Any, drawings: list[Any]) -> bool:
    """Marker-pen highlighting: an annotation, or a coloured strip of line height."""
    if any(annot.type[0] == pymupdf.PDF_ANNOT_HIGHLIGHT for annot in page.annots() or []):
        return True
    for drawing in drawings:
        fill = drawing.get("fill")
        rect = drawing["rect"]
        if fill and max(fill) - min(fill) > 0.35 and max(fill) > 0.85 and 5 < rect.height < 24:
            return True
    return False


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
                LineInfo(
                    text,
                    size,
                    bool(bold),
                    line["bbox"][1],
                    line["bbox"][3],
                    len(lines),
                    all(BARCODE_FONT_RE.search(s.get("font", "")) for s in spans),
                )
            )
    return out


def examine_document(doc: Any) -> ExaminationResult:
    analyses: list[PageAnalysis] = []
    page_lines: dict[int, list[LineInfo]] = {}
    size_weights: Counter[float] = Counter()
    link_anchors: dict[int, list[LinkAnchor]] = {}
    column_blocks: dict[int, list[tuple[int, str]]] = {}
    page_texts: dict[int, PageText] = {}

    for index, page in enumerate(doc):
        number = index + 1
        text = page.get_text("text")
        word_list = words(text)
        image_count, coverage = _image_coverage(page)
        try:
            drawings = page.get_drawings()
        except Exception:  # pragma: no cover - defensive, malformed content streams
            drawings = []
        drawing_count = len(drawings)
        page_texts[number] = PageText(
            text,
            [Word(*w[:5]) for w in page.get_text("words")] if not page.rotation else [],
            _has_highlight(page, drawings),
        )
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

        # A few words on a full-page image are a stamp or page number on a scan. A few
        # words beside a smaller image are a cover or a figure page with its own text.
        is_scanned = coverage >= 0.5 and (
            not word_list or (len(word_list) < 5 and coverage >= 0.85)
        )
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
                is_garbled=len(word_list) >= 5
                and corrupted_char_count(text) > GARBLED_SHARE * len(text.strip()),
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
        page_texts[number].bold_lines = [ln.text for ln in lines if ln.bold]
        page_texts[number].titles = [
            ln.text
            for ln in lines
            if ln.size >= 1.5 * body and sum(c.isalpha() for c in ln.text) >= 3 and not ln.barcode
        ]
        cands: list[str] = []
        notes: list[str] = []
        for ln in lines:
            n_words = len(ln.text.split())
            letters = sum(c.isalpha() for c in ln.text)
            if (
                letters >= 2
                and n_words <= 15
                and not ln.barcode
                and not CAPTION_RE.match(ln.text)
                and not (n_words >= 5 and ln.text.endswith("."))
                and (
                    ln.size >= body * 1.15
                    or (
                        ln.bold
                        and ln.block_line_count == 1
                        and ln.size >= body
                        and not ln.text.endswith((".", "!", ";", ","))
                    )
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
        page_texts=page_texts,
        language=_document_language(doc),
        title=meta_title.strip() if isinstance(meta_title, str) and meta_title.strip() else None,
    )


FIGURE_MARK = "<!-- pdfmd:figure {i} -->"
FIGURE_MARK_RE = re.compile(r"<!-- pdfmd:figure (\d+) -->")
GARBLED_SHARE = 0.05
_MIN_FIGURE = (36.0, 9.0)  # points; smaller images are icons and rules


def _mark_figures(page: Any, chunk: dict[str, Any], text: str) -> tuple[str, list[Box]]:
    """Put a token at the place of every figure and return the figure areas.

    Figures are the picture regions of the layout analysis plus images that it
    did not report, for example those inside table cells.
    """
    boxes = [
        (Box(*b["bbox"]), tuple(b["pos"]), b["class"])
        for b in chunk.get("page_boxes") or []
        if b.get("bbox") and b.get("pos")
    ]
    marks = [(area, pos[1]) for area, pos, kind in boxes if kind == "picture"]
    for info in page.get_image_info():
        area = Box(*(pymupdf.Rect(info["bbox"]) & page.rect))
        if any(area.overlap(known) > 0.5 for known, _ in marks):
            continue
        above = [pos[1] for box, pos, _ in boxes if box.y0 <= area.y0]
        marks.append((area, max(above, default=0)))
    marks = [
        (area, at)
        for area, at in marks
        if area.x1 - area.x0 >= _MIN_FIGURE[0] and area.y1 - area.y0 >= _MIN_FIGURE[1]
    ]
    for i, (_, at) in sorted(enumerate(marks), key=lambda m: (m[1][1], m[0]), reverse=True):
        text = f"{text[:at]}\n\n{FIGURE_MARK.format(i=i)}\n\n{text[at:]}"
    return text, [area for area, _ in marks]


def require_primary_engine() -> None:
    """Fail fast when PyMuPDF4LLM is unusable instead of silently degrading to pdfplumber.

    pip can resolve ``pymupdf4llm`` to an empty 2.0 stub when its dependencies
    (e.g. ``onnxruntime``) have no wheel for the running Python version.
    """
    try:
        import pymupdf4llm  # noqa: F401
    except ImportError as exc:
        import sys

        raise ConfigurationError(
            "The primary conversion engine (PyMuPDF4LLM) cannot be imported "
            f"({exc}). On Python {sys.version_info.major}.{sys.version_info.minor} pip may "
            "have installed an empty placeholder package because a dependency such as "
            "onnxruntime has no wheel for this Python version. Use Python 3.12 or 3.13 "
            'and reinstall: pip install -e ".[ocr]"'
        ) from exc


def extract_primary(
    doc: Any,
    *,
    include_headers_footers: bool = True,
    figures: dict[int, list[Box]] | None = None,
) -> dict[int, str]:
    """Run PyMuPDF4LLM and return ``{page_number: markdown}`` (1-based).

    When ``figures`` is given it receives the figure areas of every page, and the
    Markdown contains a ``FIGURE_MARK`` where each figure belongs.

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
        if figures is not None and isinstance(chunk, dict) and number not in figures:
            text, figures[number] = _mark_figures(doc[number - 1], chunk, text)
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

    # Tables are written row by row, whatever the columns of the page are.
    prose = "\n".join(ln for ln in markdown.splitlines() if not ln.lstrip().startswith("|"))
    md_text = " ".join(words(strip_markdown(prose)))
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
