"""Regenerate the synthetic test PDFs.

Usage::

    python tests/fixtures/generate_fixtures.py

All fixtures are synthetic (no personal data). ``sample.pdf`` is also copied
into ``src/pdfmd/resources/`` because ``pdfmd test`` ships with it.
Requires the ``dev`` extra (reportlab).
"""

from __future__ import annotations

import io
import shutil
from pathlib import Path

import pymupdf
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, A5
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas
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


SWEDISH_CONTENTS = [
    (0, "1 Allmänt", 2),
    (1, "1.1 Översikt", 2),
    (1, "1.2 Förråd och nycklar", 2),
    (0, "2 Åtgärder", 3),
    (1, "2.1 Däck och hjul", 3),
    (2, "2.1.1 Lagning", 3),
]


def _swedish_figure() -> bytes:
    """A chart with white labels on blue boxes, as an image."""
    doc = pymupdf.open()
    page = doc.new_page(width=260, height=120)
    page.draw_rect(page.rect, color=None, fill=(1, 1, 1))
    for x, y, label in (
        (75, 10, "Verkstadschef (2)"),
        (10, 70, "Förrådsgrupp (4)"),
        (140, 70, "Mätgrupp (3)"),
    ):
        page.draw_rect(pymupdf.Rect(x, y, x + 110, y + 28), color=None, fill=(0.1, 0.35, 0.65))
        page.insert_text((x + 8, y + 18), label, fontsize=11, color=(1, 1, 1))
    png: bytes = page.get_pixmap(dpi=200).tobytes("png")
    doc.close()
    return png


def swedish(path: Path) -> None:
    """Swedish text layout: hanging hyphens, dash lists, contents, frames and a figure."""
    c = Canvas(str(path), pagesize=A5, invariant=1)
    c.setTitle("Handbok för cykelverkstaden")
    left, top = 56, 470

    def start(number: int) -> None:
        c.setFont("Helvetica", 8)
        c.drawCentredString(210, 550, "CYKELHANDBOK")
        c.drawCentredString(210, 40, str(number))
        c.setFont("Helvetica", 10)

    def lines(y: float, *texts: str, x: float = left) -> float:
        for text in texts:
            c.drawString(x, y, text)
            y -= 13
        return y

    def items(y: float, *entries: tuple[str, ...]) -> float:
        for first, *more in entries:
            c.drawString(left + 7, y, "–")
            c.drawString(left + 21, y, first)
            y = lines(y - 13, *more, x=left + 21)
        return y

    start(1)
    c.setFont("Helvetica-Bold", 16)
    c.drawString(left, top + 25, "Innehåll")
    c.setFont("Helvetica", 10)
    y: float = top
    for depth, title, page in SWEDISH_CONTENTS:
        number, name = title.split(" ", 1)
        x = left + 14 * depth
        c.drawString(x, y, number)
        c.drawString(x + 28, y, name)
        begin = x + 28 + c.stringWidth(name, "Helvetica", 10) + 3
        dots = int((345 - begin) / c.stringWidth(".", "Helvetica", 10))
        c.drawString(begin, y, "." * dots)
        c.drawRightString(362, y, str(page))
        y -= 15
    c.showPage()

    start(2)
    c.setFont("Helvetica-Bold", 14)
    c.drawString(left, top + 25, "1.1 Översikt")
    c.setFont("Helvetica", 10)
    y = lines(
        top,
        "Verkstaden sköter service av kommunens cyklar. Byt alltid fram-",
        "och bakhjul samtidigt om båda är slitna. Cyklar med ABS-",
        "broms ska kontrolleras av utbildad personal. Alla verktyg förvaras i verkstads-",
        "lokalen när arbetet är klart för dagen.",
    )
    y = lines(y - 8, "Personalen ska:")
    y = items(
        y,
        ("kontrollera däck, ekrar och växlar",),
        ("anmäla fel på bromsar till förmannen, även när felet verkar", "litet"),
        ("låsa förrådet.",),
    )
    c.drawImage(ImageReader(io.BytesIO(_swedish_figure())), left, y - 130, 260, 120)
    c.setFont("Helvetica-Oblique", 8)
    c.drawString(left, y - 145, "Figur 1.1 Verkstadens grupper")
    c.showPage()

    start(3)
    c.setFont("Helvetica-Bold", 14)
    c.drawString(left, top + 25, "2.1 Däck och hjul")
    c.setFillColorRGB(0.8, 0.9, 0.7)
    c.rect(left, top - 52, 306, 60, fill=1)
    c.setFillColorRGB(0, 0, 0)
    c.setFont("Helvetica-Bold", 10)
    c.drawString(left + 6, top - 8, "KOM IHÅG!")
    c.setFont("Helvetica", 10)
    lines(
        top - 22,
        "Pumpa däcken före varje provtur. Lufttrycket ska",
        "följa märkningen på däckets sida.",
        x=left + 6,
    )
    table = Table(
        [
            ["Däck", "Tryck", "Kontroll"],
            ["Smalt", "6 bar", "varje vecka"],
            ["Brett", "3 bar", "varje månad"],
        ],
        colWidths=[90, 90, 126],
    )
    table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.black)]))
    table.wrapOn(c, 306, 200)
    table.drawOn(c, left, top - 150)
    c.showPage()

    for number in (4, 5):
        start(number)
        lines(top, "Använd alltid skyddsglasögon när du slipar eller borrar i metall.")
        c.showPage()
    c.save()


def swedish_scan(path: Path) -> None:
    """Pages 2 and 3 of the Swedish fixture as images without a text layer."""
    source = pymupdf.open(HERE / "swedish.pdf")
    doc = pymupdf.open()
    for index in (1, 2):
        pix = source[index].get_pixmap(dpi=150, colorspace="gray")
        page = doc.new_page(width=source[index].rect.width, height=source[index].rect.height)
        page.insert_image(page.rect, stream=pix.tobytes("png"))
    doc.save(str(path), deflate=True, garbage=3)
    source.close()
    doc.close()


def _workshop_picture() -> bytes:
    """A drawing with several tones and a label, as an image."""
    doc = pymupdf.open()
    page = doc.new_page(width=200, height=120)
    for i in range(40):
        shade = 0.25 + 0.6 * i / 40
        page.draw_rect(pymupdf.Rect(5 * i, 0, 5 * i + 5, 120), color=None, fill=(shade,) * 3)
    page.draw_circle((50, 80), 28, color=(0, 0, 0), width=3)
    page.draw_circle((150, 80), 28, color=(0, 0, 0), width=3)
    page.draw_rect(pymupdf.Rect(60, 8, 145, 30), color=None, fill=(1, 1, 1))
    page.insert_text((66, 23), "Bakhjul", fontsize=13)
    png: bytes = page.get_pixmap(dpi=200).tobytes("png")
    doc.close()
    return png


def workshop_scan(path: Path) -> None:
    """A scanned handbook: bullets, bold print, ruled tables, a chart and a picture."""
    drawn = io.BytesIO()
    c = Canvas(drawn, pagesize=A5, invariant=1)
    left, top = 56, 470

    def start(number: int, title: str) -> None:
        c.setFont("Helvetica", 8)
        c.drawCentredString(210, 550, "CYKELHANDBOK")
        c.drawCentredString(210, 40, str(number))
        c.setFont("Helvetica-Bold", 14)
        c.drawString(left, top + 25, title)
        c.setFont("Helvetica", 10)

    start(7, "3.1 Dagliga rutiner")
    c.drawString(left, top, "Varje morgon går hela verkstaden igenom dagens arbete.")
    c.drawString(left, top - 13, "Alla kontrollerar sin plats och sina verktyg:")
    for i, text in enumerate(("däck och slangar", "bromsar", "kedjor och växlar")):
        y = top - 32 - 15 * i
        c.circle(left + 5, y + 3.5, 1.8, stroke=0, fill=1)
        c.drawString(left + 18, y, text)
    c.setFont("Helvetica-Bold", 10)
    c.drawString(left, top - 90, "Skyddsglasögon")
    c.setFont("Helvetica", 10)
    c.drawString(left + 82, top - 90, "ska alltid användas vid slipning.")
    c.drawString(left, top - 103, "Den som saknar glasögon får inte använda maskinen.")
    c.showPage()

    start(8, "3.2 Ansvar")
    c.drawString(left, top, "Tabellen visar vem som ansvarar för vad i verkstaden.")
    table = Table(
        [
            ["Uppgift", "Ansvarig", ""],
            ["", "Vardag", "Helg"],
            ["Öppna förrådet", "Förmannen", "Vakten"],
            ["Städa golvet", "Alla mekaniker tillsammans", ""],
            ["Låsa dörren", "Mekanikern", "Vakten"],
        ],
        colWidths=[106, 100, 100],
        rowHeights=20,
    )
    table.setStyle(
        TableStyle(
            [
                ("GRID", (0, 0), (-1, -1), 0.7, colors.black),
                ("SPAN", (1, 0), (2, 0)),
                ("SPAN", (0, 0), (0, 1)),
                ("SPAN", (1, 3), (2, 3)),
                ("BACKGROUND", (0, 0), (-1, 1), colors.Color(0.1, 0.25, 0.5)),
                ("TEXTCOLOR", (0, 0), (-1, 1), colors.white),
                ("BACKGROUND", (0, 2), (0, -1), colors.Color(0.85, 0.9, 0.8)),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ]
        )
    )
    table.wrapOn(c, 306, 200)
    table.drawOn(c, left, top - 125)
    c.showPage()

    start(9, "3.3 Cykelns delar")
    c.drawString(left, top, "Bilden visar cykeln från sidan med alla större delar.")
    c.drawImage(ImageReader(io.BytesIO(_workshop_picture())), left + 40, top - 150, 200, 120)
    c.setFont("Helvetica-Oblique", 8)
    c.drawString(left + 40, top - 165, "Bild 3.1 Cykeln från sidan")
    c.showPage()
    c.save()

    source = pymupdf.open(stream=drawn.getvalue(), filetype="pdf")
    doc = pymupdf.open()
    for page in source:
        pix = page.get_pixmap(dpi=200, colorspace="gray")
        scan = doc.new_page(width=page.rect.width, height=page.rect.height)
        scan.insert_image(scan.rect, stream=pix.tobytes("png"))
    doc.save(str(path), deflate=True, garbage=3)
    source.close()
    doc.close()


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
        "swedish.pdf": swedish,
        "swedish_scan.pdf": swedish_scan,  # made from swedish.pdf
        "workshop_scan.pdf": workshop_scan,
    }
    for name, func in generators.items():
        func(HERE / name)
        print(f"wrote {name}")
    shutil.copyfile(HERE / "sample.pdf", RESOURCES / "sample.pdf")
    print("copied sample.pdf to package resources")


if __name__ == "__main__":
    main()
