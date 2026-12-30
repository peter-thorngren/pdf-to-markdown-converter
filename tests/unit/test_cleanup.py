"""Repairs that compare the engine's Markdown with the PDF text layer."""

from __future__ import annotations

import pytest

from pdfmd.conversion.cleanup import (
    DocumentText,
    PageText,
    Word,
    fix_contents,
    fix_highlights,
    fix_hyphens,
    fix_lists,
    fix_running_lines,
    hyphenated_words,
    join_hyphen,
    list_starts,
    nested_entries,
    reflow_cells,
    repair,
    running_lines,
    split_headings,
    tidy_markup,
    without_running_lines,
)


def page(*rows: str, has_highlight: bool = False) -> PageText:
    """A page with one word per token; two spaces in a row make a wide gap."""
    words: list[Word] = []
    for i, row in enumerate(rows):
        x, y = 50.0, 50.0 + 14 * i
        for token in row.split(" "):
            if token:
                words.append(Word(x, y, x + 5 * len(token), y + 10, token))
            x += 5 * len(token) + 3
    return PageText("\n".join(" ".join(r.split()) for r in rows), words, has_highlight)


@pytest.mark.parametrize(
    ("left", "right", "expected"),
    [
        ("verkstads", "lokalen", "verkstadslokalen"),
        ("fram", "och", "fram- och"),
        ("in", "eller", "in- eller"),
        ("Vor", "und", "Vor- und"),
        ("ABS", "broms", "ABS-broms"),
        ("KON", "TROLL", "KONTROLL"),
        ("2024", "2025", "2024-2025"),
        ("Cykel", "Teknik", "Cykel-Teknik"),
        ("info", "post@example.com", "info-post@example.com"),
        ("https://example.com/cykel", "vagar", "https://example.com/cykel-vagar"),
        ("e", "post", "e-post"),
    ],
)
def test_join_hyphen(left: str, right: str, expected: str) -> None:
    assert join_hyphen(left, right, {"e-post"}) == expected


def test_hyphenated_words_ignores_words_divided_at_line_ends() -> None:
    assert hyphenated_words(["Skicka e-post till verk-\nstaden"]) == {"e-post"}


def test_triple_letters_are_reduced_when_the_document_does() -> None:
    known = hyphenated_words(["Reglerna ska tillämpas av alla"])
    assert "tillämpas" in known
    assert join_hyphen("till", "lämpas,", known) == "tillämpas,"
    assert join_hyphen("till", "lämpas") == "tilllämpas"
    text = page("Reglerna ska till-", "lämpas av alla")
    assert fix_hyphens("Reglerna ska till-lämpas", text, known) == "Reglerna ska tillämpas"


def test_fix_hyphens_uses_the_line_ends_of_the_page() -> None:
    source = page("Byt fram-", "och bakhjul. Prova ABS-", "broms i verkstads-", "lokalen.")
    md = "Byt framoch bakhjul. Prova ABSbroms i verkstads-lokalen."
    fixed = fix_hyphens(md, source, set())
    assert fixed == "Byt fram- och bakhjul. Prova ABS-broms i verkstadslokalen."


def test_fix_hyphens_leaves_links_comments_and_printed_words() -> None:
    source = page("Byt fram-", "och bakhjul. Ordet framoch finns.")
    md = "<!-- framoch --> [x](https://example.com/framoch) framoch"
    assert fix_hyphens(md, source, set()) == md
    assert fix_hyphens("cykel- info@example.com", page("x"), set()) == "cykel-info@example.com"


def test_reflow_cells() -> None:
    md = "|Kontrollera<br>däck och verk-<br>tyg|Olja<br>Fett|\n|---|---|\ntext<br>kvar"
    assert reflow_cells(md, set()) == (
        "|Kontrollera däck och verktyg|Olja<br>Fett|\n|---|---|\ntext<br>kvar"
    )
    column = "|ett<br>två<br>tre|b|"
    assert reflow_cells(column, set()) == column


def test_lists_are_split_at_printed_items() -> None:
    source = page("Personalen ska:", "–  kontrollera däck", "–  smörja kedjan", "–  låsa dörren")
    assert [s.words[0] for s in list_starts(source)] == ["kontrollera", "smörja", "låsa"]
    md = "Personalen ska: – kontrollera däck – smörja kedjan\n- – låsa dörren"
    assert fix_lists(md, source) == (
        "Personalen ska:\n\n- kontrollera däck\n- smörja kedjan\n- låsa dörren"
    )


def test_dash_inside_a_sentence_is_not_a_list() -> None:
    source = page("Cykeln – den blå – är trasig")
    md = "Cykeln – den blå – är trasig"
    assert fix_lists(md, source) == md


def test_nested_entries() -> None:
    entries = [("1 Allmänt", "2"), ("1.1 Översikt", "2"), ("1.1.1 Mål", "3"), ("2 Drift", "4")]
    assert nested_entries(entries) == (
        "- 1 Allmänt … 2\n  - 1.1 Översikt … 2\n    - 1.1.1 Mål … 3\n- 2 Drift … 4"
    )


def test_contents_page_becomes_a_list() -> None:
    dots = "." * 20
    source = page(
        "Innehåll",
        f"1 Allmänt {dots} 2",
        f"1.1 Översikt {dots} 2",
        "1.2 En mycket lång rubrik som tar två",
        f"rader {dots} 3",
        "1.3 Nästan utan punkter 4",
        f"2 Drift {dots} 5",
    )
    md = "# Innehåll\n\n" + "\n".join(f"|x {dots}|2|" for _ in range(4)) + "\n\nSlut"
    out = fix_contents(md, source)
    assert "- 1 Allmänt … 2\n  - 1.1 Översikt … 2" in out
    assert "  - 1.2 En mycket lång rubrik som tar två rader … 3" in out
    assert "  - 1.3 Nästan utan punkter … 4\n- 2 Drift … 5" in out
    assert out.startswith("# Innehåll") and out.endswith("Slut") and "|" not in out


def test_ordinary_page_is_not_contents() -> None:
    md = "Vänta ..... sedan 5"
    assert fix_contents(md, page(md)) == md


def test_split_headings() -> None:
    assert split_headings("## 8.1 Drift 8.1.1 Start") == "## 8.1 Drift\n\n### 8.1.1 Start"
    assert split_headings("## 8.1 Drift 8.2 Stopp") == "## 8.1 Drift\n\n## 8.2 Stopp"
    assert split_headings("## 2 Version 3.1 av planen") == "## 2 Version 3.1 av planen"


def test_highlights() -> None:
    md = "verksta <mark>d</mark> och <mark>skog</mark>"
    assert fix_highlights(md, page("verkstad och skog")) == "verkstad och skog"
    assert fix_highlights(md, page("verkstad", has_highlight=True)) == md


def test_tidy_markup() -> None:
    assert tidy_markup("|**Kom ihåg!**<br>Pumpa.|\n|---|\n\nText") == (
        "**Kom ihåg!**\nPumpa.\n\nText"
    )
    table = "|a|\n|---|\n|b|"
    assert tidy_markup(table) == table
    assert tidy_markup("# <u>Rubrik</u>\n<u>a</u>\n<u>b") == "# Rubrik\n<u>a</u>\nb"


def test_running_header_is_not_a_heading() -> None:
    pages = [page("CYKELHANDBOK", f"Text {i} a", f"Mer {i} b", str(i)) for i in range(1, 6)]
    running = running_lines(pages)
    assert running == {"cykelhandbok", "#"}
    md = "# CYKELHANDBOK\n\n# Rubrik\n\n7"
    assert fix_running_lines(md, running, keep=True) == "CYKELHANDBOK\n\n# Rubrik\n\n7"
    assert fix_running_lines(md, running, keep=False) == "# Rubrik"
    assert without_running_lines(pages[0], running) == "Text 1 a\nMer 1 b"


def test_repair_leaves_code_alone() -> None:
    source = page("Byt fram-", "och bakhjul")
    document = DocumentText.build({1: source})
    code = "```\nframoch\n```"
    assert repair(code, document, 1) == code
    assert repair("framoch", document, 1) == "fram- och"
    assert repair("framoch", document, 2) == "framoch"
