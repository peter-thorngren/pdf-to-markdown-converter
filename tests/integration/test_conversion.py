"""Conversion regression tests on the synthetic fixtures."""

from __future__ import annotations

import re
import socket
from pathlib import Path
from typing import Any

import pymupdf
import pytest

from pdfmd.conversion import engine, ocr_jobs
from pdfmd.conversion.engine import ConversionOptions, convert_pdf
from pdfmd.models import (
    Assessment,
    ExtractionMethod,
    IssueCategory,
    OutcomeKind,
    RecoveryStatus,
    Severity,
)
from pdfmd.utils.errors import ConversionError

FIX = Path(__file__).resolve().parents[1] / "fixtures"


def categories(result: Any) -> set[IssueCategory]:
    return {i.category for i in result.issues}


@pytest.fixture(scope="module")
def sample() -> Any:
    return convert_pdf(FIX / "sample.pdf")


def test_sample_regression(sample: Any) -> None:
    md = sample.markdown
    assert sample.page_count == 3
    assert sample.assessment == Assessment.PASSED and sample.outcome == OutcomeKind.COMPLETE
    assert sample.title == "PDF Conversion Test Document"
    for heading in [
        "# 1. Introduction",
        "## 1.1 Key Features",
        "# 2. Quarterly Results",
        "# 3. Conclusion",
    ]:
        assert re.search(rf"^{re.escape(heading)}$", md, re.M), heading
    assert "- Local-only output\n- Read-only Google Drive input\n- Conversion quality reports" in md
    assert (
        "1. Download the source PDF\n2. Convert the document locally\n3. Review the quality report"
        in md
    )
    assert re.search(r"^\|\s*Region\s*\|\s*Q1\s*\|\s*Q2\s*\|\s*Change\s*\|$", md, re.M)
    assert "|North|120|135|+12.5%|" in md.replace(" ", "")
    assert "[the project documentation](https://example.com/pdfmd/docs)" in md
    assert "[frequently asked questions](https://example.org/faq)" in md
    assert "café, naïve, façade, Zürich, € 1,234.56, “curly quotes”" in md
    assert "<!-- pdfmd:page 3 -->" in md
    assert (
        md.index("Introduction") < md.index("Quarterly") < md.index("Conclusion")
    )  # reading order
    assert all(p.word_coverage >= 0.95 for p in sample.pages)


def test_sample_links_restored_reported(sample: Any) -> None:
    link_issues = [i for i in sample.issues if i.category == IssueCategory.MISSING_LINKS]
    assert link_issues and all(i.recovery == RecoveryStatus.RECOVERED for i in link_issues)


def test_options_disable_page_markers() -> None:
    result = convert_pdf(FIX / "sample.pdf", ConversionOptions(page_markers=False))
    assert "pdfmd:page" not in result.markdown


@pytest.mark.parametrize(
    ("fixture", "assessment", "expected"),
    [
        ("multicolumn.pdf", Assessment.PASSED, {IssueCategory.READING_ORDER}),
        ("math.pdf", Assessment.PASSED_WITH_WARNINGS, {IssueCategory.MATH}),
        ("footnotes.pdf", Assessment.PASSED, {IssueCategory.FOOTNOTES}),
        ("empty_page.pdf", Assessment.PASSED, {IssueCategory.EMPTY_PAGE}),
        ("with_image.pdf", Assessment.PASSED, {IssueCategory.UNSUPPORTED_IMAGE}),
        ("complex_table.pdf", Assessment.PASSED_WITH_WARNINGS, {IssueCategory.COMPLEX_TABLE}),
        ("broken_links.pdf", Assessment.PASSED_WITH_WARNINGS, {IssueCategory.MISSING_LINKS}),
    ],
)
def test_difficult_fixtures(
    fixture: str, assessment: Assessment, expected: set[IssueCategory]
) -> None:
    result = convert_pdf(FIX / fixture)
    assert result.assessment == assessment
    assert expected <= categories(result)
    assert all(i.recommendation for i in result.issues)


def test_multicolumn_reading_order_recovered() -> None:
    result = convert_pdf(FIX / "multicolumn.pdf")
    positions = [result.markdown.index(f"Paragraph {i} begins") for i in range(1, 9)]
    assert positions == sorted(positions)
    assert result.methods == [ExtractionMethod.PRIMARY_COLUMNS]
    issue = next(i for i in result.issues if i.category == IssueCategory.READING_ORDER)
    assert issue.severity == Severity.INFO and issue.recovery == RecoveryStatus.RECOVERED


def test_multicolumn_unrecoverable_order_is_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(engine, "extract_legacy_page", lambda doc, n: None)
    result = convert_pdf(FIX / "multicolumn.pdf")
    issue = next(i for i in result.issues if i.category == IssueCategory.READING_ORDER)
    assert (
        issue.severity == Severity.WARNING and result.assessment == Assessment.PASSED_WITH_WARNINGS
    )


def test_multicolumn_in_order_is_info(monkeypatch: pytest.MonkeyPatch) -> None:
    import pymupdf4llm.helpers.pymupdf_rag as rag

    monkeypatch.setattr(
        engine,
        "extract_primary",
        lambda doc, **k: {1: rag.to_markdown(doc, pages=[0], show_progress=False)},
    )
    result = convert_pdf(FIX / "multicolumn.pdf")
    assert IssueCategory.MULTI_COLUMN in categories(result)


def test_scanned_without_ocr_fails_quality() -> None:
    result = convert_pdf(FIX / "scanned.pdf", ConversionOptions(ocr=False))
    assert result.outcome == OutcomeKind.FAILED
    assert result.assessment == Assessment.FAILED_QUALITY
    scanned = [i for i in result.issues if i.category == IssueCategory.SCANNED_PAGE]
    assert scanned[0].severity == Severity.CRITICAL and "--ocr" in scanned[0].recommendation


def test_scanned_ocr_requested_but_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(engine, "ocr_status", lambda: (False, "missing"))
    result = convert_pdf(FIX / "scanned.pdf", ConversionOptions(ocr=True))
    issue = next(i for i in result.issues if i.category == IssueCategory.SCANNED_PAGE)
    assert issue.recovery == RecoveryStatus.FAILED and "not available" in issue.recommendation
    assert not result.ocr_available


@pytest.mark.ocr
def test_scanned_with_ocr() -> None:
    result = convert_pdf(FIX / "scanned.pdf", ConversionOptions(ocr=True))
    assert result.ocr_used and result.methods == [ExtractionMethod.OCR]
    assert result.outcome == OutcomeKind.COMPLETE
    assert "produced by local OCR" in result.markdown
    assert "450 dollars" in result.markdown
    assert result.pages[0].ocr_confidence and result.pages[0].ocr_confidence > 60


def test_ocr_low_confidence_flagged(monkeypatch: pytest.MonkeyPatch) -> None:
    from pdfmd.conversion.ocr import OcrResult

    monkeypatch.setattr(engine, "ocr_status", lambda: (True, "fake"))
    monkeypatch.setattr(
        ocr_jobs,
        "recognise_page",
        lambda *a, **k: OcrResult("blurry words here", 52.0, 3, ["blurry", "wrds"]),
    )
    result = convert_pdf(FIX / "scanned.pdf", ConversionOptions(ocr=True))
    unc = next(i for i in result.issues if i.category == IssueCategory.OCR_UNCERTAINTY)
    assert unc.severity == Severity.CRITICAL and "wrds" in (unc.converted_excerpt or "")
    assert result.outcome == OutcomeKind.PARTIAL


def test_ocr_exception_recorded(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*a: object, **k: object) -> None:
        raise RuntimeError("tesseract crashed")

    monkeypatch.setattr(engine, "ocr_status", lambda: (True, "fake"))
    monkeypatch.setattr(ocr_jobs, "recognise_page", boom)
    result = convert_pdf(FIX / "scanned.pdf", ConversionOptions(ocr=True))
    assert IssueCategory.EXTRACTION_EXCEPTION in categories(result)


def test_primary_engine_failure_falls_back_to_pdfplumber(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*a: object, **k: object) -> None:
        raise RuntimeError("engine exploded")

    monkeypatch.setattr(engine, "extract_primary", boom)
    result = convert_pdf(FIX / "sample.pdf")
    assert ExtractionMethod.SECONDARY in result.methods
    assert "zebra-quartz-nine" in result.markdown
    exc_issues = [i for i in result.issues if i.category == IssueCategory.EXTRACTION_EXCEPTION]
    assert exc_issues and all(i.recovery == RecoveryStatus.RECOVERED for i in exc_issues)
    assert "secondary extraction (pdfplumber)" in result.markdown


def test_short_page_lost_by_primary_is_recovered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "short.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((72, 72), "Total 42")
        doc.save(path)
    monkeypatch.setattr(engine, "extract_primary", lambda doc, **k: {1: ""})
    result = convert_pdf(path)
    assert "Total 42" in result.markdown
    assert result.pages[0].method == ExtractionMethod.TEXT_LAYER
    issue = next(i for i in result.issues if i.category == IssueCategory.MISSING_TEXT)
    assert issue.recovery == RecoveryStatus.RECOVERED
    assert result.outcome == OutcomeKind.COMPLETE


def test_short_page_loss_is_critical_if_recovery_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "short.pdf"
    with pymupdf.open() as doc:
        doc.new_page().insert_text((72, 72), "Total 42")
        doc.new_page().insert_text((72, 72), "A second page with enough words to keep")
        doc.save(path)
    monkeypatch.setattr(engine, "extract_primary", lambda doc, **k: {1: "", 2: doc[1].get_text()})
    monkeypatch.setattr(engine, "_text_layer", lambda page: "")
    result = convert_pdf(path)
    issue = next(i for i in result.issues if i.category == IssueCategory.MISSING_TEXT)
    assert issue.page == 1 and issue.severity == Severity.CRITICAL
    assert issue.recovery == RecoveryStatus.FAILED
    assert result.outcome == OutcomeKind.PARTIAL


def test_short_rotated_page_is_recovered_without_headers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "short-rotated.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((72, 72), "Total 42")
        page.set_rotation(90)
        doc.save(path)
    monkeypatch.setattr(engine, "extract_primary", lambda doc, **k: {1: ""})
    result = convert_pdf(path, ConversionOptions(include_headers_footers=False))
    assert "Total 42" in result.markdown
    assert result.pages[0].method == ExtractionMethod.TEXT_LAYER


def test_missing_text_counts_repeated_word_occurrences(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "repeated.pdf"
    with pymupdf.open() as doc:
        doc.new_page().insert_text((72, 72), "one one one one one one one one one one")
        doc.save(path)
    monkeypatch.setattr(
        engine, "extract_primary", lambda doc, **k: {1: "one one one one one one one one"}
    )
    monkeypatch.setattr(engine.SecondaryExtractor, "page_text", lambda self, n: "")
    result = convert_pdf(path)
    issue = next(i for i in result.issues if i.category == IssueCategory.MISSING_TEXT)
    assert "2 word occurrences missing" in issue.description
    assert issue.original_excerpt == "one one"


def test_corrupt_primary_output_recovers_cleaner_native_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "corrupt-extraction.pdf"
    text = "These six words belong to this page."
    with pymupdf.open() as doc:
        doc.new_page().insert_text((72, 72), text)
        doc.save(path)
    monkeypatch.setattr(engine, "extract_primary", lambda doc, **k: {1: text + " �" * 20})
    result = convert_pdf(path)
    assert result.pages[0].method == ExtractionMethod.TEXT_LAYER
    assert text in result.markdown and "�" not in result.markdown
    assert any(
        i.category == IssueCategory.MISSING_TEXT and i.recovery == RecoveryStatus.RECOVERED
        for i in result.issues
    )
    assert result.outcome == OutcomeKind.COMPLETE


def test_corrupt_primary_output_is_kept_if_fallback_loses_extra_words(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "extra-words.pdf"
    text = "These six words belong to this page."
    with pymupdf.open() as doc:
        doc.new_page().insert_text((72, 72), text)
        doc.save(path)
    primary = text + " extra content must not disappear " * 3 + " �" * 20
    monkeypatch.setattr(engine, "extract_primary", lambda doc, **k: {1: primary})
    result = convert_pdf(path)
    assert result.pages[0].method == ExtractionMethod.PRIMARY
    assert "extra content must not disappear" in result.markdown
    assert result.outcome == OutcomeKind.PARTIAL


def test_missing_text_detected_when_engine_drops_content(monkeypatch: pytest.MonkeyPatch) -> None:
    """Simulate the primary engine silently dropping text and the fallback being unavailable."""
    monkeypatch.setattr(
        engine,
        "extract_primary",
        lambda doc, **k: {1: "# PDF Conversion Test Document", 2: "", 3: ""},
    )
    monkeypatch.setattr(engine.SecondaryExtractor, "page_text", lambda self, n: "")
    result = convert_pdf(FIX / "sample.pdf")
    missing = [i for i in result.issues if i.category == IssueCategory.MISSING_TEXT]
    assert {i.page for i in missing} == {1, 2, 3}
    assert all(
        i.severity == Severity.CRITICAL and i.recovery == RecoveryStatus.FAILED for i in missing
    )
    assert result.outcome == OutcomeKind.PARTIAL and result.assessment == Assessment.FAILED_QUALITY


def test_lost_table_suggestion(monkeypatch: pytest.MonkeyPatch) -> None:
    real = engine.extract_primary

    def flatten(doc: Any, **k: Any) -> dict[int, str]:
        pages = real(doc, **k)
        pages[2] = (
            re.sub(r"^\|.*\|$\n?", "", pages[2], flags=re.M)
            + "\nRegion Q1 Q2 Change North 120 135 +12.5% South 98 110 +12.2% West 143 150 +4.9%"
        )
        return pages

    monkeypatch.setattr(engine, "extract_primary", flatten)
    result = convert_pdf(FIX / "sample.pdf")
    lost = next(i for i in result.issues if i.category == IssueCategory.LOST_TABLE_STRUCTURE)
    assert lost.page == 2 and lost.recovery == RecoveryStatus.SUGGESTION
    assert "| Region | Q1 | Q2 | Change |" in (lost.suggested_markdown or "")


def test_heading_detection(monkeypatch: pytest.MonkeyPatch) -> None:
    real = engine.extract_primary

    def demote(doc: Any, **k: Any) -> dict[int, str]:
        pages = real(doc, **k)
        return {n: re.sub(r"^#+\s+", "", t, flags=re.M) if n == 1 else t for n, t in pages.items()}

    monkeypatch.setattr(engine, "extract_primary", demote)
    result = convert_pdf(FIX / "sample.pdf")
    heads = [
        i for i in result.issues if i.category == IssueCategory.INCORRECT_HEADINGS and i.page == 1
    ]
    assert heads and "Key Features" in (heads[0].original_excerpt or "")
    assert "# 1. Introduction" in result.markdown  # very large print is restored


def test_special_character_corruption(monkeypatch: pytest.MonkeyPatch) -> None:
    real = engine.extract_primary

    def corrupt(doc: Any, **k: Any) -> dict[int, str]:
        pages = real(doc, **k)
        pages[1] = pages[1].replace("café", "caf�").replace("€", "(cid:128)")
        return pages

    monkeypatch.setattr(engine, "extract_primary", corrupt)
    result = convert_pdf(FIX / "sample.pdf")
    special = [i for i in result.issues if i.category == IssueCategory.SPECIAL_CHARACTERS]
    assert len(special) == 2


def test_reading_order_problem_detected(monkeypatch: pytest.MonkeyPatch) -> None:
    real = engine.extract_primary

    def shuffle(doc: Any, **k: Any) -> dict[int, str]:
        pages = real(doc, **k)
        paras = pages[1].split("\n\n")
        pages[1] = "\n\n".join(paras[::-1])
        return pages

    monkeypatch.setattr(engine, "extract_primary", shuffle)
    result = convert_pdf(FIX / "multicolumn.pdf")
    assert IssueCategory.READING_ORDER in categories(result)


def test_heading_hierarchy_jump(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        engine,
        "extract_primary",
        lambda doc, **k: {
            1: "# Top\n\n### Skipped level\n\n" + doc[0].get_text(),
            2: doc[1].get_text(),
            3: doc[2].get_text(),
        },
    )
    result = convert_pdf(FIX / "sample.pdf")
    assert any(
        i.category == IssueCategory.INCORRECT_HEADINGS and "H1 to H3" in i.description
        for i in result.issues
    )


@pytest.mark.parametrize(
    ("fixture", "message"),
    [("corrupted.pdf", "no pages"), ("not_a_pdf.pdf", "not a PDF"), ("encrypted.pdf", "password")],
)
def test_unconvertible_files(fixture: str, message: str) -> None:
    with pytest.raises(ConversionError, match=message):
        convert_pdf(FIX / fixture)


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ConversionError, match="not found"):
        convert_pdf(tmp_path / "nope.pdf")


def test_truncated_pdf(tmp_path: Path) -> None:
    data = (FIX / "sample.pdf").read_bytes()
    bad = tmp_path / "trunc.pdf"
    bad.write_bytes(data[: len(data) // 3])
    try:
        result = convert_pdf(bad)
    except ConversionError:
        return  # acceptable: clearly reported failure
    assert result.page_count >= 1  # PyMuPDF repaired it; must still be assessed


def test_local_conversion_works_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_network(*a: object, **k: object) -> None:
        raise AssertionError("network access attempted during local conversion")

    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setattr(socket, "create_connection", no_network)
    result = convert_pdf(FIX / "sample.pdf")
    assert result.outcome == OutcomeKind.COMPLETE
