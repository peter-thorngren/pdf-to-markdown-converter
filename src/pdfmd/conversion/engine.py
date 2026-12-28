"""Per-document conversion pipeline: Examine -> Extract -> Validate -> Recover -> Assess.

This module is purely local: it reads a PDF from disk and returns a
:class:`~pdfmd.models.ConversionResult`. Writing files is the job of
:mod:`pdfmd.output.writer`; downloading is the job of :mod:`pdfmd.drive`.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pymupdf

from pdfmd.conversion import markdown as mdutil
from pdfmd.conversion.extractor import (
    SecondaryExtractor,
    column_order_score,
    examine_document,
    extract_legacy_page,
    extract_primary,
)
from pdfmd.conversion.ocr import ocr_page, ocr_status
from pdfmd.models import (
    Assessment,
    ConversionResult,
    ExtractionMethod,
    OutcomeKind,
    PageResult,
    RecoveryStatus,
)
from pdfmd.quality.analyzer import analyze, classify
from pdfmd.quality.detectors import COVERAGE_WARNING, DetectionContext
from pdfmd.utils.errors import ConversionError
from pdfmd.utils.logging import get_logger
from pdfmd.utils.text import coverage, strip_markdown, words

log = get_logger("engine")

OCR_MARKER = "<!-- pdfmd: text below produced by local OCR (Tesseract, mean confidence {conf:.1f}%); verify against the original -->"
SECONDARY_MARKER = "<!-- pdfmd: text below recovered with secondary extraction (pdfplumber); structure not preserved -->"

TEXT_LAYER_MARKER = "<!-- pdfmd: text below recovered from the PDF text layer (PyMuPDF); structure not preserved -->"


@dataclass(frozen=True)
class ConversionOptions:
    ocr: bool = False
    ocr_language: str = "eng"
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
        return _convert(doc, secondary, opts, name, started)
    finally:
        secondary.close()
        doc.close()


def _text_layer(page: Any) -> str:
    """The page's own text, one paragraph per text block, in content order."""
    blocks = [b[4] for b in page.get_text("blocks") if b[6] == 0]
    return "\n\n".join(b.strip() for b in blocks if b.strip())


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
    try:
        primary = extract_primary(doc, include_headers_footers=opts.include_headers_footers)
    except Exception as exc:
        log.warning("Primary engine failed for %s: %s; falling back to pdfplumber", name, exc)
        primary = {}
        for n in range(1, page_count + 1):
            page_errors[n] = f"primary engine (PyMuPDF4LLM) failed: {type(exc).__name__}: {exc}"

    pages: dict[int, PageResult] = {}
    restored_links: dict[int, list[str]] = {}
    low_conf: dict[int, list[str]] = {}
    order_recovered: set[int] = set()
    for analysis in exam.analyses:
        n = analysis.number
        md = mdutil.postprocess(primary.get(n, ""))
        method = ExtractionMethod.PRIMARY if n in primary else ExtractionMethod.NONE
        ocr_conf: float | None = None

        # OCR for image-only pages (explicitly requested, local only)
        if analysis.is_scanned and opts.ocr and ocr_ok:
            try:
                res = ocr_page(doc[n - 1], dpi=opts.ocr_dpi, language=opts.ocr_language)
                if res.text.strip():
                    md = (
                        OCR_MARKER.format(conf=res.mean_confidence)
                        + "\n\n"
                        + mdutil.plain_text_to_markdown(res.text)
                    )
                    method, ocr_conf = ExtractionMethod.OCR, res.mean_confidence
                    low_conf[n] = res.low_confidence_words
            except Exception as exc:
                page_errors[n] = f"OCR failed: {type(exc).__name__}: {exc}"
                recovery[n] = RecoveryStatus.FAILED

        # Step 4/5: Validate and recover
        native = words(analysis.native_text)
        cov = coverage(native, words(strip_markdown(md))) if method != ExtractionMethod.OCR else 1.0
        if method != ExtractionMethod.OCR and len(native) >= 5 and cov < COVERAGE_WARNING:
            alt_text = secondary.page_text(n)
            alt_cov = coverage(native, words(alt_text))
            alt_method, marker = ExtractionMethod.SECONDARY, SECONDARY_MARKER
            if analysis.rotation:
                # pdfplumber scrambles or reverses text that runs sideways or upside down.
                alt_text = _text_layer(doc[n - 1])
                alt_cov = coverage(native, words(alt_text))
                alt_method, marker = ExtractionMethod.TEXT_LAYER, TEXT_LAYER_MARKER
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

        # Reading-order recovery for multi-column pages
        blocks = exam.column_blocks.get(n)
        if blocks and method == ExtractionMethod.PRIMARY:
            in_order, located = column_order_score(blocks, md)
            if located and in_order < located:
                try:
                    legacy = mdutil.postprocess(extract_legacy_page(doc, n) or "")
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
        pages[n] = PageResult(
            number=n,
            markdown=md,
            method=method,
            word_coverage=round(cov, 3),
            ocr_confidence=ocr_conf,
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
        page_errors=page_errors,
        order_recovered=order_recovered,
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

    methods: list[ExtractionMethod] = sorted(
        {p.method for p in pages.values() if p.method != ExtractionMethod.NONE},
        key=list(ExtractionMethod).index,
    )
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
        ocr_used=any(p.method == ExtractionMethod.OCR for p in pages.values()),
        ocr_available=ocr_ok,
        assessment=assessment,
        outcome=outcome,
        title=title,
        duration_seconds=round(time.perf_counter() - started, 3),
    )
