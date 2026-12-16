"""Optional local OCR using the Tesseract engine (via pytesseract).

OCR runs entirely on the local machine. No page images or text are sent to
any external service. OCR is opt-in (``--ocr``) and applied only to pages
detected as image-only (scanned).
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from typing import Any

from pdfmd.utils.logging import get_logger

log = get_logger("ocr")

LOW_CONFIDENCE_WORD = 60.0


@dataclass
class OcrResult:
    text: str
    mean_confidence: float
    word_count: int
    low_confidence_words: list[str] = field(default_factory=list)


def ocr_status() -> tuple[bool, str]:
    """Return ``(available, description)`` for the local OCR engine."""
    try:
        import pytesseract
    except ImportError:
        return False, "pytesseract not installed (pip install 'pdfmd[ocr]')"
    if shutil.which("tesseract") is None and not _custom_tesseract_cmd(pytesseract):
        return False, "Tesseract binary not found on PATH"
    try:
        version = pytesseract.get_tesseract_version()
    except Exception as exc:
        return False, f"Tesseract not usable: {exc}"
    return True, f"Tesseract {version}"


def _custom_tesseract_cmd(module: Any) -> bool:
    cmd = getattr(getattr(module, "pytesseract", None), "tesseract_cmd", "tesseract")
    return cmd != "tesseract" and shutil.which(cmd) is not None


def ocr_page(page: Any, *, dpi: int = 300, language: str = "eng") -> OcrResult:
    """Render a PyMuPDF page and OCR it, keeping per-word confidence."""
    import pytesseract
    from PIL import Image

    pix = page.get_pixmap(dpi=dpi, colorspace="gray", alpha=False)
    image = Image.frombytes("L", (pix.width, pix.height), pix.samples)
    data = pytesseract.image_to_data(image, lang=language, output_type=pytesseract.Output.DICT)

    paragraphs: dict[tuple[int, int], list[list[str]]] = {}
    line_keys: dict[tuple[int, int, int], int] = {}
    confidences: list[float] = []
    low: list[str] = []
    for i, raw_word in enumerate(data["text"]):
        word = (raw_word or "").strip()
        try:
            conf = float(data["conf"][i])
        except (TypeError, ValueError):
            conf = -1.0
        if not word or conf < 0:
            continue
        confidences.append(conf)
        if conf < LOW_CONFIDENCE_WORD:
            low.append(word)
        pkey = (data["block_num"][i], data["par_num"][i])
        lkey = (*pkey, data["line_num"][i])
        para = paragraphs.setdefault(pkey, [])
        if lkey not in line_keys:
            line_keys[lkey] = len(para)
            para.append([])
        para[line_keys[lkey]].append(word)

    text = "\n\n".join(
        " ".join(" ".join(line) for line in lines) for lines in paragraphs.values() if lines
    )
    mean = sum(confidences) / len(confidences) if confidences else 0.0
    return OcrResult(
        text=text,
        mean_confidence=round(mean, 1),
        word_count=len(confidences),
        low_confidence_words=low,
    )
