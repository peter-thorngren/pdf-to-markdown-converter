"""Swedish layout and OCR on the synthetic bicycle workshop handbook."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from pdfmd.cli import app
from pdfmd.conversion import ocr_jobs
from pdfmd.conversion.engine import ConversionOptions, convert_pdf
from pdfmd.models import Assessment, ExtractionMethod, IssueCategory, Severity

FIX = Path(__file__).resolve().parents[1] / "fixtures"


def test_text_layer_repairs() -> None:
    result = convert_pdf(FIX / "swedish.pdf")
    md = result.markdown
    assert "- 1 Allmänt … 2\n  - 1.1 Översikt … 2" in md
    assert "    - 2.1.1 Lagning … 3" in md
    assert "Byt alltid fram- och bakhjul" in md
    assert "ABS-broms" in md and "verkstadslokalen" in md
    assert "- anmäla fel på bromsar till förmannen, även när felet verkar litet\n- låsa" in md
    assert "# CYKELHANDBOK" not in md
    assert not result.ocr_used and "Verkstadschef" not in md
    image = next(i for i in result.issues if i.category == IssueCategory.UNSUPPORTED_IMAGE)
    assert "--ocr" in image.recommendation
    # The frame around "KOM IHÅG!" is not a table that got lost.
    assert not any(i.category == IssueCategory.LOST_TABLE_STRUCTURE for i in result.issues)


def test_headers_and_footers_can_be_left_out() -> None:
    md = convert_pdf(FIX / "swedish.pdf", ConversionOptions(include_headers_footers=False)).markdown
    assert "CYKELHANDBOK" not in md and "skyddsglasögon" in md


@pytest.mark.ocr
@pytest.mark.ocr_swe
def test_text_in_figure() -> None:
    result = convert_pdf(FIX / "swedish.pdf", ConversionOptions(ocr=True))
    assert result.ocr_language == "swe" and ExtractionMethod.OCR in result.methods
    assert result.assessment == Assessment.PASSED
    figure = result.markdown.index("text in the figure")
    for label in ("> - Verkstadschef (2)", "> - Förrådsgrupp (4)", "> - Mätgrupp (3)"):
        assert result.markdown.index(label) > figure
    assert result.markdown.index("Figur 1.1") > figure
    assert "pdfmd-figure" not in result.markdown
    page = result.pages[1]
    assert (page.figure_count, page.figures_with_text) == (1, 1)


@pytest.mark.ocr
@pytest.mark.ocr_swe
def test_swedish_scan() -> None:
    result = convert_pdf(FIX / "swedish_scan.pdf", ConversionOptions(ocr=True))
    md = result.markdown
    assert result.ocr_language == "swe" and result.methods == [ExtractionMethod.OCR]
    assert "### 1.1 Översikt" in md
    assert "Byt alltid fram- och bakhjul" in md and "verkstadslokalen" in md
    assert "- kontrollera däck, ekrar och växlar\n- anmäla fel" in md
    assert "| Smalt | 6 bar | varje vecka |" in md


@pytest.mark.ocr
def test_missing_language_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ocr_jobs, "installed_languages", lambda: ["eng"])
    result = convert_pdf(FIX / "swedish.pdf", ConversionOptions(ocr=True))
    assert result.ocr_language == "eng"
    issue = next(i for i in result.issues if "'swe' is not installed" in i.description)
    assert issue.severity == Severity.WARNING and issue.page is None


@pytest.mark.ocr
def test_ocr_language_option(tmp_path: Path) -> None:
    result = CliRunner().invoke(
        app,
        [
            "convert-file",
            "--input",
            str(FIX / "swedish_scan.pdf"),
            "--output",
            str(tmp_path / "out"),
            "--ocr",
            "--ocr-language",
            "eng",
        ],
    )
    assert result.exit_code in (0, 2), result.output
    report = next((tmp_path / "out").rglob("*_conversion_report.md")).read_text(encoding="utf-8")
    assert "language: eng" in report
