from __future__ import annotations

from pdfmd.conversion import markdown as md
from pdfmd.utils import text


def test_words_normalises_ligatures_and_case() -> None:
    assert text.words("The ﬁrst Café") == ["the", "first", "café"]


def test_words_rejoins_hyphenated_line_breaks() -> None:
    assert text.words("conver-\nsion works") == ["conversion", "works"]


def test_coverage() -> None:
    assert text.coverage([], ["a"]) == 1.0
    assert text.coverage(["a", "b", "b"], ["a", "b"]) == 2 / 3


def test_strip_markdown_keeps_link_text() -> None:
    out = text.strip_markdown("# Title\n- item\n[docs](https://x.y) <!-- c -->")
    assert "docs" in out and "https" not in out and "#" not in out and "c -->" not in out


def test_excerpt_truncates_and_escapes() -> None:
    assert text.excerpt("a|b `c`") == "a\\|b 'c'"
    long = text.excerpt("word " * 100, limit=20)
    assert len(long) <= 20 and long.endswith("…")


def test_corrupted_char_count() -> None:
    assert text.corrupted_char_count("ok \ufffd (cid:12) \ue000 \x01") == 4
    assert text.corrupted_char_count("clean\ttext\n") == 0


def test_postprocess_headings_and_lists() -> None:
    raw = "# **Title**\nText\n- 1 First\n\n- 2 Second\n- 3 Third\n\n\n\nEnd ﬁn"
    out = md.postprocess(raw)
    assert out.startswith("# Title\n\nText")
    assert "1. First\n2. Second\n3. Third" in out
    assert "\n\n\n" not in out
    assert out.endswith("End fin")


def test_numbered_list_fix_requires_sequence() -> None:
    raw = "- 2024 was good\n- 1999 was too"
    assert md.fix_numbered_lists(raw) == raw


def test_count_tables_and_headings() -> None:
    doc = "# A\n\n|a|b|\n|---|---|\n|1|2|\n\n## B\n"
    assert md.count_tables(doc) == 1
    assert md.heading_lines(doc) == [(1, "A"), (2, "B")]


def test_restore_links() -> None:
    page = "Visit the docs today. Also https://already.example"
    out, restored, unresolved = md.restore_links(
        page,
        [
            ("https://d.example", "the docs"),
            ("https://already.example", "x"),
            ("https://none.example", ""),
        ],
    )
    assert "[the docs](https://d.example)" in out
    assert restored == ["https://d.example"]
    assert unresolved == ["https://none.example"]


def test_table_to_markdown_pads_and_escapes() -> None:
    out = md.table_to_markdown([["A", "B|C"], ["1", None], ["x"]])
    assert out.splitlines()[0] == "| A | B\\|C |"
    assert out.splitlines()[1] == "|---|---|"
    assert out.splitlines()[3] == "| x |  |"


def test_plain_text_to_markdown() -> None:
    out = md.plain_text_to_markdown("# not heading\nline one\ncontinues.\n\nNew para")
    assert out.split("\n\n") == ["\\# not heading line one continues.", "New para"]


def test_assemble_with_and_without_markers() -> None:
    pages = [(1, "A"), (2, ""), (3, "C")]
    assert "<!-- pdfmd:page 2 -->" in md.assemble(pages, page_markers=True)
    assert md.assemble(pages, page_markers=False) == "A\n\nC\n"


def test_render_converted_document_front_matter_and_banner() -> None:
    from datetime import UTC, datetime

    out = md.render_converted_document(
        body="Body\n",
        title='Quote "x"',
        source_name="a.pdf",
        source_key="abc123",
        drive_file_id="FILEID",
        generated=datetime(2026, 1, 1, tzinfo=UTC),
        assessment="Failed quality checks",
        report_relpath="../reports/a_conversion_report.md",
        partial=True,
        page_count=2,
    )
    assert out.startswith('---\ntitle: "Quote \\"x\\""')
    assert 'google_drive_file_id: "FILEID"' in out
    assert "pdfmd_source_key: abc123" in out
    assert "Partial conversion" in out


def test_join_merged_cells() -> None:
    text = "|Dag|Uppgift|Ansvarig|\n|---|---|---|\n|**Verkstade**|**n är st**|**ängd**|\n|1|Städa|Alla|"
    table = [
        ["Dag", "Uppgift", "Ansvarig"],
        ["Verkstadenär stängd", None, None],  # the parser lost a space
        ["1", "Städa", "Alla"],
    ]
    joined = md.join_merged_cells(text, [table], ["Verkstaden", "är", "stängd"])
    assert joined.splitlines()[2] == "|**Verkstaden är stängd**|||"
    assert joined.splitlines()[3] == "|1|Städa|Alla|"
    # Other letters, or no merged cells: nothing changes.
    assert md.join_merged_cells(text, [[["Verkstaden är öppen", None, None]]]) == text
    assert md.join_merged_cells(text, [[["1", "Städa", "Alla"]]]) == text
