"""Optional local OCR using the Tesseract engine (via pytesseract).

OCR runs entirely on the local machine. No page images or text are sent to
any external service. OCR is opt-in (``--ocr``) and has two uses:

* **Pages** without a usable text layer (scans) are read as a whole.
  :mod:`pdfmd.conversion.ocr_layout` turns the result into Markdown.
* **Figures** on pages that do have a text layer are read region by region, so
  that labels inside pictures, maps and diagrams are not lost.

Rendering uses PyMuPDF, which is not thread-safe, so :func:`render` must be
called from the main thread. The ``recognise_*`` functions only start Tesseract
processes and may run in worker threads.
"""

from __future__ import annotations

import html
import itertools
import os
import re
import shutil
import sys
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import Any, NamedTuple

import numpy as np
from PIL import Image

from pdfmd.conversion.ocr_image import (
    Grid,
    find_bullet,
    find_grids,
    find_pictures,
    has_fills,
    split_bullet,
    stroke_width,
)
from pdfmd.utils.logging import get_logger
from pdfmd.utils.text import words

log = get_logger("ocr")

LOW_CONFIDENCE_WORD = 60.0
FIGURE_DPI = 500
SIDEWAYS_CONFIDENCE = 65.0
UNPROVEN = -1
MAX_FIGURE_PIXELS = 12_000_000
_THRESHOLD_LOCAL = "-c thresholding_method=2"  # Sauvola; Tesseract 5 and later


class Box(NamedTuple):
    x0: float
    y0: float
    x1: float
    y1: float

    @property
    def area(self) -> float:
        return max(0.0, self.x1 - self.x0) * max(0.0, self.y1 - self.y0)

    def overlap(self, other: Box) -> float:
        """Shared area as a fraction of the smaller box."""
        shared = Box(
            max(self.x0, other.x0),
            max(self.y0, other.y0),
            min(self.x1, other.x1),
            min(self.y1, other.y1),
        )
        if shared.x1 <= shared.x0 or shared.y1 <= shared.y0:
            return 0.0
        return shared.area / max(1e-6, min(self.area, other.area))


def union(boxes: Sequence[Box]) -> Box:
    return Box(
        min(b.x0 for b in boxes),
        min(b.y0 for b in boxes),
        max(b.x1 for b in boxes),
        max(b.y1 for b in boxes),
    )


@dataclass(frozen=True)
class OcrWord:
    text: str
    confidence: float
    box: Box
    bold: bool = False


@dataclass
class OcrLine:
    """One recognised line; coordinates and size are PDF points on the page."""

    words: list[OcrWord]
    size: float
    paragraph: int = 0

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)

    @property
    def box(self) -> Box:
        return union([w.box for w in self.words])


@dataclass
class OcrResult:
    text: str
    mean_confidence: float
    word_count: int
    low_confidence_words: list[str] = field(default_factory=list)
    lines: list[OcrLine] = field(default_factory=list)
    grids: list[Grid] = field(default_factory=list)  # ruled tables
    pictures: list[Picture] = field(default_factory=list)


@dataclass
class Picture:
    """A photograph, map or drawing on a scanned page, and the labels in it."""

    box: Box
    text: OcrResult = field(default_factory=lambda: OcrResult("", 0.0, 0))


@dataclass
class OcrImage:
    """A rendered page or page region, detached from PyMuPDF."""

    image: Any
    dpi: int
    x0: float = 0.0
    y0: float = 0.0


# ---- engine and languages --------------------------------------------------------

_custom_command: str | None = None


def configure(tesseract_cmd: Path | None) -> None:
    """Use this Tesseract program instead of searching for one."""
    global _custom_command  # noqa: PLW0603 - process-wide setting, like PATH
    _custom_command = str(tesseract_cmd) if tesseract_cmd else None


def find_tesseract() -> str | None:
    """Path of the Tesseract program.

    The usual Windows installer does not add Tesseract to PATH, so its default
    folders are searched as well.
    """
    if _custom_command is not None:
        return shutil.which(_custom_command)
    found = shutil.which("tesseract")
    if found or sys.platform != "win32":
        return found
    for variable, sub in (
        ("PROGRAMFILES", ""),
        ("PROGRAMFILES(X86)", ""),
        ("LOCALAPPDATA", "Programs"),
        ("LOCALAPPDATA", ""),
    ):
        root = os.environ.get(variable)
        if root:
            candidate = Path(root) / sub / "Tesseract-OCR" / "tesseract.exe"
            if candidate.is_file():
                return str(candidate)
    return None


def _engine() -> Any:
    """The pytesseract module, pointed at the program that was found."""
    import pytesseract

    command = find_tesseract()
    if command:
        pytesseract.pytesseract.tesseract_cmd = command
    # Pages are processed in parallel; one thread per process is fastest overall.
    os.environ.setdefault("OMP_THREAD_LIMIT", "1")
    return pytesseract


def ocr_status() -> tuple[bool, str]:
    """Return ``(available, description)`` for the local OCR engine."""
    try:
        import pytesseract  # noqa: F401 - availability check
    except ImportError:
        return False, "pytesseract not installed (pip install 'pdfmd[ocr]')"
    if find_tesseract() is None:
        if _custom_command is not None:
            return False, f"Tesseract not found at tesseract_cmd ({_custom_command})"
        return False, "Tesseract binary not found on PATH"
    try:
        version = _engine().get_tesseract_version()
    except (Exception, SystemExit) as exc:
        return False, f"Tesseract not usable: {exc}"
    return True, f"Tesseract {version}"


def installed_languages() -> list[str]:
    """Tesseract language codes installed on this computer (without ``osd``)."""
    try:
        found = _engine().get_languages(config="")
    except Exception as exc:
        log.debug("Could not list Tesseract languages: %s", exc)
        return []
    return sorted({str(code) for code in found} - {"osd", "equ"})


def _supports_local_threshold() -> bool:
    try:
        return int(_engine().get_tesseract_version().major) >= 5
    except Exception:
        return False


# ISO 639-1 code -> (Tesseract code, frequent words that rarely occur in the others)
LANGUAGES: dict[str, tuple[str, frozenset[str]]] = {
    "sv": (
        "swe",
        frozenset(
            [
                "och",
                "att",
                "är",
                "för",
                "på",
                "med",
                "av",
                "den",
                "till",
                "inte",
                "ett",
                "som",
                "från",
                "ska",
                "eller",
            ]
        ),
    ),
    "en": (
        "eng",
        frozenset(
            [
                "the",
                "and",
                "of",
                "to",
                "in",
                "is",
                "that",
                "for",
                "with",
                "are",
                "be",
                "this",
                "from",
                "not",
                "or",
            ]
        ),
    ),
    "da": (
        "dan",
        frozenset(
            [
                "og",
                "at",
                "er",
                "for",
                "på",
                "med",
                "af",
                "den",
                "til",
                "ikke",
                "et",
                "som",
                "fra",
                "skal",
                "eller",
            ]
        ),
    ),
    "no": (
        "nor",
        frozenset(
            [
                "og",
                "å",
                "er",
                "for",
                "på",
                "med",
                "av",
                "den",
                "til",
                "ikke",
                "et",
                "som",
                "fra",
                "skal",
                "eller",
            ]
        ),
    ),
    "de": (
        "deu",
        frozenset(
            [
                "und",
                "der",
                "die",
                "das",
                "ist",
                "nicht",
                "mit",
                "von",
                "den",
                "zu",
                "ein",
                "für",
                "auf",
                "oder",
                "im",
            ]
        ),
    ),
    "fi": (
        "fin",
        frozenset(
            [
                "ja",
                "on",
                "ei",
                "että",
                "se",
                "oli",
                "tai",
                "kun",
                "myös",
                "mutta",
                "ovat",
                "sekä",
                "joka",
                "hän",
            ]
        ),
    ),
    "fr": (
        "fra",
        frozenset(
            [
                "le",
                "la",
                "les",
                "et",
                "des",
                "est",
                "une",
                "du",
                "pour",
                "dans",
                "que",
                "sur",
                "pas",
                "avec",
                "ou",
            ]
        ),
    ),
    "es": (
        "spa",
        frozenset(
            [
                "el",
                "los",
                "las",
                "y",
                "de",
                "es",
                "una",
                "del",
                "para",
                "en",
                "que",
                "por",
                "no",
                "con",
                "o",
            ]
        ),
    ),
    "it": (
        "ita",
        frozenset(
            [
                "il",
                "di",
                "e",
                "che",
                "è",
                "una",
                "della",
                "per",
                "in",
                "non",
                "con",
                "sono",
                "gli",
                "del",
                "o",
            ]
        ),
    ),
    "nl": (
        "nld",
        frozenset(
            [
                "de",
                "het",
                "een",
                "en",
                "van",
                "is",
                "niet",
                "met",
                "voor",
                "zijn",
                "op",
                "dat",
                "te",
                "of",
            ]
        ),
    ),
    "pt": (
        "por",
        frozenset(
            [
                "o",
                "os",
                "as",
                "e",
                "de",
                "é",
                "uma",
                "do",
                "para",
                "em",
                "que",
                "não",
                "com",
                "da",
                "ou",
            ]
        ),
    ),
}
_ISO_ALIASES = {"nb": "no", "nn": "no"}


def detect_language(text: str) -> str | None:
    """ISO code of the text's language, or ``None`` when that is unclear."""
    tokens = words(text)
    if len(tokens) < 20:
        return None
    scores = {
        iso: sum(1 for t in tokens if t in common) / len(tokens)
        for iso, (_, common) in LANGUAGES.items()
    }
    ranked = sorted(scores, key=lambda iso: scores[iso], reverse=True)
    best, second = ranked[0], ranked[1]
    if scores[best] < 0.08 or scores[best] < scores[second] * 1.05:
        return None
    return best


class LanguageChoice(NamedTuple):
    """Language code(s) for Tesseract; empty when only trying them out can tell."""

    code: str
    missing: tuple[str, ...] = ()


def choose_language(
    requested: str, *, sample: str, pdf_language: str | None, installed: Collection[str]
) -> LanguageChoice:
    """Pick installed Tesseract language(s).

    ``auto`` uses the language of the document's own text, then the language
    declared in the PDF. Languages that are not installed are reported in
    ``missing`` and replaced by what is available.
    """
    if requested.strip().lower() != "auto":
        wanted = [code for code in re.split(r"[+,\s]+", requested.strip()) if code]
    else:
        iso = detect_language(sample)
        if iso is None and pdf_language:
            declared = re.split(r"[-_]", pdf_language.strip().lower())[0]
            declared = _ISO_ALIASES.get(declared, declared)
            iso = declared if declared in LANGUAGES else None
        if iso is None:
            return LanguageChoice("")
        wanted = [LANGUAGES[iso][0]]
    if not installed:  # the list could not be read: let Tesseract decide
        return LanguageChoice("+".join(wanted) or "eng")
    usable = [code for code in wanted if code in installed]
    missing = tuple(code for code in wanted if code not in installed)
    if not usable:
        usable = ["eng"] if "eng" in installed else [min(installed)]
    return LanguageChoice("+".join(usable), missing)


def probe_language(image: OcrImage, installed: Collection[str]) -> str:
    """Try the installed languages on one page and return the best one."""
    candidates = [code for code, _ in LANGUAGES.values() if code in installed][:6]
    if len(candidates) < 2:
        return candidates[0] if candidates else "eng"
    scores: dict[str, float] = {}
    for code in candidates:
        result = recognise_page(image, language=code)
        iso = detect_language(result.text)
        bonus = 10.0 if iso and LANGUAGES[iso][0] == code else 0.0
        scores[code] = result.mean_confidence + bonus
    return max(candidates, key=lambda code: scores[code])


# ---- recognition -----------------------------------------------------------------


def render(page: Any, *, dpi: int = 300, clip: Box | None = None) -> OcrImage:
    """Render a PyMuPDF page, or a region of it, in greyscale."""
    import pymupdf

    if clip is not None:
        pixels = clip.area * (dpi / 72) ** 2
        if pixels > MAX_FIGURE_PIXELS:
            dpi = max(150, int(dpi * (MAX_FIGURE_PIXELS / pixels) ** 0.5))
    rect = pymupdf.Rect(*clip) if clip is not None else page.rect
    pix = page.get_pixmap(dpi=dpi, colorspace="gray", alpha=False, clip=rect)
    image = Image.frombytes("L", (pix.width, pix.height), pix.samples)
    return OcrImage(image, dpi, rect.x0, rect.y0)


_HOCR_ITEM = re.compile(
    r"<p class='ocr_par'"
    r"|<span class='ocr_(?:line|header|caption|textfloat)'[^>]*?title=\"(?P<line>[^\"]*)\""
    r"|<span class='ocrx_word'[^>]*?title='(?P<word>[^']*)'[^>]*>(?P<text>.*?)</span>",
    re.S,
)
_HOCR_BBOX = re.compile(r"bbox (\d+) (\d+) (\d+) (\d+)")


def parse_hocr(hocr: str, *, dpi: int, x0: float = 0.0, y0: float = 0.0) -> list[OcrLine]:
    """Lines of Tesseract's hOCR output, converted to page coordinates."""
    scale = 72 / dpi
    lines: list[OcrLine] = []
    paragraph = 0
    for item in _HOCR_ITEM.finditer(hocr):
        if item["line"] is not None:
            size = re.search(r"x_size ([\d.]+)", item["line"])
            lines.append(OcrLine([], float(size[1]) * scale if size else 0.0, paragraph))
        elif item["word"] is not None:
            text = html.unescape(re.sub(r"<[^>]+>", "", item["text"])).strip()
            bbox = _HOCR_BBOX.search(item["word"])
            conf = re.search(r"x_wconf (\d+)", item["word"])
            if not text or not bbox or not lines:
                continue
            a, b, c, d = (int(v) * scale for v in bbox.groups())
            box = Box(a + x0, b + y0, c + x0, d + y0)
            lines[-1].words.append(OcrWord(text, float(conf[1]) if conf else 0.0, box))
        else:
            paragraph += 1
    return [line for line in lines if line.words]


def _run(image: OcrImage, language: str, psm: int, *, local_threshold: bool) -> list[OcrLine]:
    config = f"--dpi {image.dpi} --psm {psm}"
    if local_threshold:
        config += f" {_THRESHOLD_LOCAL}"
    hocr = _engine().image_to_pdf_or_hocr(
        image.image, lang=language, extension="hocr", config=config
    )
    return parse_hocr(hocr.decode("utf-8", "replace"), dpi=image.dpi, x0=image.x0, y0=image.y0)


def _is_word(text: str) -> bool:
    return any(c.isalnum() for c in text)


def _result(lines: list[OcrLine]) -> OcrResult:
    counted = [w for line in lines for w in line.words if _is_word(w.text)]
    mean = sum(w.confidence for w in counted) / len(counted) if counted else 0.0
    paragraphs: dict[int, list[str]] = {}
    for line in lines:
        paragraphs.setdefault(line.paragraph, []).append(line.text)
    return OcrResult(
        text="\n\n".join("\n".join(p) for p in paragraphs.values()),
        mean_confidence=round(mean, 1),
        word_count=len(counted),
        low_confidence_words=[w.text for w in counted if w.confidence < LOW_CONFIDENCE_WORD],
        lines=lines,
    )


def recognise_page(image: OcrImage, *, language: str = "eng") -> OcrResult:
    """Read a whole page, keeping per-word confidence.

    A local threshold separates text from its background, which keeps text on
    coloured boxes that a single threshold for the page loses. Pictures are taken
    out first and read on their own, because their texture is read as letters and
    spoils the order of the text beside them.
    """
    local = _supports_local_threshold()

    def read(source: OcrImage) -> tuple[OcrResult, OcrResult, OcrImage, OcrImage]:
        original = np.asarray(source.image)
        grids, pixels = find_grids(original, source.dpi)
        pictures = find_pictures(original, source.dpi, grids)
        for x0, y0, x1, y1 in pictures:
            pixels[y0:y1, x0:x1] = 255
        clean = replace(source, image=Image.fromarray(pixels))
        lines = _run(clean, language, 3, local_threshold=local)
        everything = _result(lines)
        lines = [line for line in map(_without_scraps, lines) if line.words]
        result = _result([line for line in lines if not _is_noise_line(line)])
        scale = 72 / source.dpi
        result.grids = [g.scaled(scale, source.x0, source.y0) for g in grids]
        result.pictures = [
            Picture(
                Box(
                    x0 * scale + source.x0,
                    y0 * scale + source.y0,
                    x1 * scale + source.x0,
                    y1 * scale + source.y0,
                )
            )
            for x0, y0, x1, y1 in pictures
        ]
        return everything, result, clean, source

    first, best, clean, source = read(image)
    if first.word_count and first.mean_confidence < SIDEWAYS_CONFIDENCE:  # perhaps sideways
        for angle in (90, 270, 180):
            other, result, turned, upright = read(
                OcrImage(image.image.rotate(angle, expand=True), image.dpi)
            )
            if (
                other.mean_confidence > first.mean_confidence + 15
                and other.word_count >= first.word_count * 0.5
            ):
                first, best, clean, source = other, result, turned, upright
    if local and has_fills(np.asarray(clean.image), clean.dpi):
        best = _add_missed_labels(best, clean, language)
    _mark_bullets(best.lines, clean)
    lines = [_reread(line, clean, language) for line in best.lines]
    _with_label_numbers(lines)
    _mark_bold(lines, clean)
    best = replace(_result(lines), grids=best.grids, pictures=best.pictures)
    _read_pictures(best, source, language)
    return best


def _reread(line: OcrLine, image: OcrImage, language: str) -> OcrLine:
    """Read a doubtful list item again without its bullet, which confuses Tesseract."""
    text = line.words[1:]
    if line.words[0].text != BULLET or not text or min(w.confidence for w in text) >= 60:
        return line
    scale = image.dpi / 72
    box, pad = union([w.box for w in text]), 0.3 * line.size
    x0, y0 = max(image.x0, box.x0 - pad), max(image.y0, box.y0 - pad)
    area = (x0, y0, box.x1 + pad, box.y1 + pad)
    left, top, right, bottom = (
        round((v - o) * scale) for v, o in zip(area, (image.x0, image.y0) * 2, strict=True)
    )
    part = OcrImage(image.image.crop((left, top, right, bottom)), image.dpi, x0, y0)
    again = _run(part, language, 7, local_threshold=False)
    if len(again) != 1:
        return line

    def mean(words: Sequence[OcrWord]) -> float:
        return sum(w.confidence for w in words) / len(words)

    sure = mean(again[0].words)
    if sure <= mean(text):
        return line
    if "".join(w.text for w in again[0].words) == "".join(w.text for w in text):
        text = [replace(w, confidence=max(sure, w.confidence)) for w in text]
        return OcrLine([line.words[0], *text], line.size, line.paragraph)
    return OcrLine([line.words[0], *again[0].words], line.size, line.paragraph)


def _read_pictures(result: OcrResult, image: OcrImage, language: str) -> None:
    """Read the labels in the pictures; a page that is one picture has them as its text."""
    vocabulary = set(words(result.text))
    scale = image.dpi / 72
    for picture in result.pictures:
        x0, y0, x1, y1 = picture.box
        area = (
            round((x0 - image.x0) * scale),
            round((y0 - image.y0) * scale),
            round((x1 - image.x0) * scale),
            round((y1 - image.y0) * scale),
        )
        crop = image.image.crop(area)
        zoom = max(1.0, FIGURE_DPI / image.dpi)  # labels are small
        size = (round(crop.width * zoom), round(crop.height * zoom))
        if size[0] * size[1] > MAX_FIGURE_PIXELS:
            zoom, size = 1.0, crop.size
        part = OcrImage(crop.resize(size), round(image.dpi * zoom), x0, y0)
        picture.text = recognise_figure(part, language=language, vocabulary=vocabulary)
    if not result.word_count and result.pictures:
        lines = [line for picture in result.pictures for line in picture.text.lines]
        full = replace(_result(lines), grids=result.grids)
        result.text, result.mean_confidence = full.text, full.mean_confidence
        result.word_count, result.lines = full.word_count, full.lines
        result.low_confidence_words = full.low_confidence_words
        result.pictures = []


# How Tesseract tends to read round and square bullets.
BULLET_READINGS = frozenset("eos«»°·¢+©.,•*¥®&")
BULLET = "•"


def _pixel_area(image: OcrImage, box: Box) -> tuple[float, float, float, float]:
    scale = image.dpi / 72
    return (
        (box.x0 - image.x0) * scale,
        (box.y0 - image.y0) * scale,
        (box.x1 - image.x0) * scale,
        (box.y1 - image.y0) * scale,
    )


def _mark_bullets(lines: Sequence[OcrLine], image: OcrImage) -> None:
    pixels = np.asarray(image.image)
    for line in lines:
        _mark_bullet(line, pixels, image.dpi / 72, image.x0, partial(_pixel_area, image))


def _mark_bold(lines: Sequence[OcrLine], image: OcrImage) -> None:
    """Find bold words by the width of their strokes."""
    pixels = np.asarray(image.image)
    scale = image.dpi / 72
    sizes = sorted(line.size for line in lines for _ in line.text)
    body = sizes[len(sizes) // 2] if sizes else 0.0
    strokes: dict[int, float] = {}  # by word: width of the strokes for the size of the line
    weights: list[tuple[float, int]] = []
    for line in lines:
        for word in line.words:
            if sum(c.isalpha() for c in word.text) >= 3:
                box = _pixel_area(image, word.box)
                width = stroke_width(pixels, box) / max(1.0, line.size * scale)
                strokes[id(word)] = width
                if abs(line.size - body) <= 0.1 * body:
                    weights.append((width, len(word.text)))
    if not weights:
        return
    weights.sort()
    wanted, seen = sum(n for _, n in weights) * 0.35, 0
    normal = next(w for w, n in weights if (seen := seen + n) >= wanted)
    for line in lines:
        # Small print is relatively heavier.
        limit = normal * (1.42 if line.size >= 0.92 * body else 1.7)
        line.words = _with_bold(line.words, strokes, limit)


def _with_bold(line: list[OcrWord], strokes: dict[int, float], limit: float) -> list[OcrWord]:
    known = [strokes.get(id(w)) if w.confidence >= 60 else None for w in line]
    plain = [s for s in known if s is not None and s < limit]
    if plain:
        limit = max(limit, 1.3 * sum(plain) / len(plain))
    bold = [s is not None and s >= limit for s in known]
    start = 0
    for judged, group in itertools.groupby(known, key=lambda s: s is not None):
        end = start + len(list(group))
        if not judged:  # short words follow their neighbours
            near = [bold[j] for j in (start - 1, end) if 0 <= j < len(line)]
            bold[start:end] = [bool(near) and all(near)] * (end - start)
        start = end
    return [replace(w, bold=True) if b else w for w, b in zip(line, bold, strict=True)]


def _mark_bullet(line: OcrLine, pixels: Any, scale: float, left: float, area: Any) -> None:
    """Replace whatever was read for a bullet, or nothing, by ``•``."""
    size = line.size
    first = line.words[0]
    count = 0
    for word, following in itertools.pairwise(line.words):
        gap = following.box.x0 - word.box.x1
        mark = not _is_word(word.text) or set(word.text) <= BULLET_READINGS
        if count == 2 or len(word.text) > 3 or not mark or gap < 0.15 * size:
            break
        count += 1
    text = line.words[count]
    top, bottom = text.box.y0, text.box.y0 + max(size, text.box.y1 - text.box.y0)

    def bullet(x0: float, x1: float, box: Box) -> OcrWord:
        return OcrWord(BULLET, 95.0, Box(x0 / scale + left, box.y0, x1 / scale + left, box.y1))

    start = first.box.x0 - 0.3 * size if count else text.box.x0 - 2.4 * size
    around = Box(start, top, text.box.x0 - 0.15 * size, bottom)
    found = find_bullet(pixels, area(around), size * scale)
    if found:
        line.words = [bullet(*found, text.box), *line.words[count:]]
        return
    joined = re.match(r"^[«»•·*¢°.]+(?=[^\W_]{2})", first.text)
    if joined:
        parts = split_bullet(pixels, area(first.box), size * scale)
        if parts:
            box = first.box._replace(x0=parts[2] / scale + left)
            rest = replace(first, text=first.text[joined.end() :], box=box)
            line.words = [bullet(parts[0], parts[1], first.box), rest, *line.words[1:]]


def _add_missed_labels(result: OcrResult, image: OcrImage, language: str) -> OcrResult:
    """Add light text on dark areas, which the local threshold removes."""
    known = [w.box for line in result.lines for w in line.words]
    vocabulary = set(words(result.text))
    sparse = _run(image, language, 11, local_threshold=False)
    in_cells = _in_empty_cells(result, sparse)
    result.lines += in_cells
    known += [w.box for line in in_cells for w in line.words]
    extra = [
        line
        for candidate in sparse
        if (line := _clean_line(candidate, known, vocabulary)).words
        and line.paragraph != UNPROVEN
        and _is_convincing(line)
    ]
    lines = list(result.lines)
    paragraph = max((line.paragraph for line in lines), default=0)
    for line in extra:
        paragraph += 1
        line.paragraph = paragraph
        top = line.box.y0
        after = [i for i, other in enumerate(lines) if other.box.y1 <= top + line.size / 2]
        lines.insert(after[-1] + 1 if after else 0, line)
    if not extra and not in_cells:
        return result
    return replace(_result(lines), grids=result.grids, pictures=result.pictures)


def _in_empty_cells(result: OcrResult, sparse: Sequence[OcrLine]) -> list[OcrLine]:
    """Words for table cells that are still empty: a single ``X`` or ``1.`` is easily missed."""

    def cell(word: OcrWord) -> tuple[int, int, int] | None:
        x, y = (word.box.x0 + word.box.x1) / 2, (word.box.y0 + word.box.y1) / 2
        for i, grid in enumerate(result.grids):
            at = grid.position(x, y)
            if at:
                return i, *at
        return None

    filled = {cell(w) for line in result.lines for w in line.words if _is_word(w.text)}
    found = []
    for line in sparse:
        kept = [w for w in line.words if _is_word(w.text) and w.confidence >= 40]
        kept = [w for w in kept if (at := cell(w)) and at not in filled]
        if kept:
            found.append(OcrLine(kept, line.size))
    return found


def _with_label_numbers(lines: Sequence[OcrLine]) -> None:
    """Read ``KI`` as ``K1`` when the page also has the labels ``K2`` and ``K3``."""
    labels = {w.text.strip(".:") for line in lines for w in line.words}
    for line in lines:
        for i, word in enumerate(line.words):
            if (
                re.fullmatch(r"[A-ZÀ-Þ][Il][.:]?", word.text)
                and {
                    word.text[0] + "2",
                    word.text[0] + "3",
                }
                <= labels
            ):
                text = word.text[0] + "1" + word.text[2:]
                line.words[i] = replace(word, text=text)


def _without_scraps(line: OcrLine) -> OcrLine:
    """Drop letters that are only a speck high, and correct crosses read twice."""
    kept = []
    for part in line.words:
        word = part
        width, height = word.box.x1 - word.box.x0, word.box.y1 - word.box.y0
        if word.text[:1].isalnum() and height < 0.3 * line.size:
            continue
        if re.fullmatch(r"[xXoO]{0,2}[xX]{1,2}", word.text) and width < 1.2 * height:
            word = replace(word, text="X" if "X" in word.text else word.text[-1])
        kept.append(word)
    return OcrLine(kept, line.size, line.paragraph)


def _is_noise_line(line: OcrLine) -> bool:
    """Specks, rules and picture texture that Tesseract reads as characters."""
    known = [w for w in line.words if _is_word(w.text)]
    if not known:
        return all(w.confidence < 80 for w in line.words)
    if len(known) > 1 and all(w.text.strip("|[]") in {"I", "l", "1", "i"} for w in known):
        return True  # the lines between the boxes of a chart
    mean = sum(w.confidence for w in known) / len(known)
    if len(known) > 1 and all(len(w.text) <= 2 for w in known):
        return mean < 75
    # Labels such as "K4" and list items of one word are easily doubted.
    if len(known) == 1:
        token = "".join(c for c in known[0].text if c.isalnum())
        plausible = len(token) >= 5 and token.isalpha() and _plausible_case(token)
        return mean < (15 if plausible else 30)
    return mean < 50 and not _is_convincing(line)


def recognise_line(image: OcrImage, *, language: str = "eng") -> str:
    """Read the image of one printed line."""
    lines = list(map(_without_scraps, _run(image, language, 7, local_threshold=False)))
    lines = [line for line in lines if line.words and not _is_noise_line(line)]
    _mark_bullets(lines, image)
    return " ".join(line.text for line in lines)


# ---- figures ---------------------------------------------------------------------


def _is_strong(word: OcrWord, vocabulary: Collection[str]) -> bool:
    """Whether the word is real text and not picture texture.

    A word that also occurs in the document's own text needs less confidence.
    """
    token = "".join(c for c in word.text if c.isalnum())
    letters = sum(c.isalpha() for c in token)
    if any(len(t) >= 5 and t in vocabulary for t in words(word.text)):
        return word.confidence >= 50
    if letters >= 3 and token.casefold() in vocabulary:
        return word.confidence >= 85
    if letters >= 4 and letters >= len(word.text) * 0.7:
        return word.confidence >= 78 and _plausible_case(token)
    return False


def _plausible_case(token: str) -> bool:
    """``Broms``, ``BROMS`` and ``ABSbroms`` but not ``bRoMs``."""
    return bool(re.fullmatch(r"[^\W\d_]?[^\W\d_a-zà-ÿ]*[^\W\d_A-ZÀ-Þ]*\d*", token))


def _clean_line(line: OcrLine, native: Sequence[Box], vocabulary: Collection[str]) -> OcrLine:
    """Drop words the text layer already has, then noise around the real words."""
    kept = [w for w in line.words if not any(w.box.overlap(b) > 0.5 for b in native)]
    strong = [i for i, w in enumerate(kept) if _is_strong(w, vocabulary)]
    if not strong:
        # "ca 1200 m" alone proves nothing; it may still continue an accepted label.
        plain = [w for w in kept if _is_word(w.text)]
        certain = bool(plain) and min(w.confidence for w in plain) >= 70
        return OcrLine(plain if certain else [], line.size, paragraph=UNPROVEN)
    result = [
        w
        for i, w in enumerate(kept)
        if i in strong
        or (_is_word(w.text) and w.confidence >= (30 if strong[0] < i < strong[-1] else 60))
    ]
    return OcrLine(_trim(result, vocabulary), line.size)


def _is_convincing(line: OcrLine) -> bool:
    return any(w.confidence >= 80 and sum(c.isalpha() for c in w.text) >= 4 for w in line.words)


def _trim(line: list[OcrWord], vocabulary: Collection[str]) -> list[OcrWord]:
    """Drop one- and two-letter fragments at the ends: icons and borders, not words."""

    def is_fragment(word: OcrWord) -> bool:
        token = "".join(c for c in word.text if c.isalnum())
        return len(token) <= 2 and not token.isdigit() and token.casefold() not in vocabulary

    start, end = 0, len(line)
    while start < end and is_fragment(line[start]):
        start += 1
    while end > start and is_fragment(line[end - 1]):
        end -= 1
    return line[start:end]


def _continues(line: OcrLine, label: OcrLine) -> bool:
    """Whether the line stands directly above or below the label."""
    a, b = line.box, label.box
    height = min(a.y1 - a.y0, b.y1 - b.y0)
    gap = max(a.y0, b.y0) - min(a.y1, b.y1)
    shared = min(a.x1, b.x1) - max(a.x0, b.x0)
    return -0.5 * height <= gap <= 0.8 * height and shared > 0.5 * min(a.x1 - a.x0, b.x1 - b.x0)


def _split_at_gaps(line: OcrLine) -> list[OcrLine]:
    """Separate labels that stand side by side, such as boxes in an organisation chart."""
    parts = [[line.words[0]]]
    for word in line.words[1:]:
        if word.box.x0 - parts[-1][-1].box.x1 > 1.2 * line.size:
            parts.append([])
        parts[-1].append(word)
    return [OcrLine(p, line.size) for p in parts]


def _score(line: OcrLine) -> float:
    return sum(max(0.0, w.confidence - 40) * len(w.text) for w in line.words)


def merge_lines(candidates: Sequence[OcrLine]) -> list[OcrLine]:
    """Combine several readings of one figure: the best line wins where they overlap."""
    taken: list[OcrLine] = []
    for line in sorted(candidates, key=_score, reverse=True):
        boxes = [w.box for t in taken for w in t.words]
        rest = [w for w in line.words if not any(w.box.overlap(b) > 0.3 for b in boxes)]
        if len(rest) == len(line.words) or any(len(w.text) >= 4 for w in rest):
            taken.append(OcrLine(rest, line.size))
    return taken


def group_labels(lines: Sequence[OcrLine]) -> list[OcrLine]:
    """Join lines that belong to one label, and order the labels top to bottom."""
    groups: list[list[OcrLine]] = []
    for line in sorted(lines, key=lambda ln: (ln.box.y0, ln.box.x0)):
        for group in groups:
            last, box = group[-1].box, line.box
            height = min(last.y1 - last.y0, box.y1 - box.y0)
            shared = min(last.x1, box.x1) - max(last.x0, box.x0)
            if (
                -0.5 * height <= box.y0 - last.y1 <= 0.6 * height
                and shared > 0.5 * min(last.x1 - last.x0, box.x1 - box.x0)
                and abs(group[-1].size - line.size) <= 0.25 * max(group[-1].size, line.size)
            ):
                group.append(line)
                break
        else:
            groups.append([line])
    for i, group in enumerate(groups):
        for line in group:
            line.paragraph = i
    return [line for group in groups for line in group]


def recognise_figure(
    image: OcrImage,
    *,
    language: str = "eng",
    native: Sequence[Box] = (),
    vocabulary: Collection[str] = (),
) -> OcrResult:
    """Read the labels in a figure.

    Labels are sparse, small and often light on dark, and no single Tesseract
    setting finds them all, so several readings are merged. Photographs give
    random characters, so only lines with at least one trustworthy word are kept.
    ``native`` holds the boxes of words that the PDF text layer already contains.
    """
    attempts = [(11, False), (3, False)]
    if _supports_local_threshold():
        attempts.append((11, True))
    found: list[OcrLine] = []
    unproven: list[OcrLine] = []
    for psm, local in attempts:
        for line in _run(image, language, psm, local_threshold=local):
            cleaned = _clean_line(line, native, vocabulary)
            if cleaned.words:
                (unproven if cleaned.paragraph == UNPROVEN else found).append(cleaned)
        if psm == 3 and not found:
            break  # a photograph: the third reading would only add noise
    if not any(_is_convincing(line) for line in found):
        return _result([])
    found += [line for line in unproven if any(_continues(line, label) for label in found)]
    labels = [part for line in merge_lines(found) for part in _split_at_gaps(line)]
    labels = [
        part
        for part in labels
        if sum(c.isalnum() for c in part.text) > 3
        or part.text.isdigit()
        or part.words[0].confidence >= 92
    ]
    return _result(group_labels(labels))
