"""Secure temporary download of Drive PDFs.

Each batch gets a private temporary directory (mode 0700). A PDF is
downloaded, size- and header-checked, handed to the converter, and deleted
after conversion/local writing, before upload, unless ``retain_downloads`` is
set, in which case it is moved to ``<output>/downloads/`` for troubleshooting.
Disposal also runs after processing errors.
"""

from __future__ import annotations

import contextlib
import shutil
import tempfile
import time
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from types import TracebackType
from typing import Any

from pdfmd.drive.client import DriveClient, translate_http_error
from pdfmd.models import SourceDocument
from pdfmd.output.naming import sanitize_stem, short_hash
from pdfmd.utils.errors import DownloadError, DriveError
from pdfmd.utils.logging import get_logger
from pdfmd.utils.retry import retry_call

log = get_logger("download")
CHUNK_SIZE = 8 * 1024 * 1024


def _default_downloader(fh: Any, request: Any) -> Any:
    from googleapiclient.http import MediaIoBaseDownload

    return MediaIoBaseDownload(fh, request, chunksize=CHUNK_SIZE)


class DriveFetcher:
    """Implements the pipeline ``Fetcher`` protocol for Google Drive sources."""

    def __init__(
        self,
        client: DriveClient,
        *,
        temp_root: Path | None = None,
        retain_dir: Path | None = None,
        downloader_factory: Any = None,
    ) -> None:
        self.client = client
        self.temp_root = temp_root
        self.retain_dir = retain_dir
        self._factory = downloader_factory or _default_downloader
        self._tmpdir: Path | None = None

    def __enter__(self) -> DriveFetcher:
        if self.temp_root is not None:
            self.temp_root.mkdir(parents=True, exist_ok=True)
        self._tmpdir = Path(tempfile.mkdtemp(prefix="pdfmd-", dir=self.temp_root))
        with contextlib.suppress(OSError):
            self._tmpdir.chmod(0o700)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.cleanup()

    def cleanup(self) -> None:
        if self._tmpdir is not None:
            shutil.rmtree(self._tmpdir, ignore_errors=True)
            self._tmpdir = None

    @property
    def tmpdir(self) -> Path:
        if self._tmpdir is None:
            raise RuntimeError("DriveFetcher must be used as a context manager")
        return self._tmpdir

    def download(self, source: SourceDocument) -> Path:
        if not source.drive_file_id:
            raise DownloadError(f"{source.name} has no Drive file ID")
        file_id = source.drive_file_id
        dest = self.tmpdir / f"{short_hash(file_id, 12)}.pdf"

        def attempt() -> None:
            with dest.open("wb") as fh:
                downloader = self._factory(fh, self.client.media_request(file_id))
                done = False
                while not done:
                    _status, done = downloader.next_chunk(num_retries=0)

        try:
            retry_call(
                attempt,
                max_attempts=self.client.max_retries,
                description=f"download of {source.name}",
                sleep=self.client._sleep or time.sleep,
            )
        except DriveError:
            dest.unlink(missing_ok=True)
            raise
        except Exception as exc:
            dest.unlink(missing_ok=True)
            translated = translate_http_error(exc, f"download of {source.name}")
            raise DownloadError(str(translated)) from exc

        size = dest.stat().st_size
        if source.size_bytes is not None and size != source.size_bytes:
            dest.unlink(missing_ok=True)
            raise DownloadError(
                f"Incomplete download of {source.name}: {size} of {source.size_bytes} bytes"
            )
        with dest.open("rb") as fh:
            header = fh.read(1024)
        if b"%PDF-" not in header:  # file closed first: Windows cannot delete open files
            dest.unlink(missing_ok=True)
            raise DownloadError(f"Downloaded file {source.name} is not a PDF")
        return dest

    def fetch(self, source: SourceDocument) -> AbstractContextManager[Path]:
        @contextmanager
        def _cm() -> Iterator[Path]:
            path = self.download(source)
            try:
                yield path
            finally:
                self._dispose(path, source)

        return _cm()

    def _dispose(self, path: Path, source: SourceDocument) -> None:
        if not path.exists():
            return
        # The output files are already written at this point: a housekeeping problem
        # must not turn a finished conversion into a failure.
        try:
            if self.retain_dir is not None:
                self.retain_dir.mkdir(parents=True, exist_ok=True)
                target = self.retain_dir / (
                    f"{sanitize_stem(source.name)}_{short_hash(source.source_id)}.pdf"
                )
                shutil.move(path, target)
                log.info("Retained downloaded PDF at %s", target)
            else:
                path.unlink(missing_ok=True)
        except OSError as exc:
            log.warning("Could not retain or remove the download of %s: %s", source.name, exc)
