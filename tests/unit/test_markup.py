"""Repairs of emphasis, headings, table headers, flattened columns and fonts."""

from __future__ import annotations

import pymupdf
import pytest

from pdfmd.conversion.cleanup import PageText, Word
from pdfmd.conversion.fonts import repair_ligatures
from pdfmd.conversion.markup import fix_markup


def page(*rows: str, **extra: list[str]) -> PageText:
    """A page with one line per row; ``|`` moves on to the next column."""
    printed = []
    for i, row in enumerate(rows):
        for column, part in enumerate(row.split("|")):
            x = 50.0 + 150 * column
            for token in part.split():
                printed.append(Word(x, 50.0 + 14 * i, x + 5 * len(token), 60.0 + 14 * i, token))
                x += 5 * len(token) + 3
    return PageText(text="\n".join(rows).replace("|", " "), words=printed, **extra)


@pytest.mark.parametrize(
    ("given", "wanted"),
    [
        ("**Pumpa ** **däcken** nu", "**Pumpa däcken** nu"),
        ("**S** tund för kaffe", "**S**tund för kaffe"),
        ("Byt ** ** kedjan", "Byt   kedjan"),
        ("|**Däck ** **och hjul**|6 bar|", "|**Däck och hjul**|6 bar|"),
        ("Ett ***viktigt*** ord", "Ett ***viktigt*** ord"),
    ],
)
def test_emphasis(given: str, wanted: str) -> None:
    text = page("Pumpa däcken nu", "Stund för kaffe", "Byt kedjan", "Däck och hjul 6 bar")
    assert fix_markup(given, text) == wanted


def test_headings() -> None:
    text = page(
        "Bromsar", bold_lines=["Lås alltid dörren till förrådet."], titles=["Handbok", "Cykel"]
    )
    md = (
        "Handbok Cykel\n\n##Bromsar\n\n## **Lås alltid dörren till förrådet.**\n\n"
        "## kontrollera kedjan;\n\n## 2.1 Verktyg som ska finnas."
    )
    assert fix_markup(md, text) == (
        "# Handbok Cykel\n\n## Bromsar\n\n**Lås alltid dörren till förrådet.**\n\n"
        "kontrollera kedjan;\n\n## 2.1 Verktyg som ska finnas."
    )


def test_header_cut_inside_a_word_is_joined() -> None:
    md = "|Däck-|Tryck|\n|---|---|\n|typ||\n|Smalt|6 bar|"
    joined = fix_markup(md, page("Däck-|Tryck", "typ", "Smalt|6 bar"))
    assert joined.splitlines()[:3] == ["|Däck-<br>typ|Tryck|", "|---|---|", "|Smalt|6 bar|"]


def test_flattened_columns_become_a_table() -> None:
    text = page("Däck|Tryck", "Smalt|6 bar", "Brett|3 bar", "Grovt|2 bar")
    md = "Före tabellen.\n\nDäck Tryck Smalt 6 bar Brett 3 bar Grovt 2 bar"
    table = fix_markup(md, text).split("\n\n")[1]
    assert table.splitlines()[0] == "| Däck | Tryck |" and "| Brett | 3 bar |" in table


def test_lettered_list_is_no_table() -> None:
    text = page("a.|Pumpa däcken", "b.|Smörj kedjan", "c.|Lås dörren")
    md = "a. Pumpa däcken b. Smörj kedjan c. Lås dörren"
    assert fix_markup(md, text) == md


def test_nothing_to_repair() -> None:
    assert fix_markup("```\n##x\n```", page("x")) == "```\n##x\n```"
    assert fix_markup("##x", None) == "##x"


# ---- fonts -----------------------------------------------------------------------


def font_page(differences: str, *, to_unicode: str = "") -> pymupdf.Document:
    doc = pymupdf.open()
    leaf = doc.new_page()
    leaf.insert_text((50, 50), "E\x01er lunch", fontsize=12)
    font = leaf.get_fonts(full=True)[0][0]
    doc.xref_set_key(font, "Encoding", f"<</Type/Encoding/Differences[{differences}]>>")
    if to_unicode:
        stream = doc.get_new_xref()
        doc.update_object(stream, "<<>>")
        doc.update_stream(stream, to_unicode.encode())
        doc.xref_set_key(font, "ToUnicode", f"{stream} 0 R")
    return pymupdf.open(stream=doc.tobytes())


def test_ligature_without_text_is_repaired() -> None:
    doc = font_page("1 /f_t")
    assert doc[0].get_text().strip() == "Efer lunch"
    assert repair_ligatures(doc) == 1
    assert doc[0].get_text().strip() == "Efter lunch"
    assert repair_ligatures(doc) == 0  # nothing left to do


def test_existing_map_is_completed_or_kept() -> None:
    cmap = "1 begincodespacerange\n<00><ff>\nendcodespacerange\n{}\nendcmap"
    other = font_page("1 /f_t", to_unicode=cmap.format("1 beginbfchar\n<45> <0045>\nendbfchar"))
    assert repair_ligatures(other) == 1 and "Efter" in other[0].get_text()
    ranged = "1 beginbfrange\n<01> <01> <00660074>\nendbfrange"
    assert repair_ligatures(font_page("1 /f_t", to_unicode=cmap.format(ranged))) == 0


@pytest.mark.parametrize("differences", ["1 /ft", "1 /_dot", "1 /f_unknownname", "1 /.notdef"])
def test_other_glyph_names_are_left_alone(differences: str) -> None:
    assert repair_ligatures(font_page(differences)) == 0
