"""Per-document conversion pipeline: Examine -> Extract -> Validate -> Recover -> Assess.

This module is purely local: it reads a PDF from disk and returns a
:class:`~pdfmd.models.ConversionResult`. Writing files is the job of
:mod:`pdfmd.output.writer`; downloading is the job of :mod:`pdfmd.drive`.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pymupdf

from pdfmd.conversion import markdown as mdutil
from pdfmd.conversion.cleanup import (
    DocumentText,
    fix_running_lines,
    hyphenated_words,
    repair,
    without_running_lines,
)
from pdfmd.conversion.extractor import (
    FIGURE_MARK_RE,
    SecondaryExtractor,
    column_order_score,
    examine_document,
    extract_legacy_page,
    extract_primary,
)
from pdfmd.conversion.fonts import repair_ligatures
from pdfmd.conversion.markup import fix_markup
from pdfmd.conversion.ocr import Box, OcrResult, ocr_status
from pdfmd.conversion.ocr_jobs import DocumentOcr, run_ocr
from pdfmd.conversion.ocr_layout import (
    FIGURE_MARKER,
    Running,
    body_size,
    figure_to_markdown,
    page_to_markdown,
)
from pdfmd.models import (
    Assessment,
    ConversionResult,
    ExtractionMethod,
    OutcomeKind,
    PageResult,
    RecoveryStatus,
)
from pdfmd.quality.analyzer import analyze, classify
from pdfmd.quality.detectors import CORRUPTION_CRITICAL, COVERAGE_WARNING, DetectionContext
from pdfmd.utils.errors import ConversionError
from pdfmd.utils.logging import get_logger
from pdfmd.utils.text import corrupted_char_count, coverage, strip_markdown, words

log = get_logger("engine")

OCR_MARKER = "<!-- pdfmd: text below produced by local OCR (Tesseract, mean confidence {conf:.1f}%); verify against the original -->"
SECONDARY_MARKER = "<!-- pdfmd: text below recovered with secondary extraction (pdfplumber); structure not preserved -->"

TEXT_LAYER_MARKER = "<!-- pdfmd: text below recovered from the PDF text layer (PyMuPDF); structure not preserved -->"


@dataclass(frozen=True)
class ConversionOptions:
    ocr: bool = False
    ocr_language: str = "auto"
    ocr_dpi: int = 300
    include_headers_footers: bool = True
    page_markers: bool = True


def open_pdf(path: Path) -> Any:
    """Open and sanity-check a PDF; raise :class:`ConversionError` on failure."""
    if not path.is_file():
        raise ConversionError(f"File not found: {path}")
    try:
        with path.open("rb") as fh:
            head = fh.read(1024)
    except OSError as exc:
        raise ConversionError(f"Cannot read {path.name}: {exc}") from exc
    if b"%PDF-" not in head:
        raise ConversionError(f"{path.name} is not a PDF file (missing %PDF header)")
    try:
        doc = pymupdf.open(str(path), filetype="pdf")
    except Exception as exc:
        raise ConversionError(f"Malformed PDF {path.name}: {exc}") from exc
    if doc.needs_pass:
        doc.close()
        raise ConversionError(f"{path.name} is encrypted and requires a password")
    try:
        page_count = doc.page_count
    except Exception as exc:  # damaged page tree, e.g. a truncated file
        doc.close()
        raise ConversionError(f"Malformed PDF {path.name}: {exc}") from exc
    if page_count == 0:
        doc.close()
        raise ConversionError(f"{path.name} contains no pages")
    return doc


def convert_pdf(
    path: Path, options: ConversionOptions | None = None, source_name: str | None = None
) -> ConversionResult:
    """Convert one local PDF to Markdown and assess the result."""
    opts = options or ConversionOptions()
    started = time.perf_counter()
    name = source_name or path.name
    doc = open_pdf(path)
    secondary = SecondaryExtractor(path)
    try:
        repair_ligatures(doc)
        return _convert(doc, secondary, opts, name, started)
    finally:
        secondary.close()
        doc.close()


def _text_layer(page: Any) -> str:
    """The page's own text, one paragraph per text block, in content order."""
    blocks = [b[4] for b in page.get_text("blocks") if b[6] == 0]
    return "\n\n".join(b.strip() for b in blocks if b.strip())


def _unknown_characters(page: Any) -> int:
    """Characters the font gives no text for; the text layer shows wrong letters instead."""
    flags = pymupdf.TEXTFLAGS_TEXT & ~pymupdf.TEXT_CID_FOR_UNKNOWN_UNICODE
    return corrupted_char_count(page.get_text("text", flags=flags))


def _ocr_markdown(
    result: OcrResult, body: float, hyphenated: set[str], running: Running | None = None
) -> str:
    text = page_to_markdown(result, body, hyphenated, running)
    if not text:  # no positions: plain paragraphs
        text = mdutil.plain_text_to_markdown(result.text)
    return OCR_MARKER.format(conf=result.mean_confidence) + "\n\n" + mdutil.postprocess(text)


def _insert_figures(md: str, figures: dict[int, OcrResult], hyphenated: set[str]) -> str:
    """Replace the figure tokens by the text that OCR read in each figure."""
    texts = {
        i: FIGURE_MARKER.format(conf=r.mean_confidence) + "\n\n" + figure_to_markdown(r, hyphenated)
        for i, r in figures.items()
    }
    md = FIGURE_MARK_RE.sub(lambda m: texts.pop(int(m[1]), ""), md)
    # A page that was recovered with another engine has no tokens.
    md = "\n\n".join([md, *texts.values()])
    return re.sub(r"\n{3,}", "\n\n", md).strip()


def _convert(
    doc: Any, secondary: SecondaryExtractor, opts: ConversionOptions, name: str, started: float
) -> ConversionResult:
    # Step 2: Examine
    try:
        exam = examine_document(doc)
    except Exception as exc:
        raise ConversionError(f"Could not examine {name}: {exc}") from exc
    page_count = doc.page_count
    ocr_ok, ocr_desc = ocr_status() if opts.ocr else (False, "not requested")
    if opts.ocr and not ocr_ok:
        log.warning("OCR requested but unavailable: %s", ocr_desc)

    # Step 3: Extract (primary)
    page_errors: dict[int, str] = {}
    recovery: dict[int, RecoveryStatus] = {}
    figure_areas: dict[int, list[Box]] = {}
    try:
        primary = extract_primary(
            doc, include_headers_footers=opts.include_headers_footers, figures=figure_areas
        )
    except Exception as exc:
        log.warning("Primary engine failed for %s: %s; falling back to pdfplumber", name, exc)
        primary = {}
        for n in range(1, page_count + 1):
            page_errors[n] = f"primary engine (PyMuPDF4LLM) failed: {type(exc).__name__}: {exc}"

    document = DocumentText.build(exam.page_texts)

    def clean(raw: str, number: int) -> str:
        repaired = repair(
            fix_markup(mdutil.postprocess(raw), document.pages.get(number)),
            document,
            number,
            keep_running=opts.include_headers_footers,
        )
        return mdutil.postprocess(repaired)

    # OCR (explicitly requested, local only): pages without usable text, and figures
    ocr = DocumentOcr()
    if ocr_ok:
        ocr = run_ocr(
            doc,
            exam,
            pages=[a.number for a in exam.analyses if a.is_scanned or a.is_garbled],
            figures=figure_areas,
            undecodable=[n for n, text in primary.items() if "\ufffd" in text],
            language=opts.ocr_language,
            dpi=opts.ocr_dpi,
        )
        page_errors.update(ocr.errors)
        recovery.update(dict.fromkeys(ocr.errors, RecoveryStatus.FAILED))
    document.hyphenated |= hyphenated_words(r.text for r in ocr.pages.values())
    ocr_body = body_size(list(ocr.pages.values()))
    ocr_running = Running.find(list(ocr.pages.values()), keep=opts.include_headers_footers)

    pages: dict[int, PageResult] = {}
    restored_links: dict[int, list[str]] = {}
    low_conf: dict[int, list[str]] = {}
    order_recovered: set[int] = set()
    for analysis in exam.analyses:
        n = analysis.number
        raw = primary.get(n, "")
        if mdutil.count_tables(raw):
            printed = [w.text for row in document.pages[n].rows() for w in row]
            raw = mdutil.join_merged_cells(raw, secondary.page_tables(n), printed)
        md = clean(raw, n)
        method = ExtractionMethod.PRIMARY if n in primary else ExtractionMethod.NONE
        ocr_conf: float | None = None

        read = ocr.pages.get(n)
        if read is not None and read.text.strip():
            md = _ocr_markdown(read, ocr_body, document.hyphenated, ocr_running)
            method, ocr_conf = ExtractionMethod.OCR, read.mean_confidence
            low_conf[n] = read.low_confidence_words

        # Step 4/5: Validate and recover
        native = words(analysis.native_text)
        if not opts.include_headers_footers and n in document.pages:
            filtered = (
                fix_running_lines(analysis.native_text, document.running, keep=False)
                if analysis.rotation
                else without_running_lines(document.pages[n], document.running)
            )
            native = words(filtered)
        cov = coverage(native, words(strip_markdown(md))) if method != ExtractionMethod.OCR else 1.0
        if (
            method != ExtractionMethod.OCR
            and native
            and cov < COVERAGE_WARNING
            and (len(native) >= 5 or cov == 0)
        ):
            if len(native) < 5:
                alt_text = (
                    _text_layer(doc[n - 1])
                    if opts.include_headers_footers or analysis.rotation
                    else without_running_lines(document.pages[n], document.running)
                )
                if not opts.include_headers_footers and analysis.rotation:
                    alt_text = fix_running_lines(alt_text, document.running, keep=False)
                alt_method, marker = ExtractionMethod.TEXT_LAYER, TEXT_LAYER_MARKER
            elif analysis.rotation:
                # pdfplumber scrambles or reverses text that runs sideways or upside down.
                alt_text = _text_layer(doc[n - 1])
                if not opts.include_headers_footers:
                    alt_text = fix_running_lines(alt_text, document.running, keep=False)
                alt_method, marker = ExtractionMethod.TEXT_LAYER, TEXT_LAYER_MARKER
            else:
                alt_text = secondary.page_text(n)
                alt_method, marker = ExtractionMethod.SECONDARY, SECONDARY_MARKER
            alt_cov = coverage(native, words(alt_text))
            if alt_text.strip() and alt_cov > cov + 0.05:
                log.info(
                    "Page %d of %s recovered with %s (%.0f%% -> %.0f%%)",
                    n,
                    name,
                    alt_method.value,
                    cov * 100,
                    alt_cov * 100,
                )
                md = marker + "\n\n" + mdutil.plain_text_to_markdown(alt_text)
                method = alt_method
                recovery[n] = (
                    RecoveryStatus.RECOVERED
                    if alt_cov >= COVERAGE_WARNING
                    else RecoveryStatus.PARTIAL
                )
                cov = alt_cov
            else:
                recovery.setdefault(n, RecoveryStatus.FAILED)
        elif n in page_errors and md.strip():
            recovery[n] = RecoveryStatus.RECOVERED

        for line, text in ocr.lines.get(n, []):
            md = md.replace(line.converted, text, 1)
        bad = corrupted_char_count(md)
        if (
            method == ExtractionMethod.PRIMARY
            and not analysis.is_scanned
            and len(native) >= 5
            and bad / max(1, len(md)) > CORRUPTION_CRITICAL
        ):
            alt_text = _text_layer(doc[n - 1])
            if not opts.include_headers_footers:
                alt_text = (
                    fix_running_lines(alt_text, document.running, keep=False)
                    if analysis.rotation
                    else without_running_lines(document.pages[n], document.running)
                )
            alt_bad = max(corrupted_char_count(alt_text), _unknown_characters(doc[n - 1]))
            alt_cov = coverage(native, words(alt_text))
            if (
                alt_text.strip()
                and alt_bad < bad
                and alt_bad / len(alt_text) <= CORRUPTION_CRITICAL
                and alt_cov >= max(COVERAGE_WARNING, cov - 0.02)
                and coverage(words(strip_markdown(md)), words(alt_text)) >= COVERAGE_WARNING
            ):
                log.info("Page %d of %s: recovered corrupted text from the PDF text layer", n, name)
                md = TEXT_LAYER_MARKER + "\n\n" + mdutil.plain_text_to_markdown(alt_text)
                method, cov = ExtractionMethod.TEXT_LAYER, alt_cov
                recovery[n] = RecoveryStatus.RECOVERED

        # Reading-order recovery for multi-column pages
        blocks = exam.column_blocks.get(n)
        if blocks and method == ExtractionMethod.PRIMARY:
            in_order, located = column_order_score(blocks, md)
            if located and in_order < located:
                try:
                    legacy = clean(extract_legacy_page(doc, n) or "", n)
                except Exception as exc:
                    log.debug("Legacy extraction failed on page %d: %s", n, exc)
                    legacy = ""
                l_in, l_loc = column_order_score(blocks, legacy) if legacy else (0, 0)
                l_cov = coverage(native, words(strip_markdown(legacy))) if legacy else 0.0
                if l_loc and l_in / l_loc > in_order / located and l_cov >= cov - 0.02:
                    log.info("Page %d of %s: reading order recovered with column mode", n, name)
                    md, method, cov = legacy, ExtractionMethod.PRIMARY_COLUMNS, l_cov
                    order_recovered.add(n)

        if mdutil.malformed_table_rows(md):
            md = mdutil.repair_table_rows(md, secondary.page_tables(n))
        md, restored, _unresolved = mdutil.restore_links(md, exam.link_anchors.get(n, []))
        if restored:
            restored_links[n] = restored
        for line, text in ocr.lines.get(n, []):
            md = md.replace(line.converted, text, 1)
        found = {i: r for (page, i), r in ocr.figures.items() if page == n}
        md = _insert_figures(md, found, document.hyphenated)
        examined = n not in ocr.errors and not analysis.rotation and method != ExtractionMethod.OCR
        figure_count = len(figure_areas.get(n, [])) if ocr_ok and examined else 0
        if read is not None and method == ExtractionMethod.OCR:  # already in the page's text
            figure_count = len(read.pictures)
            found = {i: p.text for i, p in enumerate(read.pictures) if p.text.word_count}
        read_words = sum(r.word_count for r in found.values())
        for r in found.values():
            low_conf.setdefault(n, []).extend(r.low_confidence_words)
        pages[n] = PageResult(
            number=n,
            markdown=md,
            method=method,
            word_coverage=round(cov, 3),
            ocr_confidence=ocr_conf,
            figure_count=figure_count,
            figures_with_text=len(found),
            figure_confidence=(
                round(sum(r.mean_confidence * r.word_count for r in found.values()) / read_words, 1)
                if read_words
                else None
            ),
        )

    # Step 6 (assessment part): quality analysis
    ctx = DetectionContext(
        exam=exam,
        pages=pages,
        secondary=secondary,
        ocr_requested=opts.ocr,
        ocr_available=ocr_ok,
        recovery=recovery,
        restored_links=restored_links,
        low_confidence_words=low_conf,
        decoded_lines={n: [line.native for line, _ in found] for n, found in ocr.lines.items()},
        page_errors=page_errors,
        order_recovered=order_recovered,
        ocr_language=ocr.language,
        missing_ocr_languages=ocr.missing_languages,
    )
    issues = analyze(ctx)
    assessment = classify(issues)
    body = mdutil.assemble(
        [(n, pages[n].markdown) for n in sorted(pages)], page_markers=opts.page_markers
    )
    has_text = bool(words(strip_markdown(body)))
    if not has_text:
        outcome = OutcomeKind.FAILED
        assessment = Assessment.FAILED_QUALITY  # "Passed" would be misleading without output
    elif assessment.name == "FAILED_QUALITY":
        outcome = OutcomeKind.PARTIAL
    else:
        outcome = OutcomeKind.COMPLETE

    used = {p.method for p in pages.values() if p.method != ExtractionMethod.NONE}
    if ocr.figures or ocr.lines:
        used.add(ExtractionMethod.OCR)
    methods: list[ExtractionMethod] = sorted(used, key=list(ExtractionMethod).index)
    title = mdutil.clean_title(exam.title)
    if not title:
        heads = mdutil.heading_lines(body)
        title = mdutil.clean_title(strip_markdown(heads[0][1])) if heads else None
    return ConversionResult(
        source_name=name,
        page_count=page_count,
        markdown=body,
        pages=list(pages.values()),
        analyses=exam.analyses,
        issues=issues,
        methods=methods,
        ocr_requested=opts.ocr,
        ocr_used=ExtractionMethod.OCR in used,
        ocr_language=ocr.language,
        ocr_available=ocr_ok,
        assessment=assessment,
        outcome=outcome,
        title=title,
        duration_seconds=round(time.perf_counter() - started, 3),
    )
