"""Upload of converted Markdown to Google Drive (fully mocked, no network)."""

from __future__ import annotations

from pathlib import Path

import pytest

from pdfmd.drive.client import FOLDER_MIME, DriveClient
from pdfmd.drive.downloader import DriveFetcher
from pdfmd.drive.uploader import MARKDOWN_MIME, DriveUploader
from pdfmd.models import BatchSummary, OutcomeKind, SourceDocument
from pdfmd.output.directories import OutputLayout
from pdfmd.pipeline import BatchOptions, BatchProcessor, exit_code_for
from pdfmd.utils.errors import OutputWriteError, UploadError
from tests.fakes import FOLDER, PDF, FakeDownloader, FakeDrive, FakeHttpError, FakeItem, FakeMedia

FIX = Path(__file__).resolve().parents[1] / "fixtures"
ROOT = "ROOTFOLDER01"
SUB = "SUBFOLDER01"


@pytest.fixture
def drive() -> FakeDrive:
    d = FakeDrive()
    sample = (FIX / "sample.pdf").read_bytes()
    d.add(FakeItem(ROOT, "Inbox", FOLDER, []))
    d.add(FakeItem(SUB, "Archive", FOLDER, [ROOT]))
    d.add(FakeItem("FILE_A_0001", "Annual Report.pdf", PDF, [ROOT], sample))
    d.add(FakeItem("FILE_B_0002", "Minutes.pdf", PDF, [SUB], sample))
    return d


def client(d: FakeDrive) -> DriveClient:
    return DriveClient(d, max_retries=3, sleep=lambda s: None)


def uploader(d: FakeDrive, folder: str = "output") -> DriveUploader:
    return DriveUploader(client(d), folder_name=folder, media_factory=FakeMedia)


def children(d: FakeDrive, parent: str) -> dict[str, FakeItem]:
    return {i.name: i for i in d.items.values() if parent in i.parents}


def run_batch(
    d: FakeDrive, tmp_path: Path, up: DriveUploader | None, *, overwrite: bool = False
) -> tuple[list[SourceDocument], BatchSummary]:
    sources = client(d).list_pdfs(ROOT, recursive=True)
    f = DriveFetcher(client(d), temp_root=tmp_path / "tmp", downloader_factory=FakeDownloader)
    with f:
        summary = BatchProcessor(
            OutputLayout.build(tmp_path / "out"),
            f,
            BatchOptions(overwrite=overwrite),
            uploader=up,
        ).run(sources)
    return sources, summary


def test_discovery_records_parent_folder(drive: FakeDrive) -> None:
    docs = {d.name: d for d in client(drive).list_pdfs(ROOT, recursive=True)}
    assert docs["Annual Report.pdf"].drive_parent_id == ROOT
    assert docs["Minutes.pdf"].drive_parent_id == SUB


def test_batch_uploads_markdown_next_to_each_pdf(drive: FakeDrive, tmp_path: Path) -> None:
    _, summary = run_batch(drive, tmp_path, uploader(drive))
    assert all(r.outcome == OutcomeKind.COMPLETE for r in summary.results)
    for parent in (ROOT, SUB):
        out = children(drive, parent)["output"]
        assert out.mimeType == FOLDER_MIME
        uploaded = children(drive, out.id)
        assert len(uploaded) == 2  # converted Markdown and quality report
        assert all(i.mimeType == MARKDOWN_MIME for i in uploaded.values())
    for r in summary.results:
        assert len(r.drive_upload_ids) == 2 and r.upload_error is None
        for path, file_id in zip(
            (r.converted_path, r.report_path), r.drive_upload_ids, strict=True
        ):
            assert drive.items[file_id].name == path.name
            assert drive.items[file_id].content == path.read_bytes()
    assert summary.uploaded == 2 and summary.upload_failed == 0
    assert exit_code_for(summary) == 0


def test_rerun_updates_instead_of_duplicating(drive: FakeDrive, tmp_path: Path) -> None:
    _, first = run_batch(drive, tmp_path, uploader(drive))
    count = len(drive.items)
    drive.calls.clear()
    _, second = run_batch(drive, tmp_path, uploader(drive), overwrite=True)
    assert len(drive.items) == count
    assert [c for c, _ in drive.calls].count("update") == 4
    assert not any(c == "create" for c, _ in drive.calls)
    ids = lambda s: sorted(i for r in s.results for i in r.drive_upload_ids)  # noqa: E731
    assert ids(first) == ids(second)


def test_existing_output_folder_is_reused(drive: FakeDrive, tmp_path: Path) -> None:
    drive.add(FakeItem("EXISTINGOUT1", "output", FOLDER, [ROOT]))
    drive.add(FakeItem("NOTAFOLDER01", "output", "text/plain", [SUB]))
    run_batch(drive, tmp_path, uploader(drive))
    assert len(children(drive, "EXISTINGOUT1")) == 2
    sub_outputs = [i for i in drive.items.values() if SUB in i.parents and i.name == "output"]
    assert sorted(i.mimeType for i in sub_outputs) == sorted([FOLDER_MIME, "text/plain"])


def test_custom_folder_name(drive: FakeDrive, tmp_path: Path) -> None:
    run_batch(drive, tmp_path, uploader(drive, "Markdown"))
    assert "Markdown" in children(drive, ROOT) and "output" not in children(drive, ROOT)


def test_skipped_documents_are_not_uploaded(drive: FakeDrive, tmp_path: Path) -> None:
    run_batch(drive, tmp_path, None)
    drive.calls.clear()
    _, summary = run_batch(drive, tmp_path, uploader(drive))
    assert all(r.outcome == OutcomeKind.SKIPPED for r in summary.results)
    assert not any(c in {"create", "update"} for c, _ in drive.calls)


def test_no_uploader_means_no_writes(drive: FakeDrive, tmp_path: Path) -> None:
    run_batch(drive, tmp_path, None)
    assert {c for c, _ in drive.calls} <= {"list", "get", "get_media"}


def test_failed_conversion_uploads_only_report(drive: FakeDrive, tmp_path: Path) -> None:
    drive.items["FILE_A_0001"].content = b"%PDF-1.4 broken"
    _, summary = run_batch(drive, tmp_path, uploader(drive))
    failed = next(r for r in summary.results if r.source.drive_file_id == "FILE_A_0001")
    assert failed.outcome == OutcomeKind.FAILED and failed.converted_path is None
    assert len(failed.drive_upload_ids) == 1
    assert drive.items[failed.drive_upload_ids[0]].name == failed.report_path.name


def test_unverified_failure_report_is_not_uploaded(
    drive: FakeDrive, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    drive.items["FILE_A_0001"].content = b"%PDF-1.4 broken"
    verify = BatchProcessor._verify

    def reject_failure_report(converted: Path | None, report: Path, key: str) -> None:
        if converted is None:
            raise OutputWriteError("Failure report verification failed")
        verify(converted, report, key)

    monkeypatch.setattr(BatchProcessor, "_verify", staticmethod(reject_failure_report))
    _, summary = run_batch(drive, tmp_path, uploader(drive))
    failed = next(r for r in summary.results if r.source.drive_file_id == "FILE_A_0001")
    assert failed.outcome == OutcomeKind.FAILED and failed.report_path is None
    assert not failed.drive_upload_ids
    assert "output" not in children(drive, ROOT)
    assert summary.uploaded == 1 and exit_code_for(summary) == 1


def test_upload_failure_keeps_local_output(drive: FakeDrive, tmp_path: Path) -> None:
    class Broken(DriveUploader):
        def output_folder(self, parent_id: str) -> str:
            raise FakeHttpError(403, "insufficientFilePermissions")

    _, summary = run_batch(drive, tmp_path, Broken(client(drive), media_factory=FakeMedia))
    for r in summary.results:
        assert r.outcome == OutcomeKind.COMPLETE and r.converted_path.is_file()
        assert r.upload_error and "FakeHttpError" in r.upload_error and not r.drive_upload_ids
    assert summary.upload_failed == 2
    assert exit_code_for(summary) == 1


def test_http_error_during_upload_is_translated(drive: FakeDrive, tmp_path: Path) -> None:
    up = uploader(drive)
    up.output_folder(ROOT)  # cache the folder; the next calls are lookup + create
    drive.fail_queue = [None, FakeHttpError(403, "insufficientFilePermissions")]
    md = tmp_path / "doc.md"
    md.write_text("# hi", encoding="utf-8")
    src = SourceDocument(name="a.pdf", drive_file_id="FILE_A_0001", drive_parent_id=ROOT)
    with pytest.raises(Exception, match="Insufficient permissions"):
        up.upload(src, [md])


def test_source_without_parent_is_rejected(drive: FakeDrive, tmp_path: Path) -> None:
    with pytest.raises(UploadError, match="no Drive parent"):
        uploader(drive).upload(SourceDocument(name="x.pdf", drive_file_id="F1"), [])


def test_unreadable_local_file_is_upload_error(drive: FakeDrive, tmp_path: Path) -> None:
    src = SourceDocument(name="x.pdf", drive_file_id="F1", drive_parent_id=ROOT)
    with pytest.raises(UploadError, match="Cannot read"):
        uploader(drive).upload(src, [tmp_path / "missing.md"])


def test_names_with_quotes_are_escaped(drive: FakeDrive, tmp_path: Path) -> None:
    md = tmp_path / "O'Brien's notes.md"
    md.write_text("v1", encoding="utf-8")
    src = SourceDocument(name="x.pdf", drive_file_id="F1", drive_parent_id=ROOT)
    up = uploader(drive, "it's output")
    first = up.upload(src, [md])
    md.write_text("v2", encoding="utf-8")
    second = uploader(drive, "it's output").upload(src, [md])
    assert first == second and drive.items[first[0]].content == b"v2"
    lists = [q for c, q in drive.calls if c == "list"]
    assert any("name = 'O\\'Brien\\'s notes.md'" in q for q in lists)


def test_default_media_is_non_resumable_markdown() -> None:
    from pdfmd.drive.uploader import _default_media

    media = _default_media(b"# hi", MARKDOWN_MIME)
    assert media.mimetype() == MARKDOWN_MIME and not media.resumable()
    assert media.getbytes(0, 4) == b"# hi"
