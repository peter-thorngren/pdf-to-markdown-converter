"""Individual quality detectors.

Each detector receives the :class:`DetectionContext` and a page number and
returns zero or more :class:`~pdfmd.models.Issue` objects. Detectors never
modify the converted Markdown.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field

from pdfmd.conversion.extractor import (
    BULLET_CHARS,
    MATH_CHARS,
    ExaminationResult,
    SecondaryExtractor,
    column_order_score,
)
from pdfmd.conversion.markdown import (
    canonical_uri,
    count_tables,
    heading_lines,
    link_targets,
    malformed_table_rows,
    table_to_markdown,
)
from pdfmd.models import (
    ExtractionMethod,
    Issue,
    IssueCategory,
    PageAnalysis,
    PageResult,
    RecoveryStatus,
    Severity,
)
from pdfmd.quality.recommendations import recommendation_for
from pdfmd.utils.text import (
    LIGATURES,
    corrupted_char_count,
    excerpt,
    normalise,
    strip_markdown,
    words,
)

COVERAGE_WARNING = 0.90
COVERAGE_CRITICAL = 0.60
CORRUPTION_CRITICAL = 0.02
OCR_WARNING = 85.0
OCR_CRITICAL = 60.0
FIGURE_WARNING = 75.0


@dataclass
class DetectionContext:
    exam: ExaminationResult
    pages: dict[int, PageResult]
    secondary: SecondaryExtractor
    ocr_requested: bool
    ocr_available: bool
    recovery: dict[int, RecoveryStatus] = field(default_factory=dict)
    restored_links: dict[int, list[str]] = field(default_factory=dict)
    low_confidence_words: dict[int, list[str]] = field(default_factory=dict)
    page_errors: dict[int, str] = field(default_factory=dict)
    order_recovered: set[int] = field(default_factory=set)
    ocr_language: str | None = None
    missing_ocr_languages: tuple[str, ...] = ()
    decoded_lines: dict[int, list[str]] = field(default_factory=dict)

    def analysis(self, number: int) -> PageAnalysis:
        return self.exam.analyses[number - 1]


Detector = Callable[[DetectionContext, int], list[Issue]]


def _issue(
    category: IssueCategory,
    severity: Severity,
    page: int | None,
    description: str,
    *,
    extra: str | None = None,
    **kwargs: object,
) -> Issue:
    return Issue(
        category=category,
        severity=severity,
        page=page,
        description=description,
        recommendation=recommendation_for(category, extra),
        **kwargs,  # type: ignore[arg-type]
    )


def detect_missing_text(ctx: DetectionContext, n: int) -> list[Issue]:
    a, p = ctx.analysis(n), ctx.pages[n]
    if a.is_scanned or p.method == ExtractionMethod.OCR:
        return []
    cov = p.word_coverage
    if cov >= COVERAGE_WARNING:
        if p.method not in (ExtractionMethod.SECONDARY, ExtractionMethod.TEXT_LAYER):
            return []
        return [
            _issue(
                IssueCategory.MISSING_TEXT,
                Severity.WARNING,
                n,
                "The primary engine lost or corrupted text on this page. It was recovered with "
                f"{p.method.value} as plain paragraphs: headings, lists and tables are not "
                "marked up.",
                recovery=RecoveryStatus.RECOVERED,
                extra="Restore headings, lists and tables where needed.",
            )
        ]
    if a.native_word_count < 5 and cov > 0:
        return []
    native = words(a.native_text)
    md_words = Counter(words(strip_markdown(p.markdown)))
    missing = []
    for word in native:
        if md_words[word]:
            md_words[word] -= 1
        else:
            missing.append(word)
    severity = Severity.CRITICAL if cov < COVERAGE_CRITICAL else Severity.WARNING
    recovery = ctx.recovery.get(n, RecoveryStatus.NOT_ATTEMPTED)
    return [
        _issue(
            IssueCategory.MISSING_TEXT,
            severity,
            n,
            f"Only {cov:.0%} of the words found in the PDF text layer appear in the converted "
            f"Markdown for this page ({len(missing)} word occurrences missing).",
            original_excerpt=excerpt(" ".join(missing[:30])),
            converted_excerpt=excerpt(strip_markdown(p.markdown)) or "(empty)",
            recovery=recovery,
        )
    ]


def detect_scanned(ctx: DetectionContext, n: int) -> list[Issue]:
    a, p = ctx.analysis(n), ctx.pages[n]
    if not a.is_scanned and p.method != ExtractionMethod.OCR:
        return []
    if p.method == ExtractionMethod.OCR:
        conf = p.ocr_confidence or 0.0
        reason = "Image-only page" if a.is_scanned else "The text layer cannot be decoded"
        issues = [
            _issue(
                IssueCategory.SCANNED_PAGE,
                Severity.INFO,
                n,
                f"{reason}; text was produced by local OCR (mean confidence {conf:.1f}%). "
                "OCR text is marked with an HTML comment in the converted file.",
                recovery=RecoveryStatus.RECOVERED,
                extra="OCR output has been inserted; proof-read it before relying on it.",
            )
        ]
        low = ctx.low_confidence_words.get(n, [])
        many = len(low) >= max(5, 0.05 * len(words(strip_markdown(p.markdown))))
        if conf < OCR_WARNING or len(low) > 0:
            sev = (
                Severity.CRITICAL
                if conf < OCR_CRITICAL
                else Severity.WARNING
                if conf < OCR_WARNING or many
                else Severity.INFO
            )
            issues.append(
                _issue(
                    IssueCategory.OCR_UNCERTAINTY,
                    sev,
                    n,
                    f"OCR mean confidence is {conf:.1f}%; {len(low)} words were recognised "
                    "with low confidence (<60%).",
                    original_excerpt=None,
                    converted_excerpt=excerpt(", ".join(low[:25])) if low else None,
                    recovery=RecoveryStatus.NOT_POSSIBLE,
                )
            )
        return issues
    if ctx.ocr_requested and not ctx.ocr_available:
        extra = "OCR was requested but the Tesseract engine is not available; see `pdfmd health`."
        status = RecoveryStatus.FAILED
    elif ctx.ocr_requested:
        extra = "OCR was attempted but produced no usable text."
        status = RecoveryStatus.FAILED
    else:
        extra = None
        status = RecoveryStatus.NOT_ATTEMPTED
    return [
        _issue(
            IssueCategory.SCANNED_PAGE,
            Severity.CRITICAL,
            n,
            f"The page is an image ({a.image_coverage:.0%} of the page) with no extractable "
            "text layer. Its content is missing from the converted file.",
            extra=extra,
            recovery=status,
        )
    ]


def detect_empty(ctx: DetectionContext, n: int) -> list[Issue]:
    a, p = ctx.analysis(n), ctx.pages[n]
    if a.is_empty:
        return [
            _issue(
                IssueCategory.EMPTY_PAGE,
                Severity.INFO,
                n,
                "The page contains no text, images or drawings.",
                recovery=RecoveryStatus.NOT_POSSIBLE,
            )
        ]
    if not a.is_scanned and a.native_word_count == 0 and not strip_markdown(p.markdown).strip():
        return [
            _issue(
                IssueCategory.EMPTY_PAGE,
                Severity.WARNING,
                n,
                f"No text was found on this page although it contains {a.image_count} images "
                f"and {a.drawing_count} vector drawing operations.",
                recovery=RecoveryStatus.NOT_POSSIBLE,
            )
        ]
    return []


def detect_images(ctx: DetectionContext, n: int) -> list[Issue]:
    a = ctx.analysis(n)
    if a.is_scanned or a.image_count == 0:
        return []
    p = ctx.pages[n]
    size = f"{a.image_count} image(s) covering {a.image_coverage:.0%} of the page"
    if p.figure_count:
        found = (
            f"Local OCR read text in {p.figures_with_text} of {p.figure_count} figure(s) and "
            "added it below the place of the figure."
            if p.figures_with_text
            else "Local OCR found no text in them."
        )
        return [
            _issue(
                IssueCategory.UNSUPPORTED_IMAGE,
                Severity.INFO,
                n,
                f"{size}: the pictures themselves were not converted. {found}",
                recovery=RecoveryStatus.PARTIAL
                if p.figures_with_text
                else RecoveryStatus.NOT_POSSIBLE,
            )
        ]
    return [
        _issue(
            IssueCategory.UNSUPPORTED_IMAGE,
            Severity.WARNING if a.image_coverage >= 0.3 else Severity.INFO,
            n,
            f"{size} were not converted. Any text inside the images is not included.",
            recovery=RecoveryStatus.NOT_POSSIBLE,
            extra=None if ctx.ocr_requested else "Re-run with `--ocr` to read text in images.",
        )
    ]


def detect_figure_uncertainty(ctx: DetectionContext, n: int) -> list[Issue]:
    p = ctx.pages[n]
    if p.figure_confidence is None:
        return []
    low = ctx.low_confidence_words.get(n, [])
    if p.figure_confidence >= OCR_WARNING and not low:
        return []
    return [
        _issue(
            IssueCategory.OCR_UNCERTAINTY,
            Severity.WARNING if p.figure_confidence < FIGURE_WARNING else Severity.INFO,
            n,
            f"Text read in figures has a mean confidence of {p.figure_confidence:.1f}%; "
            f"{len(low)} words were recognised with low confidence (<60%). Labels on maps and "
            "photographs can be incomplete.",
            converted_excerpt=excerpt(", ".join(low[:25])) if low else None,
            recovery=RecoveryStatus.NOT_POSSIBLE,
        )
    ]


def detect_ocr_language(ctx: DetectionContext) -> list[Issue]:
    """Document-level check: OCR in the wrong language misreads letters such as å, ä, ö."""
    if not ctx.missing_ocr_languages:
        return []
    missing = ", ".join(ctx.missing_ocr_languages)
    return [
        _issue(
            IssueCategory.OCR_UNCERTAINTY,
            Severity.WARNING,
            None,
            f"Tesseract language data for '{missing}' is not installed, so OCR used "
            f"'{ctx.ocr_language}'. Letters that this language lacks are misread.",
            recovery=RecoveryStatus.FAILED,
            extra=f"Install the Tesseract language data for '{missing}' and convert again.",
        )
    ]


def detect_diagrams(ctx: DetectionContext, n: int) -> list[Issue]:
    a, p = ctx.analysis(n), ctx.pages[n]
    if a.drawing_count < 40 or count_tables(p.markdown) > 0 or ctx.secondary.page_tables(n):
        return []
    return [
        _issue(
            IssueCategory.DIAGRAM,
            Severity.INFO,
            n,
            f"The page contains {a.drawing_count} vector drawing operations, which suggests a "
            "chart or diagram that is not represented in Markdown.",
            recovery=RecoveryStatus.NOT_POSSIBLE,
        )
    ]


Table = list[list[str | None]]


def _compact(table: Table, *, join_rows: bool = True) -> Table:
    """The table without artefacts of double ruling lines.

    pdfplumber reports a double line as an extra empty column, and a cell whose
    text it splits as an extra row. Neighbouring columns that are never filled in
    the same row become one, and such rows are joined to the row above. ``None``
    remains only where a cell really spans several columns or rows.
    """
    width = max(len(r) for r in table)
    rows = [[*r, *[None] * (width - len(r))] for r in table]
    groups: list[list[int]] = []
    for column in range(width):
        if groups and not any(
            (r[column] or "").strip() and any((r[c] or "").strip() for c in groups[-1])
            for r in rows
        ):
            groups[-1].append(column)
        else:
            groups.append([column])
    out: Table = []
    for row in rows:
        cells: list[str | None] = []
        for group in groups:
            values = [row[c] for c in group if row[c] is not None]
            cells.append(" ".join(v for v in values if v) if values else None)
        filled = [i for i, c in enumerate(cells) if (c or "").strip()]
        if not filled:
            continue
        if join_rows and None in cells and out and all((out[-1][i] or "").strip() for i in filled):
            for i in filled:
                out[-1][i] = f"{out[-1][i]} {cells[i]}"
            continue
        out.append(cells)
    return out


def _is_data_table(table: Table) -> bool:
    """A frame around a paragraph is not a table: it has text in one column only."""
    compact = _compact(table)
    return len(compact) >= 2 and max(sum(1 for c in r if (c or "").strip()) for r in compact) >= 2


def _is_confirmed(table: Table, markdown: str) -> bool:
    """Whether the Markdown has every row with the same cells in the same order."""

    def key(cells: Iterable[str | None]) -> tuple[str, ...]:
        # Line ends inside a cell, and hyphens at them, differ between the two.
        plain = (strip_markdown((c or "").replace("<br>", " ")) for c in cells)
        found = (re.sub(r"([^\W\d_])\1\1", r"\1\1", "".join(words(c))) for c in plain)
        return tuple(c for c in found if c)

    rows = [
        line.strip().removeprefix("|").removesuffix("|").split("|")
        for line in markdown.splitlines()
        if line.lstrip().startswith("|")
    ]
    present = {key(row) for row in rows}

    everything = "".join(words(strip_markdown(markdown.replace("<br>", " "))))

    def same_places(row: Sequence[str | None]) -> bool:
        """A merged cell is right when its text stands whole at its first position."""
        filled = [i for i, c in enumerate(row) if (c or "").strip()]
        if filled == [0] and "".join(key(row)) in everything:
            return True  # a note across the table, perhaps set as a paragraph
        return any(
            len(other) == len(row)
            and key(other) == key(row)
            and [i for i, c in enumerate(other) if c.strip()] == filled
            for other in rows
        )

    # A row with text in one cell is either a cell cut in two or a title across the table.
    compact = _compact(table)
    for version in (compact, _compact(table, join_rows=False)):
        if all(key(row) in present if None not in row else same_places(row) for row in version):
            return True
    # A cell that covers several rows: the Markdown may divide it at the right places.
    width = len(compact[0])
    columns = ["".join(key(c)) for c in zip(*compact, strict=True)]
    divided = [r for r in rows if len(r) == width and not re.match(r"[\s:-]+$", r[0])]
    whole = all(c.strip() for r in divided for c in r)
    return (
        whole
        and len(divided) >= len(compact)
        and all(
            column and column in "".join(key(r[i] for r in divided))
            for i, column in enumerate(columns)
        )
    )


def _table_words(markdown: str) -> list[str]:
    text = " ".join(line for line in markdown.splitlines() if line.lstrip().startswith("|"))
    return words(strip_markdown(text.replace("<br>", " ").replace("|", " ")))


def _is_in_tables(table: Table, markdown: str) -> bool:
    """Whether all text of the table stands in Markdown tables, perhaps in one joined table."""
    wanted = Counter(w for row in table for c in row for w in words(c or ""))
    missing = wanted - Counter(_table_words(markdown))
    return sum(missing.values()) <= 0.05 * sum(wanted.values())


def detect_tables(ctx: DetectionContext, n: int) -> list[Issue]:
    p = ctx.pages[n]
    issues: list[Issue] = []
    bad_rows = malformed_table_rows(p.markdown)
    if bad_rows:
        issues.append(
            _issue(
                IssueCategory.LOST_TABLE_STRUCTURE,
                Severity.WARNING,
                n,
                f"{len(bad_rows)} table row(s) have more cells than the table has columns, probably "
                "because a cell contains a '|' character. The extra cells are not displayed.",
                converted_excerpt=excerpt(bad_rows[0][1]),
                recovery=RecoveryStatus.FAILED,
                extra="Write a literal '|' inside a cell as '\\|'.",
            )
        )
    tables = [t for t in ctx.secondary.page_tables(n) if _is_data_table(t)]
    if not tables:
        return issues
    md_tables = count_tables(p.markdown)
    if len(tables) > md_tables and not all(_is_in_tables(t, p.markdown) for t in tables):
        missing = [t for t in tables if not _is_in_tables(t, p.markdown)]
        suggestion = "\n\n".join(table_to_markdown(t) for t in missing)
        issues.append(
            _issue(
                IssueCategory.LOST_TABLE_STRUCTURE,
                Severity.WARNING,
                n,
                f"The secondary engine found {len(tables)} table(s) on this page but the "
                f"converted Markdown contains {md_tables}. Table content may have been "
                "flattened into paragraphs.",
                original_excerpt=excerpt(" | ".join(c or "" for c in missing[0][0])),
                suggested_markdown=suggestion,
                recovery=RecoveryStatus.SUGGESTION,
            )
        )
    for index, table in enumerate(tables, start=1):
        empty = sum(1 for row in table for c in row if c is None)
        ragged = len({len(r) for r in table}) > 1
        if (empty or ragged) and not _is_confirmed(table, p.markdown):
            issues.append(
                _issue(
                    IssueCategory.COMPLEX_TABLE,
                    Severity.WARNING,
                    n,
                    f"Table {index} has merged or irregular cells ({empty} empty cell "
                    "positions); the Markdown version may misalign values.",
                    location=f"table {index} on page",
                    original_excerpt=excerpt(" | ".join(c or "" for c in table[0])),
                    recovery=RecoveryStatus.NOT_POSSIBLE,
                )
            )
    return issues


def detect_headings(ctx: DetectionContext, n: int) -> list[Issue]:
    candidates = ctx.exam.heading_candidates.get(n, [])
    p = ctx.pages[n]
    if not candidates or p.method != ExtractionMethod.PRIMARY:
        return []
    headings = {" ".join(words(h)) for _, h in heading_lines(p.markdown)}
    body = " ".join(words(strip_markdown(p.markdown)))
    cells = "".join(_table_words(p.markdown))
    demoted = []
    for cand in candidates:
        key = " ".join(words(cand))
        if not key or key.replace(" ", "").isdigit() or key.replace(" ", "") in cells:
            continue
        if not any(key in h or h in key for h in headings if h) and key in body:
            demoted.append(cand)
    if not demoted:
        return []
    return [
        _issue(
            IssueCategory.INCORRECT_HEADINGS,
            Severity.WARNING,
            n,
            f"{len(demoted)} line(s) styled like headings in the PDF (larger or bold font) "
            "are not Markdown headings in the converted file.",
            original_excerpt=excerpt("; ".join(demoted[:6])),
            recovery=RecoveryStatus.NOT_ATTEMPTED,
        )
    ]


def detect_reading_order(ctx: DetectionContext, n: int) -> list[Issue]:
    blocks = ctx.exam.column_blocks.get(n)
    if not blocks:
        return []
    in_order, located = column_order_score(blocks, ctx.pages[n].markdown)
    if located and in_order < located:
        return [
            _issue(
                IssueCategory.READING_ORDER,
                Severity.WARNING,
                n,
                f"Multi-column layout detected and {located - in_order} of {located} text "
                "blocks appear out of column order in the converted Markdown.",
                recovery=RecoveryStatus.FAILED,
            )
        ]
    if n in ctx.order_recovered:
        return [
            _issue(
                IssueCategory.READING_ORDER,
                Severity.INFO,
                n,
                "Multi-column layout: the primary layout analysis interleaved the columns; "
                "the page was re-extracted in column-aware mode and now follows column order. "
                "Some structure (headings, lists) on this page may be simplified.",
                recovery=RecoveryStatus.RECOVERED,
                extra="Check headings and lists on this page.",
            )
        ]
    return [
        _issue(
            IssueCategory.MULTI_COLUMN,
            Severity.INFO,
            n,
            f"Multi-column layout detected; {located} text blocks were checked and appear in "
            "column order.",
            recovery=RecoveryStatus.NOT_ATTEMPTED,
            needs_review=False,
        )
    ]


def detect_math(ctx: DetectionContext, n: int) -> list[Issue]:
    a = ctx.analysis(n)
    lines = [ln for ln in a.native_text.splitlines() if any(c in MATH_CHARS for c in ln)]
    symbol_count = sum(1 for c in a.native_text if c in MATH_CHARS)
    if not a.has_math_fonts and symbol_count < 3:
        return []
    return [
        _issue(
            IssueCategory.MATH,
            Severity.WARNING,
            n,
            "Mathematical notation detected"
            + (" (math fonts in use)" if a.has_math_fonts else "")
            + f"; {symbol_count} math symbols. Layout such as fractions, sub/superscripts "
            "and matrices is not preserved.",
            original_excerpt=excerpt(" / ".join(lines[:3])) if lines else None,
            recovery=RecoveryStatus.NOT_POSSIBLE,
        )
    ]


def detect_special_characters(ctx: DetectionContext, n: int) -> list[Issue]:
    a, p = ctx.analysis(n), ctx.pages[n]
    issues: list[Issue] = []
    bad = corrupted_char_count(p.markdown)
    if bad:
        ratio = bad / max(1, len(p.markdown))
        sample = [ln for ln in p.markdown.splitlines() if corrupted_char_count(ln)][:2]
        issues.append(
            _issue(
                IssueCategory.SPECIAL_CHARACTERS,
                Severity.CRITICAL if ratio > CORRUPTION_CRITICAL else Severity.WARNING,
                n,
                f"{bad} undecodable or corrupted characters (e.g. U+FFFD, (cid:NN), "
                "private-use code points) in the converted text.",
                converted_excerpt=excerpt(" / ".join(sample)),
                recovery=RecoveryStatus.NOT_POSSIBLE,
            )
        )
    native_text = a.native_text
    for line in ctx.decoded_lines.get(n, []):
        native_text = native_text.replace(line, "")
    if ctx.decoded_lines.get(n):
        issues.append(
            _issue(
                IssueCategory.SPECIAL_CHARACTERS,
                Severity.INFO,
                n,
                f"The font of {len(ctx.decoded_lines[n])} line(s) has no readable characters; "
                "their text was read by local OCR instead.",
                recovery=RecoveryStatus.RECOVERED,
            )
        )
    native_special = {
        c
        for c in native_text
        if ord(c) > 127 and not c.isspace() and c not in BULLET_CHARS and c not in LIGATURES
    }
    if native_special and p.method != ExtractionMethod.OCR:
        md_norm = normalise(p.markdown)
        lost = sorted(c for c in native_special if c not in p.markdown and c not in md_norm)
        if lost:
            issues.append(
                _issue(
                    IssueCategory.SPECIAL_CHARACTERS,
                    Severity.WARNING,
                    n,
                    f"{len(lost)} distinct non-ASCII character(s) present in the PDF are "
                    "missing or replaced in the converted text.",
                    original_excerpt=excerpt(" ".join(lost[:30])),
                    recovery=RecoveryStatus.NOT_ATTEMPTED,
                )
            )
    return issues


def detect_links(ctx: DetectionContext, n: int) -> list[Issue]:
    a, p = ctx.analysis(n), ctx.pages[n]
    issues: list[Issue] = []
    restored = ctx.restored_links.get(n, [])
    if restored:
        issues.append(
            _issue(
                IssueCategory.MISSING_LINKS,
                Severity.INFO,
                n,
                f"{len(restored)} hyperlink(s) dropped or misplaced by the primary engine were re-attached "
                "to their anchor text.",
                converted_excerpt=excerpt(", ".join(restored)),
                recovery=RecoveryStatus.RECOVERED,
                needs_review=False,
                extra="No action needed unless the anchor text is ambiguous.",
            )
        )
    present = link_targets(p.markdown)
    missing = [u for u in dict.fromkeys(a.link_uris) if canonical_uri(u) not in present]
    if missing:
        anchors = {link[0]: link[1] for link in ctx.exam.link_anchors.get(n, [])}
        detail = "; ".join(f"{anchors.get(u) or '(no anchor text)'} -> {u}" for u in missing[:10])
        issues.append(
            _issue(
                IssueCategory.MISSING_LINKS,
                Severity.WARNING,
                n,
                f"{len(missing)} hyperlink(s) in the PDF are missing from the converted text.",
                original_excerpt=excerpt(detail, 400),
                recovery=RecoveryStatus.FAILED,
            )
        )
    return issues


def detect_footnotes(ctx: DetectionContext, n: int) -> list[Issue]:
    notes = ctx.exam.footnote_candidates.get(n, [])
    if not notes:
        return []
    return [
        _issue(
            IssueCategory.FOOTNOTES,
            Severity.INFO,
            n,
            f"{len(notes)} probable footnote(s) detected at the bottom of the page; they are "
            "kept as plain text, not linked to their references.",
            original_excerpt=excerpt(notes[0]),
            recovery=RecoveryStatus.NOT_ATTEMPTED,
        )
    ]


def detect_page_errors(ctx: DetectionContext, n: int) -> list[Issue]:
    error = ctx.page_errors.get(n)
    if not error:
        return []
    return [
        _issue(
            IssueCategory.EXTRACTION_EXCEPTION,
            Severity.CRITICAL,
            n,
            f"An extraction step raised an error: {error}",
            recovery=ctx.recovery.get(n, RecoveryStatus.FAILED),
        )
    ]


PAGE_DETECTORS: list[Detector] = [
    detect_page_errors,
    detect_scanned,
    detect_missing_text,
    detect_empty,
    detect_headings,
    detect_tables,
    detect_reading_order,
    detect_links,
    detect_special_characters,
    detect_math,
    detect_images,
    detect_figure_uncertainty,
    detect_diagrams,
    detect_footnotes,
]


def detect_heading_hierarchy(ctx: DetectionContext) -> list[Issue]:
    """Document-level check: heading levels should not skip (e.g. # -> ###)."""
    issues: list[Issue] = []
    previous = 0
    for n in sorted(ctx.pages):
        for level, text in heading_lines(ctx.pages[n].markdown):
            if previous and level > previous + 1:
                issues.append(
                    _issue(
                        IssueCategory.INCORRECT_HEADINGS,
                        Severity.INFO,
                        n,
                        f"Heading level jumps from H{previous} to H{level}.",
                        converted_excerpt=excerpt("#" * level + " " + text),
                        recovery=RecoveryStatus.NOT_ATTEMPTED,
                    )
                )
            previous = level
    return issues[:10]
