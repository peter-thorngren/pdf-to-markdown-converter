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
import os
import re
import shutil
import sys
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, NamedTuple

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
    from PIL import Image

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
    coloured boxes that a single threshold for the page loses.
    """
    local = _supports_local_threshold()

    def read(source: OcrImage) -> OcrResult:
        lines = _run(source, language, 3, local_threshold=local)
        return _result([line for line in lines if not _is_noise_line(line)])

    best = read(image)
    if best.mean_confidence < SIDEWAYS_CONFIDENCE:  # perhaps scanned sideways
        for angle in (90, 270, 180):
            turned = OcrImage(image.image.rotate(angle, expand=True), image.dpi)
            other = read(turned)
            if (
                other.mean_confidence > best.mean_confidence + 15
                and other.word_count >= best.word_count * 0.5
            ):
                best, image = other, turned
    return _add_missed_labels(best, image, language) if local else best


def _add_missed_labels(result: OcrResult, image: OcrImage, language: str) -> OcrResult:
    """Add light text on dark areas, which the local threshold removes."""
    known = [w.box for line in result.lines for w in line.words]
    vocabulary = set(words(result.text))
    extra = [
        line
        for candidate in _run(image, language, 11, local_threshold=False)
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
    return _result(lines) if extra else result


def _is_noise_line(line: OcrLine) -> bool:
    """Specks, rules and picture texture that Tesseract reads as characters."""
    known = [w for w in line.words if _is_word(w.text)]
    if not known:
        return all(w.confidence < 80 for w in line.words)
    return sum(w.confidence for w in known) / len(known) < 30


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
