from __future__ import annotations

import pytest

from pdfmd.output.naming import (
    NamedSource,
    assign_stems,
    converted_filename,
    report_filename,
    sanitize_stem,
    short_hash,
)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Annual Report.pdf", "Annual_Report"),
        ("Annual_Report.PDF", "Annual_Report"),
        ("../../etc/passwd.pdf", "etc_passwd"),
        ("..\\..\\windows\\system32.pdf", "windows_system32"),
        ('a<b>c:d"e/f\\g|h?i*j.pdf', "a_b_c_d_e_f_g_h_i_j"),
        ("CON.pdf", "_CON"),
        ("lpt1.report.pdf", "_lpt1.report"),
        ("   .pdf", "document"),
        ("trailing dots....pdf", "trailing_dots"),
        ("Résumé – 2024.pdf", "Résumé_–_2024"),
        ("tab\tand\nnewline.pdf", "tab_and_newline"),
    ],
)
def test_sanitize_stem(name: str, expected: str) -> None:
    assert sanitize_stem(name) == expected


def test_sanitize_limits_length() -> None:
    assert len(sanitize_stem("x" * 500 + ".pdf")) == 80
    long_unicode = sanitize_stem("报告" * 100 + ".pdf")
    assert len(f"{long_unicode}_a1b2c3_conversion_report.md".encode()) <= 255


def test_filenames() -> None:
    assert converted_filename("A") == "A.md"
    assert report_filename("A") == "A_conversion_report.md"


def test_assign_stems_unique_names_untouched() -> None:
    stems = assign_stems([NamedSource("id1", "A.pdf"), NamedSource("id2", "B.pdf")])
    assert stems == {"id1": "A", "id2": "B"}


def test_assign_stems_collisions_are_deterministic_and_case_insensitive() -> None:
    a = NamedSource("gdrive:aaa", "Annual Report.pdf")
    b = NamedSource("gdrive:bbb", "annual_report.pdf")
    first = assign_stems([a, b])
    second = assign_stems([b, a])
    assert first == second
    assert first["gdrive:aaa"] == f"Annual_Report_{short_hash('gdrive:aaa')}"
    assert first["gdrive:bbb"] == f"annual_report_{short_hash('gdrive:bbb')}"
    assert len(set(first.values())) == 2


def test_assign_stems_same_source_twice_not_suffixed() -> None:
    stems = assign_stems([NamedSource("x", "A.pdf"), NamedSource("x", "A.pdf")])
    assert stems == {"x": "A"}
