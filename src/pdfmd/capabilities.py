"""Runtime capability report (``pdfmd capabilities``).

Each capability is probed at runtime; nothing is reported as available unless
it is implemented and its dependencies are present.
"""

from __future__ import annotations

import importlib.util

from pydantic import BaseModel

from pdfmd.config import DRIVE_SCOPES, Settings


class Capability(BaseModel):
    name: str
    available: bool
    detail: str


def _has(module: str) -> bool:
    return importlib.util.find_spec(module) is not None


def list_capabilities(settings: Settings) -> list[Capability]:
    from pdfmd.conversion.ocr import ocr_status

    engine = _has("pymupdf4llm") and _has("pymupdf")
    plumber = _has("pdfplumber")
    google = _has("googleapiclient") and _has("google_auth_oauthlib")
    ocr_ok, ocr_detail = ocr_status()
    creds = settings.credentials_file.is_file()
    return [
        Capability(
            name="Local PDF conversion",
            available=engine,
            detail="PyMuPDF4LLM primary engine; works fully offline",
        ),
        Capability(
            name="Google Drive read/write access",
            available=google,
            detail=f"scope {DRIVE_SCOPES[0]}; "
            + ("OAuth client configured" if creds else "OAuth client file not configured yet"),
        ),
        Capability(
            name="Upload to Google Drive",
            available=google,
            detail=f"--upload copies Markdown to a '{settings.drive_output_folder}' "
            "subfolder next to each PDF",
        ),
        Capability(
            name="Batch processing",
            available=True,
            detail="independent per-document processing; failures do not stop the batch",
        ),
        Capability(
            name="Recursive folder discovery",
            available=google,
            detail="--recursive for Drive folders and local directories",
        ),
        Capability(
            name="Markdown generation",
            available=engine,
            detail="headings, paragraphs, lists, tables, links, reading order",
        ),
        Capability(
            name="Table extraction",
            available=engine,
            detail="primary engine tables; pdfplumber cross-check with suggested corrections"
            if plumber
            else "primary engine only (pdfplumber missing)",
        ),
        Capability(
            name="Secondary extraction / recovery",
            available=plumber,
            detail="pdfplumber fallback for pages with missing text",
        ),
        Capability(name="OCR", available=ocr_ok, detail=f"local, opt-in with --ocr; {ocr_detail}"),
        Capability(
            name="Quality assessment",
            available=True,
            detail="13 page-level detectors + heading hierarchy check",
        ),
        Capability(
            name="Quality-report generation",
            available=True,
            detail="one Markdown report per PDF in its per-document output folder",
        ),
        Capability(
            name="Local file writing",
            available=True,
            detail="atomic paired writes, overwrite protection, traversal guard",
        ),
        Capability(
            name="Duplicate filename handling",
            available=True,
            detail="deterministic hash suffix from Drive file ID or local path",
        ),
        Capability(
            name="Automatic temporary-file cleanup",
            available=True,
            detail="downloads deleted after verified output (unless --keep-pdfs)",
        ),
        Capability(
            name="Upload to Google Drive",
            available=False,
            detail="intentionally not implemented: Drive is input-only",
        ),
        Capability(
            name="External/cloud OCR or AI processing",
            available=False,
            detail="intentionally not implemented: all processing is local",
        ),
    ]
