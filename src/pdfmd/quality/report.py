"""Markdown rendering of conversion quality reports and failure reports."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from pdfmd import __version__
from pdfmd.conversion.markdown import count_tables
from pdfmd.models import (
    Assessment,
    ConversionResult,
    ExtractionMethod,
    FailureStage,
    Issue,
    Severity,
    SourceDocument,
)
from pdfmd.utils.text import strip_markdown, words

LIMITATIONS = (
    "Automated verification compares the converted Markdown with the PDF's own text layer "
    "and with an independent parser (pdfplumber). It can detect missing words, lost tables, "
    "missing links, undecodable characters, scanned pages and structural anomalies, but it "
    "**cannot** confirm that wording, numbers, table cell alignment, reading order or heading "
    "levels are semantically correct. Optional local OCR can recover text inside images, "
    "but its output and confidence scores still require review. A result of "
    "*Passed* means no problems were detected, not that the conversion is guaranteed to be "
    "accurate. Review important documents against the original PDF."
)

_ICON = {Severity.CRITICAL: "🔴 Critical", Severity.WARNING: "🟠 Warning", Severity.INFO: "🔵 Info"}


def _cell(value: object) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def _front_matter(source_key: str, assessment: str, generated: datetime) -> list[str]:
    return [
        "---",
        "document_type: pdfmd-conversion-report",
        f"pdfmd_source_key: {source_key}",
        f'assessment: "{assessment}"',
        f'generated: "{generated.isoformat(timespec="seconds")}"',
        "---",
        "",
    ]


def _info_table(rows: Sequence[tuple[str, object]]) -> list[str]:
    out = ["| Field | Value |", "|---|---|"]
    out += [f"| {k} | {_cell(v)} |" for k, v in rows]
    return out


def render_report(
    *,
    result: ConversionResult,
    source: SourceDocument,
    source_key: str,
    generated: datetime,
    converted_path: Path | None,
    report_path: Path,
    notes: Sequence[str] = (),
) -> str:
    issues = result.issues
    crit = [i for i in issues if i.severity == Severity.CRITICAL]
    warn = [i for i in issues if i.severity == Severity.WARNING]
    info = [i for i in issues if i.severity == Severity.INFO]
    pages_with_issues = sorted(
        {i.page for i in issues if i.page is not None and i.severity != Severity.INFO}
    )
    methods = ", ".join(m.value for m in result.methods) or ExtractionMethod.NONE.value
    if result.ocr_used:
        whole = sum(1 for p in result.pages if p.method == ExtractionMethod.OCR)
        figures = sum(p.figures_with_text for p in result.pages)
        ocr_status = (
            f"Used on {whole} page(s) and {figures} figure(s) "
            f"(Tesseract, local, language: {result.ocr_language or 'unknown'})"
        )
    elif result.ocr_requested and not result.ocr_available:
        ocr_status = "Requested, but OCR engine unavailable"
    elif result.ocr_requested:
        ocr_status = "Enabled; no page or figure with readable text needed OCR"
    else:
        ocr_status = "Disabled"

    lines = _front_matter(source_key, result.assessment.value, generated)
    lines += [f"# Conversion Quality Report: {source.name}", ""]
    lines += [f"**Final assessment: {result.assessment.value}**", ""]
    lines += ["## Document Information", ""]
    lines += _info_table(
        [
            ("Original PDF filename", source.name),
            ("Source location", source.relative_path or source.name),
            ("Google Drive file ID", source.drive_file_id or "n/a (local file)"),
            ("Processing timestamp", generated.isoformat(timespec="seconds")),
            ("Page count", result.page_count),
            ("Extraction method", methods),
            ("OCR status", ocr_status),
            ("Application version", f"pdfmd {__version__}"),
            (
                "Local converted file",
                str(converted_path) if converted_path else "not written (see Final Assessment)",
            ),
            ("Local report file", str(report_path)),
            ("Processing time", f"{result.duration_seconds:.2f} s"),
        ]
    )
    if notes:
        lines += ["", "**Notes:**", ""] + [f"- {n}" for n in notes]

    lines += ["", "## Conversion Summary", ""]
    lines += _info_table(
        [
            ("Pages processed", len(result.pages)),
            ("Pages with detected issues (warnings or critical)", len(pages_with_issues)),
            ("Number of issues", len(issues)),
            ("Critical issues", len(crit)),
            ("Warnings", len(warn)),
            ("Informational findings", len(info)),
            ("Conversion completeness", result.outcome.value),
        ]
    )
    if pages_with_issues:
        lines += ["", "Pages needing attention: " + ", ".join(str(p) for p in pages_with_issues)]

    lines += ["", "## Page Diagnostics", ""]
    lines += [
        "Text-layer match is a heuristic word-overlap check, not a measure of accuracy. "
        "Image counts are PDF image placements; table counts are Markdown tables, not all "
        "tables in the PDF.",
        "",
        "| Page | Extraction method | Extracted words | Text-layer match | OCR confidence | "
        "Images | Markdown tables | Findings |",
        "|---|---|---|---|---|---|---|---|",
    ]
    analyses = {analysis.number: analysis for analysis in result.analyses}
    page_issues: dict[int, Counter[Severity]] = {}
    for issue in issues:
        if issue.page is not None:
            page_issues.setdefault(issue.page, Counter())[issue.severity] += 1
    for page in result.pages:
        analysis = analyses.get(page.number)
        counts = page_issues.get(page.number, Counter())
        findings = (
            ", ".join(
                f"{counts[severity]} {severity.value}" for severity in Severity if counts[severity]
            )
            or "none"
        )
        match = (
            f"{page.word_coverage:.0%}"
            if analysis and analysis.native_word_count and page.method != ExtractionMethod.OCR
            else "n/a"
        )
        confidence = f"{page.ocr_confidence:.1f}%" if page.ocr_confidence is not None else "n/a"
        values = (
            page.number,
            page.method.value,
            len(words(strip_markdown(page.markdown))),
            match,
            confidence,
            analysis.image_count if analysis else "n/a",
            count_tables(page.markdown),
            findings,
        )
        lines.append("| " + " | ".join(_cell(value) for value in values) + " |")

    lines += ["", "## Detailed Findings", ""]
    if not issues:
        lines += ["No issues were detected by the automated checks.", ""]
    for issue in issues:
        lines += _render_issue(issue)

    lines += ["## Review Checklist", ""]
    review = [i for i in issues if i.needs_review and i.severity != Severity.INFO] + [
        i for i in issues if i.needs_review and i.severity == Severity.INFO
    ]
    if review:
        for issue in review:
            where = f"page {issue.page}" if issue.page else "document"
            lines.append(
                f"- [ ] **{issue.id}** ({where}, {issue.category.value}): {issue.recommendation}"
            )
    else:
        lines.append("- [ ] Spot-check the converted file against the original PDF.")
    lines.append("- [ ] Confirm headings, lists and tables match the original structure.")
    lines += ["", "## Final Assessment", "", f"**{result.assessment.value}**", ""]
    lines += [_assessment_text(result.assessment, converted_path is not None), ""]
    lines += ["### Limitations of automated verification", "", LIMITATIONS, ""]
    return "\n".join(lines)


def _render_issue(issue: Issue) -> list[str]:
    out = [f"### {issue.id} · {_ICON[issue.severity]} · {issue.category.value}", ""]
    rows: list[tuple[str, object]] = [
        ("Issue identifier", issue.id),
        ("Severity", issue.severity.value),
        ("Page", issue.page if issue.page is not None else "document-wide"),
    ]
    if issue.location:
        rows.append(("Content location", issue.location))
    rows += [
        ("Problem category", issue.category.value),
        ("Automatic recovery", issue.recovery.value),
    ]
    out += _info_table(rows)
    out += ["", f"**Description:** {issue.description}", ""]
    if issue.original_excerpt:
        out += [f"**Original content excerpt:** `{issue.original_excerpt}`", ""]
    if issue.converted_excerpt:
        out += [f"**Converted content excerpt:** `{issue.converted_excerpt}`", ""]
    out += [f"**Recommended action:** {issue.recommendation}", ""]
    if issue.suggested_markdown:
        out += [
            "**Suggested Markdown (from secondary extraction):**",
            "",
            "````markdown",
            issue.suggested_markdown,
            "````",
            "",
        ]
    return out


def _assessment_text(assessment: Assessment, has_output: bool) -> str:
    if assessment == Assessment.PASSED:
        return "No problems were detected. A light review is still recommended."
    if assessment == Assessment.PASSED_WITH_WARNINGS:
        return "The document was converted, but the warnings above should be reviewed."
    if assessment == Assessment.FAILED_QUALITY and has_output:
        return (
            "The document was only **partially converted**: critical issues were found. The "
            "converted file is marked as partial and must be reviewed and corrected."
        )
    if assessment == Assessment.FAILED_QUALITY:
        return (
            "No usable text could be extracted, so **no converted Markdown file was written**. "
            "Follow the recommendations above (for example, enable OCR)."
        )
    return "Processing failed; no converted Markdown file was written."


def render_failure_report(
    *,
    source: SourceDocument,
    source_key: str,
    generated: datetime,
    stage: FailureStage,
    error: str,
    report_path: Path,
    diagnostics: Sequence[str] = (),
) -> str:
    lines = _front_matter(source_key, Assessment.PROCESSING_FAILED.value, generated)
    lines += [f"# Conversion Quality Report: {source.name}", ""]
    lines += [f"**Final assessment: {Assessment.PROCESSING_FAILED.value}**", ""]
    lines += ["## Document Information", ""]
    lines += _info_table(
        [
            ("Original PDF filename", source.name),
            ("Source location", source.relative_path or source.name),
            ("Google Drive file ID", source.drive_file_id or "n/a (local file)"),
            ("Processing timestamp", generated.isoformat(timespec="seconds")),
            ("Page count", "unknown"),
            ("Extraction method", "none"),
            ("OCR status", "not reached"),
            ("Application version", f"pdfmd {__version__}"),
            ("Local converted file", "not written"),
            ("Local report file", str(report_path)),
        ]
    )
    lines += ["", "## Conversion Summary", ""]
    lines += _info_table([("Failed stage", stage.value), ("Error", error)])
    lines += ["", "## Detailed Findings", "", "### F001 · 🔴 Critical · Extraction exception", ""]
    lines += [f"**Description:** Processing stopped during the *{stage.value}* stage: {error}", ""]
    if diagnostics:
        lines += ["**Diagnostics:**", ""] + [f"- {d}" for d in diagnostics] + [""]
    lines += [f"**Recommended action:** {_failure_advice(stage, error)}", ""]
    lines += [
        "## Review Checklist",
        "",
        "- [ ] Resolve the error above and run the conversion again.",
        "",
    ]
    lines += ["## Final Assessment", "", f"**{Assessment.PROCESSING_FAILED.value}**", ""]
    lines += ["No converted Markdown file was written for this document.", ""]
    return "\n".join(lines)


def _failure_advice(stage: FailureStage, error: str) -> str:
    lowered = error.lower()
    if "password" in lowered or "encrypt" in lowered:
        return "The PDF is password-protected. Remove the password (save an unprotected copy) and retry."
    if stage == FailureStage.DOWNLOAD:
        return "Check your network connection and Drive permissions, then retry."
    if stage == FailureStage.QUALITY:
        return (
            "The quality checker crashed; retry with --verbose and report the log output as a bug."
        )
    return (
        "The file may be damaged or not a valid PDF. Open it in a PDF viewer; if it opens, "
        "re-save or print it to a new PDF and convert again."
    )
