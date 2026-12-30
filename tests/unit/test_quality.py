from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from pdfmd.models import (
    Assessment,
    ConversionResult,
    ExtractionMethod,
    FailureStage,
    Issue,
    IssueCategory,
    OutcomeKind,
    PageAnalysis,
    PageResult,
    Severity,
    SourceDocument,
)
from pdfmd.quality import detectors
from pdfmd.quality.analyzer import classify, number_issues
from pdfmd.quality.recommendations import DEFAULT_RECOMMENDATIONS, recommendation_for
from pdfmd.quality.report import render_failure_report, render_report


def _issue(
    sev: Severity, page: int | None = 1, cat: IssueCategory = IssueCategory.MISSING_TEXT
) -> Issue:
    return Issue(
        severity=sev,
        category=cat,
        page=page,
        description="d",
        recommendation=recommendation_for(cat),
    )


def test_every_category_has_recommendation() -> None:
    assert set(DEFAULT_RECOMMENDATIONS) == set(IssueCategory)
    assert all(len(v) > 30 for v in DEFAULT_RECOMMENDATIONS.values())
    assert recommendation_for(IssueCategory.MATH, "Extra.").endswith("Extra.")


def test_classify() -> None:
    assert classify([]) == Assessment.PASSED
    assert classify([_issue(Severity.INFO)]) == Assessment.PASSED
    assert classify([_issue(Severity.WARNING)]) == Assessment.PASSED_WITH_WARNINGS
    assert (
        classify([_issue(Severity.WARNING), _issue(Severity.CRITICAL)]) == Assessment.FAILED_QUALITY
    )


def test_number_issues_sorted_by_page_and_severity() -> None:
    issues = number_issues(
        [_issue(Severity.INFO, 2), _issue(Severity.CRITICAL, 2), _issue(Severity.WARNING, None)]
    )
    assert [i.id for i in issues] == ["Q001", "Q002", "Q003"]
    assert issues[0].page is None and issues[1].severity == Severity.CRITICAL


def _result(issues: list[Issue], outcome: OutcomeKind = OutcomeKind.COMPLETE) -> ConversionResult:
    return ConversionResult(
        source_name="a.pdf",
        page_count=2,
        markdown="x",
        pages=[],
        analyses=[],
        issues=number_issues(issues),
        methods=[ExtractionMethod.PRIMARY],
        ocr_requested=True,
        ocr_used=False,
        ocr_available=False,
        assessment=classify(issues),
        outcome=outcome,
    )


def test_report_contains_required_sections_and_fields() -> None:
    issue = _issue(Severity.WARNING, cat=IssueCategory.LOST_TABLE_STRUCTURE)
    issue.suggested_markdown = "| a |\n|---|"
    issue.original_excerpt = "orig"
    issue.converted_excerpt = "conv"
    issue.location = "table 1"
    src = SourceDocument(name="a.pdf", drive_file_id="FID", relative_path="sub/a.pdf")
    text = render_report(
        result=_result([issue, _issue(Severity.INFO, 2)]),
        source=src,
        source_key="k",
        generated=datetime(2026, 1, 1, tzinfo=UTC),
        converted_path=Path("out/converted/a.md"),
        report_path=Path("out/reports/a_conversion_report.md"),
        notes=["note one"],
    )
    for needle in [
        "## Document Information",
        "## Conversion Summary",
        "## Detailed Findings",
        "## Review Checklist",
        "## Final Assessment",
        "Google Drive file ID | FID",
        "Requested, but OCR engine unavailable",
        "pdfmd_source_key: k",
        "note one",
        "**Original content excerpt:** `orig`",
        "**Converted content excerpt:** `conv`",
        "Content location | table 1",
        "````markdown",
        "Limitations of automated verification",
        "Passed with warnings",
        "- [ ] **Q001**",
    ]:
        assert needle in text, needle


def test_report_no_issues_and_failed_quality_variants() -> None:
    src = SourceDocument(name="a.pdf")
    clean = render_report(
        result=_result([]),
        source=src,
        source_key="k",
        generated=datetime.now(UTC),
        converted_path=Path("c.md"),
        report_path=Path("r.md"),
    )
    assert "No issues were detected" in clean and "**Final assessment: Passed**" in clean
    failed = render_report(
        result=_result([_issue(Severity.CRITICAL)], OutcomeKind.FAILED),
        source=src,
        source_key="k",
        generated=datetime.now(UTC),
        converted_path=None,
        report_path=Path("r.md"),
    )
    assert "no converted Markdown file was written" in failed
    partial = render_report(
        result=_result([_issue(Severity.CRITICAL)], OutcomeKind.PARTIAL),
        source=src,
        source_key="k",
        generated=datetime.now(UTC),
        converted_path=Path("c.md"),
        report_path=Path("r.md"),
    )
    assert "partially converted" in partial


def test_report_includes_page_diagnostics_without_claiming_accuracy() -> None:
    result = _result([_issue(Severity.WARNING, 1)])
    result.pages = [
        PageResult(
            number=1,
            markdown="one two\n\n| A | B |\n|---|---|\n| 1 | 2 |",
            method=ExtractionMethod.PRIMARY,
            word_coverage=0.75,
        ),
        PageResult(
            number=2,
            markdown="recognized words",
            method=ExtractionMethod.OCR,
            ocr_confidence=81.5,
        ),
    ]
    result.analyses = [
        PageAnalysis(number=1, native_word_count=4, image_count=2),
        PageAnalysis(number=2, is_scanned=True, image_count=1),
    ]
    text = render_report(
        result=result,
        source=SourceDocument(name="a.pdf"),
        source_key="k",
        generated=datetime.now(UTC),
        converted_path=Path("c.md"),
        report_path=Path("r.md"),
    )
    assert "## Page Diagnostics" in text
    assert "| 1 | pymupdf4llm | 6 | 75% | n/a | 2 | 1 | 1 warning" in text
    assert "| 2 | tesseract-ocr | 2 | n/a | 81.5% | 1 | 0 | none" in text
    assert "not a measure of accuracy" in text


def test_failure_report() -> None:
    src = SourceDocument(name="x.pdf")
    for stage, error, advice in [
        (FailureStage.CONVERSION, "x.pdf is encrypted and requires a password", "password"),
        (FailureStage.DOWNLOAD, "network down", "network"),
        (FailureStage.QUALITY, "crash", "bug"),
        (FailureStage.CONVERSION, "Malformed PDF", "damaged"),
    ]:
        text = render_failure_report(
            source=src,
            source_key="k",
            generated=datetime.now(UTC),
            stage=stage,
            error=error,
            report_path=Path("r.md"),
            diagnostics=["diag"],
        )
        assert "Processing failed" in text and stage.value in text and advice in text
        assert "No converted Markdown file was written" in text


# ---- tables with merged cells ----------------------------------------------------

MERGED: detectors.Table = [
    ["Uppgift", "Ansvarig", None],
    ["Städa", "Alla mekaniker", None],
    ["Låsa", "Vakten", "Förmannen"],
]


def test_merged_cells_in_the_right_place_are_confirmed() -> None:
    right = "|Uppgift|Ansvarig||\n|---|---|---|\n|Städa|Alla mekaniker||\n|Låsa|Vakten|Förmannen|"
    assert detectors._is_confirmed(MERGED, right)
    wrong = right.replace("|Städa|Alla mekaniker||", "|Städa||Alla mekaniker|")
    assert not detectors._is_confirmed(MERGED, wrong)


def test_note_across_a_table_may_be_a_paragraph() -> None:
    table: detectors.Table = [["Däck", "Tryck"], ["Mät varje vecka", None], ["Smalt", "6 bar"]]
    md = "|Däck|Tryck|\n|---|---|\n|Smalt|6 bar|\n\nMät varje vecka"
    assert detectors._is_confirmed(table, md)


def test_cell_over_several_rows() -> None:
    table: detectors.Table = [["Hjul", "Ekrar Fälg"], [None, "Nav"]]
    divided = "|Hjul|Ekrar Fälg|\n|---|---|\n|Hjul|Nav|"
    assert detectors._is_confirmed(table, divided)
    assert not detectors._is_confirmed(table, divided.replace("|Hjul|Nav|", "|Nav|Hjul|"))


def test_table_joined_with_another_is_not_lost() -> None:
    md = "|Däck|Tryck|\n|---|---|\n|Smalt|6 bar|\n|Brett|3 bar|"
    assert detectors._is_in_tables([["Smalt", "6 bar"], ["Brett", "3 bar"]], md)
    assert not detectors._is_in_tables([["Kedja", "Olja"]], md)
