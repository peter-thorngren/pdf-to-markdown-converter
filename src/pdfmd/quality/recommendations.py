"""Actionable recommendations for each issue category."""

from __future__ import annotations

from pdfmd.models import IssueCategory as C

DEFAULT_RECOMMENDATIONS: dict[C, str] = {
    C.MISSING_TEXT: (
        "Compare this page with the original PDF and copy any missing passages into the "
        "converted file. If the page is scanned, re-run with `--ocr`."
    ),
    C.INCORRECT_HEADINGS: (
        "Check the listed lines against the original. Promote real headings with `#`/`##` "
        "and demote text that is not a heading, keeping heading levels sequential."
    ),
    C.LOST_TABLE_STRUCTURE: (
        "Replace the flattened table text in the converted file with the suggested Markdown "
        "table below, then verify every cell against the original PDF."
    ),
    C.COMPLEX_TABLE: (
        "This table has merged or empty cells that Markdown cannot represent. Verify cell "
        "alignment manually; consider splitting it into simpler tables or adding a note."
    ),
    C.READING_ORDER: (
        "The page uses multiple columns and the text order may be interleaved. Re-order the "
        "paragraphs to follow the original column order (left column first)."
    ),
    C.MULTI_COLUMN: ("Skim the page to confirm paragraphs appear in the original column order."),
    C.OCR_UNCERTAINTY: (
        "Proof-read the OCR text against the original page, paying attention to the listed "
        "low-confidence words, numbers and names. Re-scanning at 300+ DPI improves accuracy."
    ),
    C.SCANNED_PAGE: (
        "This page contains only an image of text. Re-run with `--ocr` (requires Tesseract) "
        "or transcribe the page manually."
    ),
    C.UNSUPPORTED_IMAGE: (
        "Images are not converted. Add a short description or alt text in the converted "
        "file where the image conveys information, or export the image separately."
    ),
    C.DIAGRAM: (
        "Vector graphics (charts or diagrams) cannot be represented in Markdown. Describe "
        "the diagram in text or embed an exported image."
    ),
    C.MATH: (
        "Mathematical notation is flattened to plain text. Verify formulas against the "
        "original and rewrite them in LaTeX (`$...$`) where precision matters."
    ),
    C.SPECIAL_CHARACTERS: (
        "Characters could not be decoded (missing font encoding). Replace the corrupted "
        "characters by checking the original; if widespread, re-run with `--ocr`."
    ),
    C.MISSING_LINKS: (
        "Add the listed hyperlinks to the converted file at the matching anchor text."
    ),
    C.FOOTNOTES: (
        "Verify that footnotes are complete and placed correctly; optionally convert them to "
        "Markdown footnote syntax (`[^1]`)."
    ),
    C.EMPTY_PAGE: (
        "Confirm in the original that this page is intentionally blank. If it is not, the "
        "content may be an image or vector drawing: try `--ocr` or transcribe it."
    ),
    C.EXTRACTION_EXCEPTION: (
        "An extraction step failed. Check the page in the original PDF; if the file is "
        "damaged, re-export or repair it (e.g. print to PDF) and convert again."
    ),
}


def recommendation_for(category: C, extra: str | None = None) -> str:
    base = DEFAULT_RECOMMENDATIONS[category]
    return f"{base} {extra}".strip() if extra else base
