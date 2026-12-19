"""Google Drive integration tests (fully mocked, no network)."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from pdfmd.drive.client import (
    ALLOWED_FILE_METHODS,
    DriveClient,
    ReadOnlyDriveService,
    parse_folder_id,
)
from pdfmd.drive.downloader import DriveFetcher
from pdfmd.models import OutcomeKind, SourceDocument
from pdfmd.output.directories import OutputLayout
from pdfmd.pipeline import BatchOptions, BatchProcessor
from pdfmd.utils.errors import (
    AuthenticationError,
    DownloadError,
    DriveError,
    DriveUnavailableError,
    FolderNotFoundError,
    InsufficientPermissionsError,
    NotAFolderError,
    ReadOnlyViolationError,
)
from tests.fakes import FOLDER, PDF, SHORTCUT, FakeDownloader, FakeDrive, FakeHttpError, FakeItem

FIX = Path(__file__).resolve().parents[1] / "fixtures"
SRC = Path(__file__).resolve().parents[2] / "src" / "pdfmd"
ROOT = "ROOTFOLDER01"


@pytest.fixture
def drive() -> FakeDrive:
    d = FakeDrive()
    sample = (FIX / "sample.pdf").read_bytes()
    d.add(FakeItem(ROOT, "Inbox", FOLDER, []))
    d.add(FakeItem("SUBFOLDER01", "Archive", FOLDER, [ROOT]))
    d.add(FakeItem("FILE_A_0001", "Annual_Report.pdf", PDF, [ROOT], sample))
    d.add(
        FakeItem(
            "FILE_B_0002",
            "Annual_Report.pdf",
            PDF,
            ["SUBFOLDER01"],
            (FIX / "math.pdf").read_bytes(),
        )
    )
    d.add(FakeItem("FILE_C_0003", "notes.txt", "text/plain", [ROOT], b"x"))
    d.add(FakeItem("FILE_D_0004", "Spreadsheet", "application/vnd.google-apps.spreadsheet", [ROOT]))
    d.add(
        FakeItem(
            "SHORTCUT001",
            "Linked",
            SHORTCUT,
            [ROOT],
            shortcutDetails={"targetId": "FILE_E_0005", "targetMimeType": PDF},
        )
    )
    d.add(FakeItem("FILE_E_0005", "Linked.pdf", PDF, ["ELSEWHERE01"], sample))
    d.add(
        FakeItem(
            "LOOPSHORT01",
            "Loop",
            SHORTCUT,
            ["SUBFOLDER01"],
            shortcutDetails={"targetId": ROOT, "targetMimeType": FOLDER},
        )
    )
    return d


def client(d: FakeDrive) -> DriveClient:
    return DriveClient(ReadOnlyDriveService(d), max_retries=4, sleep=lambda s: None)


# ---- folder IDs ------------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        "1AbCdEfGhIjKlMnOpQrStUv",
        "https://drive.google.com/drive/folders/1AbCdEfGhIjKlMnOpQrStUv",
        "https://drive.google.com/drive/folders/1AbCdEfGhIjKlMnOpQrStUv?usp=sharing",
        "https://drive.google.com/drive/u/1/folders/1AbCdEfGhIjKlMnOpQrStUv",
        "https://drive.google.com/open?id=1AbCdEfGhIjKlMnOpQrStUv",
        "  1AbCdEfGhIjKlMnOpQrStUv  ",
    ],
)
def test_parse_folder_id(value: str) -> None:
    assert parse_folder_id(value) == "1AbCdEfGhIjKlMnOpQrStUv"


@pytest.mark.parametrize(
    "value", ["", "short", "https://evil.example/folders/1AbCdEfGhIjKlMnOp", "a b c d e f g h"]
)
def test_parse_folder_id_rejects(value: str) -> None:
    with pytest.raises(DriveError):
        parse_folder_id(value)


# ---- discovery -----------------------------------------------------------------------


def test_list_top_level(drive: FakeDrive) -> None:
    docs = client(drive).list_pdfs(ROOT)
    assert sorted(d.drive_file_id for d in docs) == ["FILE_A_0001", "FILE_E_0005"]  # type: ignore[type-var]
    linked = next(d for d in docs if d.drive_file_id == "FILE_E_0005")
    assert linked.name == "Linked.pdf"


def test_list_recursive_with_cycle(drive: FakeDrive) -> None:
    docs = client(drive).list_pdfs(ROOT, recursive=True)
    assert sorted(d.relative_path for d in docs) == [
        "Annual_Report.pdf",
        "Archive/Annual_Report.pdf",
        "Linked",
    ]
    assert all(d.size_bytes for d in docs if d.relative_path != "Linked")  # shortcuts carry no size


def test_pagination(drive: FakeDrive) -> None:
    for i in range(7):
        drive.add(FakeItem(f"PAGED_{i:05d}", f"p{i}.pdf", PDF, [ROOT], b"%PDF-1.4"))
    drive.page_size = 3
    assert len(client(drive).list_pdfs(ROOT)) == 9


def test_empty_folder(drive: FakeDrive) -> None:
    drive.add(FakeItem("EMPTYFOLDER", "Empty", FOLDER, []))
    assert client(drive).list_pdfs("EMPTYFOLDER") == []


def test_missing_folder(drive: FakeDrive) -> None:
    with pytest.raises(FolderNotFoundError):
        client(drive).list_pdfs("DOESNOTEXIST")


def test_not_a_folder(drive: FakeDrive) -> None:
    with pytest.raises(NotAFolderError):
        client(drive).list_pdfs("FILE_A_0001")


def test_trashed_folder(drive: FakeDrive) -> None:
    drive.add(FakeItem("TRASHEDFOLD", "Old", FOLDER, [], trashed=True))
    with pytest.raises(FolderNotFoundError):
        client(drive).get_folder("TRASHEDFOLD")


def test_folder_shortcut_resolved(drive: FakeDrive) -> None:
    assert client(drive).get_folder("LOOPSHORT01")["id"] == ROOT


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (FakeHttpError(401), AuthenticationError),
        (FakeHttpError(403, "insufficientPermissions"), InsufficientPermissionsError),
        (FakeHttpError(400, "badRequest"), DriveError),
    ],
)
def test_permanent_errors_translated(
    drive: FakeDrive, error: Exception, expected: type[Exception]
) -> None:
    drive.fail_queue = [error]
    with pytest.raises(expected):
        client(drive).list_pdfs(ROOT)


def test_rate_limit_retried_then_succeeds(drive: FakeDrive) -> None:
    drive.fail_queue = [
        FakeHttpError(429),
        FakeHttpError(403, "rateLimitExceeded"),
        ConnectionError(),
    ]
    assert len(client(drive).list_pdfs(ROOT)) == 2


def test_persistent_outage(drive: FakeDrive) -> None:
    drive.fail_queue = [FakeHttpError(503)] * 10
    with pytest.raises(DriveUnavailableError):
        client(drive).list_pdfs(ROOT)
    drive.fail_queue = [FakeHttpError(403, "userRateLimitExceeded")] * 10
    with pytest.raises(DriveUnavailableError):
        client(drive).list_pdfs(ROOT)


# ---- downloads -------------------------------------------------------------------------


def fetcher(d: FakeDrive, tmp: Path, retain: Path | None = None) -> DriveFetcher:
    return DriveFetcher(
        client(d), temp_root=tmp / "tmp", retain_dir=retain, downloader_factory=FakeDownloader
    )


def test_download_and_cleanup(drive: FakeDrive, tmp_path: Path) -> None:
    source = client(drive).list_pdfs(ROOT)[0]
    with fetcher(drive, tmp_path) as f:
        with f.fetch(source) as path:
            assert path.read_bytes().startswith(b"%PDF")
            assert path.parent == f.tmpdir
        assert not path.exists()
        tmpdir = f.tmpdir
    assert not tmpdir.exists()


def test_download_retained_when_requested(drive: FakeDrive, tmp_path: Path) -> None:
    source = client(drive).list_pdfs(ROOT)[0]
    keep = tmp_path / "keep"
    with fetcher(drive, tmp_path, keep) as f, f.fetch(source):
        pass
    assert len(list(keep.glob("*.pdf"))) == 1


def test_download_retries_transient(drive: FakeDrive, tmp_path: Path) -> None:
    drive.download_failures = [ConnectionResetError(), FakeHttpError(500)]
    source = client(drive).list_pdfs(ROOT)[0]
    with fetcher(drive, tmp_path) as f, f.fetch(source) as path:
        assert path.stat().st_size == source.size_bytes


def test_download_failure(drive: FakeDrive, tmp_path: Path) -> None:
    drive.download_failures = [FakeHttpError(403, "cannotDownloadFile")]
    source = client(drive).list_pdfs(ROOT)[0]
    with fetcher(drive, tmp_path) as f:
        with pytest.raises(DownloadError):
            f.download(source)
        assert list(f.tmpdir.iterdir()) == []


def test_incomplete_download_detected(drive: FakeDrive, tmp_path: Path) -> None:
    drive.items["FILE_A_0001"].size_override = 10**7
    source = client(drive).list_pdfs(ROOT)[0]
    with fetcher(drive, tmp_path) as f, pytest.raises(DownloadError, match="Incomplete"):
        f.download(source)


def test_non_pdf_download_rejected(drive: FakeDrive, tmp_path: Path) -> None:
    drive.items["FILE_A_0001"].content = b"<html>login page</html>"
    source = client(drive).list_pdfs(ROOT)[0]
    with fetcher(drive, tmp_path) as f, pytest.raises(DownloadError, match="not a PDF"):
        f.download(source)


def test_download_requires_context_and_id(drive: FakeDrive, tmp_path: Path) -> None:
    f = fetcher(drive, tmp_path)
    with pytest.raises(RuntimeError):
        _ = f.tmpdir
    with f, pytest.raises(DownloadError):
        f.download(SourceDocument(name="x.pdf"))


# ---- end to end with pipeline ---------------------------------------------------------------


def test_drive_batch_end_to_end(drive: FakeDrive, tmp_path: Path) -> None:
    c = client(drive)
    sources = c.list_pdfs(ROOT, recursive=True)
    drive.items["FILE_E_0005"].content = b"%PDF-1.4 broken"
    drive.items["FILE_E_0005"].size_override = None
    layout = OutputLayout.build(tmp_path / "out")
    with fetcher(drive, tmp_path) as f:
        summary = BatchProcessor(layout, f, BatchOptions()).run(sources)
        tmpdir = f.tmpdir
    outcomes = {r.source.relative_path: r.outcome for r in summary.results}
    assert outcomes["Annual_Report.pdf"] == OutcomeKind.COMPLETE
    assert outcomes["Archive/Annual_Report.pdf"] == OutcomeKind.COMPLETE
    assert outcomes["Linked"] == OutcomeKind.FAILED
    converted_paths = [r.converted_path for r in summary.results if r.converted_path is not None]
    converted = sorted(p.name for p in converted_paths)
    assert len(converted) == 2 and all(n.startswith("Annual_Report_") for n in converted)
    assert 'google_drive_file_id: "FILE_A_0001"' in "".join(
        p.read_text(encoding="utf-8") for p in converted_paths
    )
    assert all(
        r.report_path is not None and r.report_path.parents[1] == r.converted_path.parents[1]
        for r in summary.results
        if r.converted_path is not None
    )
    assert not tmpdir.exists()
    # Only read operations were ever issued.
    assert {call for call, _ in drive.calls} <= ALLOWED_FILE_METHODS


def test_download_failure_in_batch_is_download_stage(drive: FakeDrive, tmp_path: Path) -> None:
    from pdfmd.models import FailureStage

    sources = client(drive).list_pdfs(ROOT)
    drive.download_failures = [FakeHttpError(404, "notFound")]
    with fetcher(drive, tmp_path) as f:
        summary = BatchProcessor(OutputLayout.build(tmp_path / "out"), f, BatchOptions()).run(
            sources
        )
    assert summary.results[0].failure_stage == FailureStage.DOWNLOAD
    assert summary.results[1].outcome == OutcomeKind.COMPLETE


# ---- read-only isolation ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "method", ["create", "update", "delete", "copy", "emptyTrash", "watch", "generateIds"]
)
def test_proxy_blocks_write_methods(drive: FakeDrive, method: str) -> None:
    with pytest.raises(ReadOnlyViolationError):
        getattr(ReadOnlyDriveService(drive).files(), method)


@pytest.mark.parametrize(
    "resource", ["permissions", "comments", "revisions", "drives", "changes", "replies"]
)
def test_proxy_blocks_other_resources(drive: FakeDrive, resource: str) -> None:
    with pytest.raises(ReadOnlyViolationError):
        getattr(ReadOnlyDriveService(drive), resource)


def test_proxy_allows_only_read_methods() -> None:
    assert frozenset({"list", "get", "get_media"}) == ALLOWED_FILE_METHODS


FORBIDDEN_NAMES = {
    "MediaFileUpload",
    "MediaIoBaseUpload",
    "MediaInMemoryUpload",
    "upload",
    "emptyTrash",
}
FORBIDDEN_CALLS = {
    "create",
    "update",
    "delete",
    "insert",
    "copy",
    "patch",
    "trash",
    "untrash",
    "move",
}


def _drive_sources() -> list[Path]:
    return sorted(SRC.rglob("*.py"))


def test_no_upload_or_write_api_usage_in_source() -> None:
    """Static check: no Drive write/upload primitives anywhere in the application."""
    offenders: list[str] = []
    for path in _drive_sources():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and node.id in FORBIDDEN_NAMES:
                offenders.append(f"{path.name}:{node.lineno} {node.id}")
            if isinstance(node, ast.Attribute) and node.attr in FORBIDDEN_NAMES:
                offenders.append(f"{path.name}:{node.lineno} {node.attr}")
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in FORBIDDEN_CALLS
                and isinstance(node.func.value, ast.Call)
                and isinstance(node.func.value.func, ast.Attribute)
                and node.func.value.func.attr in {"files", "permissions", "drives"}
            ):
                offenders.append(f"{path.name}:{node.lineno} .{node.func.attr}()")
    assert offenders == []


def test_only_readonly_scope_in_source() -> None:
    scopes: set[str] = set()
    for path in _drive_sources():
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and "googleapis.com/auth/" in node.value
            ):
                scopes.add(node.value)
    assert scopes == {"https://www.googleapis.com/auth/drive.readonly"}


def test_output_modules_never_import_drive() -> None:
    for sub in ("output", "conversion", "quality"):
        for path in (SRC / sub).rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.ImportFrom):
                    names = [node.module or ""]
                elif isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                else:
                    continue
                assert not any(
                    n.startswith(("pdfmd.drive", "googleapiclient", "google")) for n in names
                ), path
