"""Regenerate the synthetic test PDFs.

Usage::

    python tests/fixtures/generate_fixtures.py

All fixtures are synthetic (no personal data). ``sample.pdf`` is also copied
into ``src/pdfmd/resources/`` because ``pdfmd test`` ships with it.
Requires the ``dev`` extra (reportlab).
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pymupdf
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import (
    Frame,
    ListFlowable,
    ListItem,
    PageBreak,
    PageTemplate,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)
from reportlab.platypus.doctemplate import BaseDocTemplate

HERE = Path(__file__).resolve().parent
RESOURCES = HERE.parents[1] / "src" / "pdfmd" / "resources"
STYLES = getSampleStyleSheet()
BODY = STYLES["BodyText"]
FOOT = ParagraphStyle("foot", parent=BODY, fontSize=7, leading=8)

LOREM = (
    "Reliable document conversion requires careful attention to structure. Each paragraph "
    "in this fixture is written so that automated tests can verify that the text survives "
    "conversion without loss, duplication or reordering."
)


def _build(path: Path, story: list[object], title: str) -> None:
    doc = SimpleDocTemplate(str(path), pagesize=A4, title=title, author="pdfmd test suite")
    doc.build(story)


def sample(path: Path) -> None:
    grid = TableStyle(
        [
            ("GRID", (0, 0), (-1, -1), 0.5, colors.black),
            ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey),
        ]
    )
    story: list[object] = [
        Paragraph("PDF Conversion Test Document", STYLES["Title"]),
        Paragraph("1. Introduction", STYLES["Heading1"]),
        Paragraph(LOREM, BODY),
        Paragraph(
            "Special characters: café, naïve, façade, Zürich, € 1,234.56, “curly quotes”, "
            "em — dash, α β γ, ©, ®, ½.",
            BODY,
        ),
        Paragraph(
            "For more information visit <a href='https://example.com/pdfmd/docs' color='blue'>"
            "the project documentation</a> or the <a href='https://example.org/faq' "
            "color='blue'>frequently asked questions</a>.",
            BODY,
        ),
        Paragraph("1.1 Key Features", STYLES["Heading2"]),
        ListFlowable(
            [
                ListItem(Paragraph("Local-only output", BODY)),
                ListItem(Paragraph("Read-only Google Drive input", BODY)),
                ListItem(Paragraph("Conversion quality reports", BODY)),
            ],
            bulletType="bullet",
        ),
        Paragraph("1.2 Processing Steps", STYLES["Heading2"]),
        ListFlowable(
            [
                ListItem(Paragraph("Download the source PDF", BODY)),
                ListItem(Paragraph("Convert the document locally", BODY)),
                ListItem(Paragraph("Review the quality report", BODY)),
            ],
            bulletType="1",
        ),
        PageBreak(),
        Paragraph("2. Quarterly Results", STYLES["Heading1"]),
        Paragraph("The following table summarises regional results for the first half year.", BODY),
        Spacer(1, 8),
        Table(
            [
                ["Region", "Q1", "Q2", "Change"],
                ["North", "120", "135", "+12.5%"],
                ["South", "98", "110", "+12.2%"],
                ["West", "143", "150", "+4.9%"],
            ],
            style=grid,
        ),
        Spacer(1, 12),
        Paragraph("2.1 Observations", STYLES["Heading2"]),
        Paragraph("All regions improved compared with the previous quarter. " + LOREM, BODY),
        PageBreak(),
        Paragraph("3. Conclusion", STYLES["Heading1"]),
        Paragraph(
            "The conversion pipeline must preserve headings, lists, tables and links. "
            "Unique verification phrase: zebra-quartz-nine.",
            BODY,
        ),
    ]
    _build(path, story, "PDF Conversion Test Document")


def multicolumn(path: Path) -> None:
    doc = BaseDocTemplate(str(path), pagesize=A4, title="Two Column Layout")
    w, h = A4
    gap = 1 * cm
    col_w = (w - 4 * cm - gap) / 2
    frames = [
        Frame(2 * cm, 2 * cm, col_w, h - 4 * cm, id="left"),
        Frame(2 * cm + col_w + gap, 2 * cm, col_w, h - 4 * cm, id="right"),
    ]
    doc.addPageTemplates([PageTemplate(id="two", frames=frames)])
    story: list[object] = [Paragraph("Two Column Article", STYLES["Heading1"])]
    for i in range(1, 9):
        story.append(Paragraph(f"Paragraph {i} begins here. " + LOREM + " " + LOREM, BODY))
        story.append(Spacer(1, 6))
    doc.build(story)


def math(path: Path) -> None:
    story = [
        Paragraph("Mathematical Notes", STYLES["Heading1"]),
        Paragraph("The sum ∑ x² over all x ∈ ℝ satisfies ∫ f(x) dx ≤ ∞ and α ≠ β ± γ.", BODY),
        Paragraph("For all ε > 0 there exists δ such that |x − a| < δ ⇒ |f(x) − L| < ε.", BODY),
    ]
    _build(path, story, "Math Notes")


def footnotes(path: Path) -> None:
    story = [
        Paragraph("Footnote Example", STYLES["Heading1"]),
        Paragraph("This statement needs a citation.¹ Another claim follows.²", BODY),
        Paragraph(LOREM + " " + LOREM, BODY),
        Paragraph(LOREM + " " + LOREM, BODY),
        Spacer(1, 480),
        Paragraph("1 Smith, J. A study of document conversion, 2024, page 12.", FOOT),
        Paragraph("2 Doe, A. Markdown in practice, second edition, 2023.", FOOT),
    ]
    _build(path, story, "Footnotes")


def empty_page(path: Path) -> None:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "This document has a blank second page.", fontsize=12)
    doc.new_page()
    page = doc.new_page()
    page.insert_text((72, 72), "Third page text after the blank page.", fontsize=12)
    doc.set_metadata({"title": "Empty Page Example"})
    doc.save(str(path))


def _text_image_png(lines: list[str]) -> bytes:
    src = pymupdf.open()
    page = src.new_page(width=595, height=842)
    y = 100.0
    for line in lines:
        page.insert_text((72, y), line, fontsize=16)
        y += 30
    png: bytes = page.get_pixmap(dpi=200).tobytes("png")
    src.close()
    return png


def scanned(path: Path) -> None:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    png = _text_image_png(
        [
            "Scanned Invoice Summary",
            "This page was scanned from paper.",
            "Total amount due is 450 dollars.",
            "Thank you for your business.",
        ]
    )
    page.insert_image(page.rect, stream=png)
    doc.set_metadata({"title": "Scanned Page Example"})
    doc.save(str(path))


def with_image(path: Path) -> None:
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 72), "Figure 1 below shows the system overview diagram.", fontsize=12)
    png = _text_image_png(["Diagram"])
    page.insert_image(pymupdf.Rect(72, 100, 523, 500), stream=png)
    page.insert_text((72, 540), "The figure is followed by explanatory text.", fontsize=12)
    doc.save(str(path))


def complex_table(path: Path) -> None:
    style = TableStyle(
        [
            ("GRID", (0, 0), (-1, -1), 0.5, colors.black),
            ("SPAN", (1, 0), (2, 0)),
            ("SPAN", (0, 1), (0, 2)),
        ]
    )
    story = [
        Paragraph("Complex Table", STYLES["Heading1"]),
        Table(
            [
                ["Product", "Sales", "", "Notes"],
                ["Widgets", "2023", "2024", "Merged rows"],
                ["", "100", "140", "Growth"],
                ["Gadgets", "80", "95", "Stable"],
            ],
            style=style,
        ),
    ]
    _build(path, story, "Complex Table")


def corrupted(path: Path) -> None:
    path.write_bytes(b"%PDF-1.7\n1 0 obj << /Type /Catalog >>\nthis is not a valid pdf body\n%%EOF")


def not_a_pdf(path: Path) -> None:
    path.write_text("This is plain text with a .pdf extension.\n", encoding="utf-8")


def encrypted(path: Path) -> None:
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "Secret content", fontsize=12)
    doc.save(str(path), encryption=pymupdf.PDF_ENCRYPT_AES_256, owner_pw="owner", user_pw="user")


def broken_links(path: Path) -> None:
    """A link whose anchor area has no text, so it cannot be restored."""
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "Links page with an invisible link area below.", fontsize=12)
    page.insert_link(
        {
            "kind": pymupdf.LINK_URI,
            "from": pymupdf.Rect(72, 300, 200, 320),
            "uri": "https://example.net/hidden",
        }
    )
    doc.save(str(path))


def main() -> None:
    generators = {
        "sample.pdf": sample,
        "multicolumn.pdf": multicolumn,
        "math.pdf": math,
        "footnotes.pdf": footnotes,
        "empty_page.pdf": empty_page,
        "scanned.pdf": scanned,
        "with_image.pdf": with_image,
        "complex_table.pdf": complex_table,
        "corrupted.pdf": corrupted,
        "not_a_pdf.pdf": not_a_pdf,
        "encrypted.pdf": encrypted,
        "broken_links.pdf": broken_links,
    }
    for name, func in generators.items():
        func(HERE / name)
        print(f"wrote {name}")
    shutil.copyfile(HERE / "sample.pdf", RESOURCES / "sample.pdf")
    print("copied sample.pdf to package resources")


if __name__ == "__main__":
    main()
