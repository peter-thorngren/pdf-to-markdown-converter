"""Regression tests for defects found while testing the complete application."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pymupdf
import pytest
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, Preformatted, SimpleDocTemplate, Table
from typer.testing import CliRunner

from pdfmd import cli
from pdfmd.config import DRIVE_SCOPE, load_settings
from pdfmd.conversion import markdown as md
from pdfmd.conversion.engine import convert_pdf
from pdfmd.drive import auth
from pdfmd.drive.client import translate_http_error
from pdfmd.drive.downloader import DriveFetcher
from pdfmd.models import (
    Assessment,
    ExtractionMethod,
    FailureStage,
    IssueCategory,
    OutcomeKind,
    SourceDocument,
)
from pdfmd.output.directories import OutputLayout
from pdfmd.pipeline import BatchOptions, BatchProcessor, LocalFetcher
from pdfmd.utils.errors import AuthenticationError, ConversionError, DriveUnavailableError
from pdfmd.utils.retry import is_transient
from tests.fakes import FOLDER, PDF, FakeDownloader, FakeDrive, FakeHttpError, FakeItem
from tests.integration.test_upload import client, uploader

FIX = Path(__file__).resolve().parents[1] / "fixtures"
STYLES = getSampleStyleSheet()
TEXT = "The quick brown fox jumps over the lazy dog while reviewers check every sentence. " * 3


def make_pdf(path: Path, *flowables: Any, **meta: str) -> Path:
    SimpleDocTemplate(str(path), **meta).build(list(flowables))
    return path


def para(text: str, style: str = "BodyText") -> Paragraph:
    return Paragraph(text, STYLES[style])


def run_local(out: Path, *pdfs: Path, **opts: Any) -> Any:
    sources = [SourceDocument(name=p.name, relative_path=p.name, local_path=p) for p in pdfs]
    layout = OutputLayout.build(out)
    return BatchProcessor(layout, LocalFetcher(), BatchOptions(**opts)).run(sources)


# ---- links -------------------------------------------------------------------------


def test_each_link_keeps_its_own_target(tmp_path: Path) -> None:
    pdf = make_pdf(
        tmp_path / "links.pdf",
        para("Links", "Heading1"),
        para(
            "Read the document and docs first, says the "
            '<a href="https://example.com/doc">doc</a> team.'
        ),
        para(
            'See <a href="https://example.com/foo">foo page</a> and '
            '<a href="https://example.com">home site</a>.'
        ),
        para(
            'Click <a href="https://a.example/here">here</a> or '
            '<a href="https://b.example/x">here</a> now.'
        ),
        para('Wiki <a href="https://w.example/Foo_(bar)">entry</a> end.'),
    )
    result = convert_pdf(pdf)
    assert "Read the document and docs first, says the [doc](https://example.com/doc) team." in (
        result.markdown
    )
    assert (
        "See [foo page](https://example.com/foo) and [home site](https://example.com)."
        in result.markdown
    )
    assert "Click [here](https://a.example/here) or [here](https://b.example/x) now." in (
        result.markdown
    )
    assert "Wiki [entry](https://w.example/Foo_%28bar%29) end." in result.markdown


def test_paragraph_wide_engine_link_is_moved_to_its_anchor() -> None:
    out, restored, unresolved = md.restore_links(
        "[Visit the docs or the FAQ.](https://d.example)",
        [("https://d.example", "docs"), ("https://f.example", "FAQ")],
    )
    assert out == "Visit the [docs](https://d.example) or the [FAQ](https://f.example)."
    assert restored == ["https://d.example", "https://f.example"] and not unresolved


def test_correct_engine_links_are_untouched() -> None:
    page = "See [**the docs**](https://d.example) and https://v.example/."
    anchors = [("https://d.example", "the docs"), ("https://v.example/", "https://v.example/")]
    assert md.restore_links(page, anchors) == (page, [], [])


def test_link_context_selects_the_right_occurrence() -> None:
    out, _, _ = md.restore_links(
        "Do not click here. Please click here.",
        [("https://x.example", "here", ("please", "click"))],
    )
    assert out == "Do not click here. Please click [here](https://x.example)."


def test_link_wrapped_over_two_lines_is_one_link() -> None:
    out, _, _ = md.restore_links(
        "See the project documentation now.",
        [
            ("https://x.example", "project", ("see", "the")),
            ("https://x.example", "documentation", ("see", "the", "project")),
        ],
    )
    assert out == "See the [project documentation](https://x.example) now."


def test_link_whose_url_is_a_prefix_of_another_is_reported_missing() -> None:
    page = "[foo](https://example.com/foo)"
    _, _, unresolved = md.restore_links(page, [("https://example.com", "")])
    assert unresolved == ["https://example.com"]


def test_swapped_targets_of_repeated_anchor_text_are_corrected() -> None:
    anchors = [
        ("https://a.example", "here", ("first",)),
        ("https://b.example", "here", ("first", "here", "second")),
    ]
    right = "First [here](https://a.example). Second [here](https://b.example)."
    swapped = "First [here](https://b.example). Second [here](https://a.example)."
    assert md.restore_links(swapped, anchors)[0] == right
    assert md.restore_links(right, anchors) == (right, [], [])


def test_encoded_reserved_characters_are_a_different_address() -> None:
    assert md.canonical_uri("https://e.example/a%2fb") != md.canonical_uri("https://e.example/a/b")
    assert md.canonical_uri("https://e.example/a%2fb") == md.canonical_uri(
        "https://e.example/a%2Fb"
    )
    assert md.canonical_uri("https://e.example/%C3%A9_%28x%29") == "https://e.example/é_(x)"


def test_links_do_not_break_images_or_table_cells() -> None:
    page = "![docs](a.png)\n\n|A|B|\n|---|---|\n|docs|x|"
    out, restored, _ = md.restore_links(page, [("https://d.example/a|b", "docs")])
    assert out == "![docs](a.png)\n\n|A|B|\n|---|---|\n|[docs](https://d.example/a%7Cb)|x|"
    assert restored and "https://d.example/a|b" in md.link_targets(out)


# ---- structure ---------------------------------------------------------------------


def test_code_comments_are_not_headings(tmp_path: Path) -> None:
    code = "# install first\npip install x\n# then run\nrun x\n"
    pdf = make_pdf(
        tmp_path / "code.pdf",
        para("Sample", "Heading1"),
        para(TEXT),
        Preformatted(code, STYLES["Code"]),
    )
    result = convert_pdf(pdf)
    assert "# install first\npip install x\n# then run\nrun x" in result.markdown
    assert [h for _, h in md.heading_lines(result.markdown)] == ["Sample"]


def test_heading_with_two_bold_runs_keeps_valid_markup() -> None:
    assert md.postprocess("# **A** and **B**") == "# **A** and **B**"
    assert md.postprocess("# **A and B**") == "# A and B"


def test_pipe_in_table_cell_is_escaped(tmp_path: Path) -> None:
    table = Table([["Item", "Qty", "Note"], ["One", "1", "a|b"], ["Two", "2", "c"]])
    table.setStyle([("GRID", (0, 0), (-1, -1), 0.5, colors.black)])
    result = convert_pdf(make_pdf(tmp_path / "t.pdf", para("T", "Heading1"), table))
    assert md.malformed_table_rows(result.markdown) == []
    assert "a\\|b" in result.markdown


def test_unrepairable_table_row_is_left_alone() -> None:
    page = "|A|B|\n|---|---|\n|1|x|y|"
    assert md.repair_table_rows(page, []) == page
    assert md.malformed_table_rows(page) == [(2, "|1|x|y|", 2)]


def test_table_header_with_pipe_is_repaired() -> None:
    page = "|A|B|Qty|\n|---|---|\n|x|1|"
    assert md.malformed_table_rows(page) == [(0, "|A|B|Qty|", 2)]
    fixed = md.repair_table_rows(page, [[["A|B", "Qty"], ["x", "1"]]])
    assert fixed == "|A\\|B|Qty|\n|---|---|\n|x|1|"


def test_ambiguous_table_row_is_not_repaired() -> None:
    page = "|A|B|\n|---|---|\n|ab|c|d|"
    assert md.repair_table_rows(page, [[["ab", "c|d"]], [["a", "bc|d"]]]) == page
    assert md.repair_table_rows(page, [[["ab", "c|d", ""]]]) == page  # other table width


def test_sideways_text_on_rotated_page_is_recovered(tmp_path: Path) -> None:
    doc = pymupdf.open()
    for rotation in (90, 180, 270):
        page = doc.new_page()
        page.insert_textbox((72, 72, 500, 400), TEXT)
        page.set_rotation(rotation)
    doc.save(tmp_path / "rotated.pdf")
    result = convert_pdf(tmp_path / "rotated.pdf")
    assert result.outcome == OutcomeKind.COMPLETE
    for page_result in result.pages:
        assert " ".join(TEXT.split()) in " ".join(page_result.markdown.split())
        if page_result.method == ExtractionMethod.TEXT_LAYER:
            assert any(
                i.page == page_result.number and i.category == IssueCategory.MISSING_TEXT
                for i in result.issues
            )


# ---- names, titles, damaged files ----------------------------------------------------


@pytest.mark.parametrize("title", ["T" * 6000, 'Line one\nLine "two"', "nul\x00 and \u2028 sep"])
def test_unusual_titles_do_not_break_front_matter(tmp_path: Path, title: str) -> None:
    pdf = make_pdf(tmp_path / "a.pdf", para("Hello", "Heading1"), para(TEXT), title=title)
    result = run_local(tmp_path / "out", pdf).results[0]
    assert result.outcome == OutcomeKind.COMPLETE, result.error
    lines = result.converted_path.read_text(encoding="utf-8").split("\n")
    assert lines[1].startswith('title: "') and lines[1].endswith('"')
    assert lines[2].startswith("source_file:")


def test_placeholder_title_is_replaced_by_heading(tmp_path: Path) -> None:
    pdf = make_pdf(tmp_path / "a.pdf", para("Real Title", "Heading1"), para(TEXT))
    assert convert_pdf(pdf).title == "Real Title"


def test_long_unicode_filename_from_drive(tmp_path: Path) -> None:
    source = SourceDocument(name="报告" * 100 + ".pdf", local_path=FIX / "sample.pdf")
    result = (
        BatchProcessor(OutputLayout.build(tmp_path / "out"), LocalFetcher(), BatchOptions())
        .run([source])
        .results[0]
    )
    assert result.outcome == OutcomeKind.COMPLETE, result.error


def test_lone_surrogate_in_name_does_not_stop_batch(tmp_path: Path) -> None:
    source = SourceDocument(name="bad\ud800name.pdf", local_path=FIX / "sample.pdf")
    layout = OutputLayout.build(tmp_path / "out")
    result = BatchProcessor(layout, LocalFetcher(), BatchOptions(write_manifest=False)).run(
        [source]
    )
    assert result.results[0].outcome == OutcomeKind.COMPLETE, result.results[0].error


def test_truncated_pdf_is_a_clean_conversion_error(tmp_path: Path) -> None:
    doc = pymupdf.open()
    for i in range(120):
        doc.new_page().insert_textbox((72, 72, 520, 700), f"Page {i} {TEXT}")
    (tmp_path / "t.pdf").write_bytes(doc.tobytes()[:20000])
    with pytest.raises(ConversionError):
        convert_pdf(tmp_path / "t.pdf")


def test_document_without_text_is_not_reported_as_passed(tmp_path: Path) -> None:
    doc = pymupdf.open()
    doc.new_page()
    doc.save(tmp_path / "blank.pdf")
    result = run_local(tmp_path / "out", tmp_path / "blank.pdf").results[0]
    assert result.outcome == OutcomeKind.FAILED
    assert result.assessment == Assessment.FAILED_QUALITY
    assert "No problems were detected" not in result.report_path.read_text(encoding="utf-8")


# ---- Drive -------------------------------------------------------------------------


def _drive() -> FakeDrive:
    d = FakeDrive()
    d.add(FakeItem("ROOTFOLDER01", "Inbox", FOLDER, []))
    data = (FIX / "sample.pdf").read_bytes()
    d.add(FakeItem("FILE_A_0001", "A.pdf", PDF, ["ROOTFOLDER01"], data))
    return d


def _drive_batch(d: FakeDrive, tmp_path: Path, retain: Path | None = None, **opts: Any) -> Any:
    sources = client(d).list_pdfs("ROOTFOLDER01")
    with DriveFetcher(client(d), retain_dir=retain, downloader_factory=FakeDownloader) as f:
        layout = OutputLayout.build(tmp_path / "out")
        return BatchProcessor(layout, f, BatchOptions(**opts), uploader=uploader(d)).run(sources)


def test_failed_download_keeps_earlier_conversion(tmp_path: Path) -> None:
    d = _drive()
    first = _drive_batch(d, tmp_path).results[0]
    before = (first.converted_path.read_bytes(), first.report_path.read_bytes())
    d.download_failures = [FakeHttpError(403, "forbidden")]
    d.calls.clear()
    second = _drive_batch(d, tmp_path, overwrite=True).results[0]
    assert second.outcome == OutcomeKind.FAILED and second.failure_stage == FailureStage.DOWNLOAD
    assert "existing output files were kept" in second.error
    assert (first.converted_path.read_bytes(), first.report_path.read_bytes()) == before
    assert not any(c in {"create", "update"} for c, _ in d.calls)


def test_unretainable_download_does_not_fail_conversion(tmp_path: Path) -> None:
    blocked = tmp_path / "file"
    blocked.write_text("x", encoding="utf-8")
    result = _drive_batch(_drive(), tmp_path, retain=blocked).results[0]
    assert result.outcome == OutcomeKind.COMPLETE and result.converted_path.is_file()


def _expired_token() -> Any:
    s = load_settings(max_retries=1)
    info = {
        "token": "a",
        "refresh_token": "b",
        "client_id": "c",
        "client_secret": "d",
        "scopes": [DRIVE_SCOPE],
        "expiry": "2020-01-01T00:00:00Z",
    }
    s.token_file.write_text(json.dumps(info), encoding="utf-8")
    return s


def test_offline_token_refresh_is_reported_cleanly(monkeypatch: pytest.MonkeyPatch) -> None:
    from google.auth.exceptions import RefreshError, TransportError
    from google.oauth2.credentials import Credentials

    def offline(self: Credentials, request: Any) -> None:
        raise TransportError("offline")

    monkeypatch.setattr(Credentials, "refresh", offline)
    with pytest.raises(DriveUnavailableError, match="network connection"):
        auth.load_credentials(_expired_token())
    assert is_transient(TransportError("offline"))
    assert isinstance(translate_http_error(RefreshError("revoked"), "x"), AuthenticationError)


def test_non_object_token_file_is_rejected() -> None:
    s = load_settings()
    s.token_file.write_text("[]", encoding="utf-8")
    with pytest.raises(AuthenticationError):
        auth.load_credentials(s)
    assert "unreadable" in auth.auth_status(s).message


def test_denied_consent_is_reported_cleanly(monkeypatch: pytest.MonkeyPatch) -> None:
    from google_auth_oauthlib.flow import InstalledAppFlow

    class Denied:
        def run_local_server(self, **kwargs: Any) -> None:
            raise RuntimeError("access_denied")

    monkeypatch.setattr(
        InstalledAppFlow, "from_client_secrets_file", staticmethod(lambda *a, **k: Denied())
    )
    s = load_settings()
    s.credentials_file.write_text("{}", encoding="utf-8")
    with pytest.raises(AuthenticationError, match="did not complete"):
        auth.login(s)


# ---- CLI and configuration -----------------------------------------------------------


def test_bracketed_paths_are_printed_in_full(tmp_path: Path) -> None:
    out = tmp_path / "out[draft]"
    res = CliRunner().invoke(
        cli.app, ["convert-file", "-i", str(FIX / "sample.pdf"), "-o", str(out)]
    )
    assert res.exit_code == 0
    assert res.stdout.replace("\n", "").count("out[draft]") >= 3


@pytest.mark.parametrize("extra", [[], ["--json"]])
def test_redirected_output_in_legacy_code_page(tmp_path: Path, extra: list[str]) -> None:
    pdf = tmp_path / "报告.pdf"
    pdf.write_bytes((FIX / "sample.pdf").read_bytes())
    code = "import sys; from pdfmd.cli import main; sys.argv[0] = 'pdfmd'; main()"
    args = ["convert-file", "-i", str(pdf), "-o", str(tmp_path / "out"), *extra]
    proc = subprocess.run(
        [sys.executable, "-X", "utf8=0", "-c", code, *args],
        capture_output=True,
        check=False,
        env={**os.environ, "PYTHONIOENCODING": "cp1252"},
    )
    assert proc.returncode == 0, proc.stderr.decode("cp1252", "replace")
    if extra:
        data = json.loads(proc.stdout.decode("cp1252"))
        assert data["results"][0]["source"]["name"] == "报告.pdf"


def test_home_directory_and_blank_temp_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PDFMD_TOKEN_FILE", "~/pdfmd-token.json")
    monkeypatch.setenv("PDFMD_TEMP_DIR", "")
    s = load_settings()
    assert s.token_file == Path.home() / "pdfmd-token.json"
    assert s.temp_dir is None


def test_unwritable_log_directory_is_a_clean_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    blocked = tmp_path / "file"
    blocked.write_text("x", encoding="utf-8")
    monkeypatch.setenv("PDFMD_WRITE_LOG_FILE", "true")
    res = CliRunner().invoke(
        cli.app, ["convert-file", "-i", str(FIX / "sample.pdf"), "-o", str(blocked)]
    )
    assert res.exit_code == cli.EXIT_OUTPUT


def test_logout_with_invalid_config_is_a_usage_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PDFMD_MAX_RETRIES", "many")
    assert CliRunner().invoke(cli.app, ["auth", "logout"]).exit_code == cli.EXIT_USAGE


def test_missing_primary_engine_fails_fast(monkeypatch: pytest.MonkeyPatch) -> None:
    import builtins

    from pdfmd.conversion.extractor import require_primary_engine

    real_import = builtins.__import__

    def fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "pymupdf4llm":
            raise ImportError("No module named 'pymupdf4llm'")
        return real_import(name, *args, **kwargs)

    require_primary_engine()
    monkeypatch.setattr(builtins, "__import__", fake_import)
    res = CliRunner().invoke(cli.app, ["convert-file", "-i", str(FIX / "sample.pdf")])
    assert res.exit_code == cli.EXIT_USAGE
    assert "onnxruntime" in res.output
