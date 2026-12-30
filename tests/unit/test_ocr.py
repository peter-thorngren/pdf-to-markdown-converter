"""Tesseract set-up, language choice, hOCR parsing and layout, without Tesseract."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from pdfmd.conversion import ocr
from pdfmd.conversion.ocr import Box, LanguageChoice, OcrImage, OcrLine, OcrResult, OcrWord
from pdfmd.conversion.ocr_image import Grid
from pdfmd.conversion.ocr_layout import (
    Running,
    body_size,
    figure_to_markdown,
    join_lines,
    page_to_markdown,
)

SWEDISH = (
    "Verkstaden sköter service av cyklar och ska kontrollera att alla bromsar är hela. "
    "Den som inte har nyckel till förrådet får låna en från förmannen eller vänta på hjälp."
)
ENGLISH = (
    "The workshop is responsible for the service of all bicycles and this includes the brakes. "
    "Ask for a key to the store and do not leave it open when you are done with the work."
)


@pytest.fixture(autouse=True)
def reset_command() -> Iterator[None]:
    yield
    ocr.configure(None)


# ---- finding Tesseract -----------------------------------------------------------


def test_windows_install_folder_is_searched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    program = tmp_path / "Tesseract-OCR" / "tesseract.exe"
    program.parent.mkdir()
    program.touch()
    for name in ("PROGRAMFILES(X86)", "LOCALAPPDATA"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PROGRAMFILES", str(tmp_path))
    monkeypatch.setattr(ocr.shutil, "which", lambda name: None)
    monkeypatch.setattr(sys, "platform", "linux")
    assert ocr.find_tesseract() is None
    monkeypatch.setattr(sys, "platform", "win32")
    assert ocr.find_tesseract() == str(program)
    program.unlink()
    assert ocr.find_tesseract() is None


def test_configured_command_wins(tmp_path: Path) -> None:
    ocr.configure(tmp_path / "missing.exe")
    assert ocr.find_tesseract() is None
    ok, detail = ocr.ocr_status()
    assert not ok and "tesseract_cmd" in detail


# ---- language --------------------------------------------------------------------


def test_detect_language() -> None:
    assert ocr.detect_language(SWEDISH) == "sv"
    assert ocr.detect_language(ENGLISH) == "en"
    assert ocr.detect_language("Bara några ord") is None
    assert ocr.detect_language("12 34 " * 30) is None


@pytest.mark.parametrize(
    ("requested", "sample", "declared", "installed", "expected"),
    [
        ("auto", SWEDISH, None, ["eng", "swe"], LanguageChoice("swe")),
        ("auto", SWEDISH, "en-GB", ["eng", "swe"], LanguageChoice("swe")),
        ("auto", "", "sv-SE", ["eng", "swe"], LanguageChoice("swe")),
        ("auto", "", "nb-NO", ["nor"], LanguageChoice("nor")),
        ("auto", "", "xx", ["eng"], LanguageChoice("")),
        ("auto", SWEDISH, None, ["eng"], LanguageChoice("eng", ("swe",))),
        ("auto", SWEDISH, None, ["fin"], LanguageChoice("fin", ("swe",))),
        ("swe+eng", ENGLISH, None, ["eng", "swe"], LanguageChoice("swe+eng")),
        ("swe+eng", ENGLISH, None, ["eng"], LanguageChoice("eng", ("swe",))),
        ("swe", "", None, [], LanguageChoice("swe")),
    ],
)
def test_choose_language(
    requested: str,
    sample: str,
    declared: str | None,
    installed: list[str],
    expected: LanguageChoice,
) -> None:
    choice = ocr.choose_language(
        requested, sample=sample, pdf_language=declared, installed=installed
    )
    assert choice == expected


def test_probe_language_tries_the_installed_ones(monkeypatch: pytest.MonkeyPatch) -> None:
    readings = {"eng": OcrResult("Verkstaden skoter", 70.0, 2), "swe": OcrResult(SWEDISH, 68.0, 30)}
    monkeypatch.setattr(ocr, "recognise_page", lambda image, language: readings[language])
    image = OcrImage(None, 300)
    assert ocr.probe_language(image, ["eng", "swe"]) == "swe"
    assert ocr.probe_language(image, ["swe"]) == "swe"
    assert ocr.probe_language(image, []) == "eng"


# ---- hOCR ------------------------------------------------------------------------

HOCR = """
<p class='ocr_par' id='par_1_1' lang='swe' title="bbox 0 0 600 60">
 <span class='ocr_line' id='line_1_1' title="bbox 0 0 600 50; baseline 0 0; x_size 50; x_descenders 1">
  <span class='ocrx_word' id='word_1_1' title='bbox 0 0 200 50; x_wconf 95'>Däck</span>
  <span class='ocrx_word' id='word_1_2' title='bbox 220 0 300 50; x_wconf 41'><em>&amp;</em></span>
  <span class='ocrx_word' id='word_1_3' title='bbox 320 0 330 50; x_wconf 20'> </span>
 </span>
</p>
<p class='ocr_par' id='par_1_2' lang='swe' title="bbox 0 100 600 160">
 <span class='ocr_header' id='line_1_2' title="bbox 0 100 600 150; x_size 25">
  <span class='ocrx_word' id='word_1_4' title='bbox 0 100 200 150; x_wconf 90'>hjul</span>
 </span>
</p>
"""


def test_parse_hocr() -> None:
    lines = ocr.parse_hocr(HOCR, dpi=300, x0=10, y0=20)
    assert [line.text for line in lines] == ["Däck &", "hjul"]
    assert lines[0].size == pytest.approx(12) and lines[1].size == pytest.approx(6)
    assert lines[0].words[0].box == pytest.approx((10, 20, 58, 32))
    assert lines[0].words[1].confidence == 41
    assert lines[0].paragraph != lines[1].paragraph


# ---- lines on a page -------------------------------------------------------------


def line(
    text: str, x: float, y: float, *, size: float = 10, conf: float = 95, par: int = 0
) -> OcrLine:
    """A line of text; ``|`` moves on to the next column, 100 points further."""
    words: list[OcrWord] = []
    for column, part in enumerate(text.split("|")):
        at = x + 100 * column
        for token in part.split(" "):
            if not token:  # two spaces make a wide gap, as after a bullet
                at += 0.3 * size
                continue
            width = 0.5 * size * len(token)
            words.append(OcrWord(token, conf, Box(at, y, at + width, y + size)))
            at += width + 0.3 * size
    return OcrLine(words, size, par)


def reading(*lines: OcrLine) -> OcrResult:
    return OcrResult("text", 95.0, 1, [], list(lines))


def rows(*texts: str, x: float = 50, y: float = 50, par: int = 0) -> list[OcrLine]:
    return [line(t, x, y + 13 * i, par=par) for i, t in enumerate(texts)]


def test_paragraphs_and_headings() -> None:
    result = reading(
        line("2.1 Däck och hjul", 50, 20, size=14, par=1),
        *rows(
            "Pumpa alltid däcken före varje provtur i verk-",
            "staden och kontrollera att trycket är rätt i",
            "båda hjulen.",
            par=2,
        ),
        *rows("Nästa stycke börjar här och är ganska kort.", y=100, par=3),
    )
    assert body_size([result]) == 10
    assert page_to_markdown(result, 10) == (
        "### 2.1 Däck och hjul\n\n"
        "Pumpa alltid däcken före varje provtur i verkstaden och kontrollera att trycket är rätt i "
        "båda hjulen.\n\n"
        "Nästa stycke börjar här och är ganska kort."
    )
    assert page_to_markdown(reading(), 10) == ""


def test_markdown_characters_are_escaped() -> None:
    assert page_to_markdown(reading(line("# inte en rubrik.", 50, 50)), 10).startswith("\\#")


def test_lists() -> None:
    result = reading(
        line("Personalen ska:", 50, 50, par=1),
        line("—  kontrollera alla däck och ekrar samt växlar", 57, 63, par=2),
        line("som är slitna", 70, 76, par=2),
        line("e  smörja kedjan", 57, 89, par=2),
        line("e  låsa dörren.", 57, 102, par=2),
    )
    assert page_to_markdown(result, 10) == (
        "Personalen ska:\n\n"
        "- kontrollera alla däck och ekrar samt växlar som är slitna\n"
        "- smörja kedjan\n- låsa dörren."
    )


def test_single_letter_is_not_a_bullet() -> None:
    text = page_to_markdown(reading(line("e postadressen står på dörren", 50, 50)), 10)
    assert text.startswith("e postadressen")


def test_table_with_white_columns() -> None:
    result = reading(
        *rows("Däck|Tryck|Kontroll", "Smalt|6 bar|varje vecka", "Brett|3 bar|varje månad")
    )
    assert page_to_markdown(result, 10) == (
        "| Däck | Tryck | Kontroll |\n|---|---|---|\n"
        "| Smalt | 6 bar | varje vecka |\n| Brett | 3 bar | varje månad |"
    )


def test_prose_in_two_columns_is_not_a_table() -> None:
    left = "vi a b c de"
    result = reading(*rows(*[f"{left}|{left}"] * 6))
    assert "|" not in page_to_markdown(result, 10)


def test_scanned_contents() -> None:
    result = reading(
        *rows("1 Allmänt||||2", "1.1 Översikt||||2", "1.2 Nycklar||||3", "2 Drift||||5")
    )
    assert page_to_markdown(result, 10) == (
        "- 1 Allmänt … 2\n  - 1.1 Översikt … 2\n  - 1.2 Nycklar … 3\n- 2 Drift … 5"
    )


def test_ruled_table_uses_its_cells() -> None:
    result = reading(
        line("Tabell över ansvar", 50, 20),
        line("Uppgift|Ansvarig", 50, 50, par=1),
        line("Städa|Alla mekaniker", 50, 70, par=1),
        line("golvet", 50, 82, par=1),
        line("Låsa|Vakten|Förmannen", 50, 100, par=1),
    )
    result.grids = [Grid([45, 145, 245, 345], [45, 65, 95, 115], [[0, 1, 1], [3, 4, 4], [6, 7, 8]])]
    assert page_to_markdown(result, 10) == (
        "Tabell över ansvar\n\n"
        "| Uppgift | Ansvarig |  |\n|---|---|---|\n"
        "| Städa golvet | Alla mekaniker |  |\n| Låsa | Vakten | Förmannen |"
    )


def test_running_header_and_footer() -> None:
    pages = [
        reading(
            line("CYKELHANDBOK", 150, 10, size=8),
            *rows("Pumpa däcken före varje provtur", "och kontrollera bromsarna.", y=60, par=1),
            line(str(number), 200, 500, size=8, par=2),
        )
        for number in (11, 12, 13)
    ]
    kept = page_to_markdown(pages[0], 10, running=Running.find(pages, keep=True))
    assert kept.startswith("CYKELHANDBOK\n\nPumpa") and kept.endswith("11")
    left_out = page_to_markdown(pages[0], 10, running=Running.find(pages, keep=False))
    assert left_out == "Pumpa däcken före varje provtur och kontrollera bromsarna."
    assert Running.find(pages[:2], keep=False).top is None  # too few pages to tell


def test_join_lines_uses_known_compounds() -> None:
    assert join_lines(["Skicka e-", "post"]) == "Skicka e- post"
    assert join_lines(["en hel-", "ljus lampa"], {"hel-ljus"}) == "en hel-ljus lampa"


# ---- figures ---------------------------------------------------------------------


@pytest.fixture
def fake_run(monkeypatch: pytest.MonkeyPatch) -> dict[tuple[int, bool], list[OcrLine]]:
    readings: dict[tuple[int, bool], list[OcrLine]] = {}
    monkeypatch.setattr(ocr, "_supports_local_threshold", lambda: True)
    monkeypatch.setattr(
        ocr,
        "_run",
        lambda image, language, psm, *, local_threshold: readings.get((psm, local_threshold), []),
    )
    return readings


IMAGE = OcrImage(Image.new("L", (10, 10)), 300)


def test_figure_merges_readings(fake_run: dict[tuple[int, bool], list[OcrLine]]) -> None:
    fake_run[11, False] = [line("Verkstadschef", 50, 10, conf=80), line("~x", 200, 10, conf=20)]
    fake_run[3, False] = [line("Verkstadschef (2)", 50, 10, conf=95)]
    fake_run[11, True] = [line("Mätgrupp", 50, 60), line("Förråds-", 150, 60)]
    fake_run[11, True].append(line("grupp", 150, 71))
    result = ocr.recognise_figure(IMAGE)
    assert figure_to_markdown(result) == "> - Verkstadschef (2)\n> - Mätgrupp\n> - Förrådsgrupp"


def test_figure_skips_words_of_the_text_layer(
    fake_run: dict[tuple[int, bool], list[OcrLine]],
) -> None:
    fake_run[11, False] = [line("Verkstadschef", 50, 10)]
    assert ocr.recognise_figure(IMAGE, native=[Box(50, 10, 115, 20)]).word_count == 0


def test_photograph_gives_no_text(fake_run: dict[tuple[int, bool], list[OcrLine]]) -> None:
    noise = [line("aS ~ iJ", 10, 10, conf=70), line("bRoMsA", 10, 40, conf=90)]
    fake_run[11, False] = fake_run[3, False] = fake_run[11, True] = noise
    assert ocr.recognise_figure(IMAGE).word_count == 0


def test_document_words_need_less_confidence(
    fake_run: dict[tuple[int, bool], list[OcrLine]],
) -> None:
    fake_run[11, False] = [line("förrådet öppnas", 10, 10, conf=60), line("Mätgrupp", 10, 50)]
    assert "förrådet" not in ocr.recognise_figure(IMAGE).text
    assert "förrådet" in ocr.recognise_figure(IMAGE, vocabulary={"förrådet"}).text


def test_page_adds_light_labels(
    fake_run: dict[tuple[int, bool], list[OcrLine]], monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_run[3, True] = [
        line("Överst", 10, 10),
        line("Nederst", 10, 90, par=1),
        line("|", 0, 5, conf=9),
    ]
    fake_run[11, False] = [line("Överst", 10, 10), line("Verkstadschef", 10, 50)]
    assert ocr.recognise_page(IMAGE).text.split() == ["Överst", "Nederst"]  # no dark area
    monkeypatch.setattr(ocr, "has_fills", lambda pixels, dpi: True)
    assert ocr.recognise_page(IMAGE).text.split() == ["Överst", "Verkstadschef", "Nederst"]


def test_sideways_page_is_turned(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ocr, "_supports_local_threshold", lambda: False)

    def run(image: OcrImage, *args: object, **kwargs: object) -> list[OcrLine]:
        upright = image.image.width > image.image.height
        return [line("Verkstaden är öppen", 10, 10, conf=95 if upright else 40)]

    monkeypatch.setattr(ocr, "_run", run)
    result = ocr.recognise_page(OcrImage(Image.new("L", (10, 20)), 300))
    assert result.mean_confidence == 95


# ---- repairs of a page reading ---------------------------------------------------


def test_doubtful_list_item_is_read_again(
    fake_run: dict[tuple[int, bool], list[OcrLine]],
) -> None:
    page = OcrImage(Image.new("L", (400, 200), 255), 72)
    doubtful = line("•  frarn hjul", 10, 10, conf=40)
    assert ocr._reread(doubtful, page, "swe") is doubtful  # nothing better was found
    fake_run[7, False] = [line("framhjul", 22, 10, conf=90)]
    assert ocr._reread(doubtful, page, "swe").text == "• framhjul"
    fake_run[7, False] = [line("frar nhjul", 22, 10, conf=90)]
    again = ocr._reread(doubtful, page, "swe")
    assert again.text == "• frarn hjul"  # the same letters: the first spacing stays
    assert again.words[1].confidence == 90
    certain = line("•  bromsar", 10, 10)
    assert ocr._reread(certain, page, "swe") is certain


def test_label_numbers() -> None:
    lines = [line("KI K2 K3", 10, 10), line("Il I2", 10, 30), line("BI:", 10, 50)]
    ocr._with_label_numbers(lines)
    assert [ln.text for ln in lines] == ["K1 K2 K3", "Il I2", "BI:"]


@pytest.mark.parametrize(
    ("text", "conf", "noise"),
    [
        ("~ |", 40, True),
        ("I l |", 90, True),
        ("K4", 35, False),
        ("förmannen", 20, False),
        ("förmannen", 10, True),
        ("ab cd", 60, True),
        ("däck och slangar", 45, True),
        ("däck och slangar", 70, False),
    ],
)
def test_noise_lines(text: str, conf: float, noise: bool) -> None:
    words = [OcrWord(t, conf, Box(10, 10, 20, 20)) for t in text.split()]
    assert ocr._is_noise_line(OcrLine(words, 10)) is noise


def test_specks_and_crosses() -> None:
    words = [
        OcrWord("a", 50, Box(10, 10, 12, 12)),
        OcrWord("xX", 50, Box(20, 10, 28, 20)),
        OcrWord("broms", 50, Box(40, 10, 70, 20)),
    ]
    assert ocr._without_scraps(OcrLine(words, 10)).text == "X broms"


def test_single_line(fake_run: dict[tuple[int, bool], list[OcrLine]]) -> None:
    page = OcrImage(Image.new("L", (400, 60), 255), 72)
    fake_run[7, False] = [line("Kontrollera bromsarna", 10, 10)]
    assert ocr.recognise_line(page) == "Kontrollera bromsarna"
    fake_run[7, False] = [line("~", 10, 10, conf=20)]
    assert ocr.recognise_line(page) == ""


def test_page_that_is_one_picture(fake_run: dict[tuple[int, bool], list[OcrLine]]) -> None:
    image = Image.new("L", (400, 300), 255)
    draw = ImageDraw.Draw(image)
    for x in range(400):
        draw.line((x, 0, x, 300), fill=20 + x // 2)
    fake_run[11, False] = [line("Bakhjul", 50, 50)]
    result = ocr.recognise_page(OcrImage(image, 72))
    assert result.text == "Bakhjul" and result.pictures == []
    fake_run[3, True] = [line("Verkstadens cyklar", 50, 270)]
    result = ocr.recognise_page(OcrImage(image, 72))
    assert [p.text.text for p in result.pictures] == ["Bakhjul"]
