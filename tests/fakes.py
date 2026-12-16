"""In-memory fake of the Google Drive v3 API surface used by pdfmd.

It implements only ``files().list/get/get_media``; it has no create/update/
delete at all, and records every call so tests can assert that no write
operation was ever attempted.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

FOLDER = "application/vnd.google-apps.folder"
PDF = "application/pdf"
SHORTCUT = "application/vnd.google-apps.shortcut"


class FakeHttpError(Exception):
    """Mimics googleapiclient.errors.HttpError enough for our error handling."""

    def __init__(self, status: int, reason: str = "") -> None:
        super().__init__(f"HTTP {status} {reason}")
        self.resp = type("Resp", (), {"status": status})()
        self.error_details = [{"reason": reason}] if reason else []
        self.reason = reason


@dataclass
class FakeItem:
    id: str
    name: str
    mimeType: str
    parents: list[str]
    content: bytes = b""
    trashed: bool = False
    shortcutDetails: dict[str, str] | None = None
    size_override: int | None = None

    def meta(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "id": self.id,
            "name": self.name,
            "mimeType": self.mimeType,
            "modifiedTime": "2026-01-01T00:00:00Z",
            "trashed": self.trashed,
        }
        if self.mimeType not in (FOLDER, SHORTCUT):
            data["size"] = str(
                self.size_override if self.size_override is not None else len(self.content)
            )
        if self.shortcutDetails:
            data["shortcutDetails"] = self.shortcutDetails
        return data


class _Request:
    def __init__(self, fn: Any, drive: FakeDrive) -> None:
        self._fn = fn
        self._drive = drive

    def execute(self, num_retries: int = 0) -> Any:
        if self._drive.fail_queue:
            err = self._drive.fail_queue.pop(0)
            if err is not None:
                raise err
        return self._fn()


@dataclass
class MediaRequest:
    file_id: str
    drive: FakeDrive


class _Files:
    def __init__(self, drive: FakeDrive) -> None:
        self.d = drive

    def list(
        self, q: str = "", pageSize: int = 100, pageToken: str | None = None, **kwargs: Any
    ) -> _Request:
        self.d.calls.append(("list", q))
        parent = re.search(r"'([^']+)' in parents", q).group(1)  # type: ignore[union-attr]

        def run() -> dict[str, Any]:
            kids = [i for i in self.d.items.values() if parent in i.parents and not i.trashed]
            start = int(pageToken or 0)
            size = self.d.page_size
            page = kids[start : start + size]
            out: dict[str, Any] = {"files": [k.meta() for k in page]}
            if start + size < len(kids):
                out["nextPageToken"] = str(start + size)
            return out

        return _Request(run, self.d)

    def get(self, fileId: str, **kwargs: Any) -> _Request:
        self.d.calls.append(("get", fileId))

        def run() -> dict[str, Any]:
            if fileId not in self.d.items:
                raise FakeHttpError(404, "notFound")
            return self.d.items[fileId].meta()

        return _Request(run, self.d)

    def get_media(self, fileId: str, **kwargs: Any) -> MediaRequest:
        self.d.calls.append(("get_media", fileId))
        return MediaRequest(fileId, self.d)


@dataclass
class FakeDrive:
    items: dict[str, FakeItem] = field(default_factory=dict)
    calls: list[tuple[str, str]] = field(default_factory=list)
    fail_queue: list[Exception | None] = field(default_factory=list)
    download_failures: list[Exception] = field(default_factory=list)
    page_size: int = 1000

    def files(self) -> _Files:
        return _Files(self)

    def add(self, item: FakeItem) -> FakeItem:
        self.items[item.id] = item
        return item


class FakeDownloader:
    """Stand-in for MediaIoBaseDownload writing the fake item's content."""

    def __init__(self, fh: Any, request: MediaRequest) -> None:
        self.fh = fh
        self.request = request

    def next_chunk(self, num_retries: int = 0) -> tuple[None, bool]:
        drive = self.request.drive
        if drive.download_failures:
            raise drive.download_failures.pop(0)
        item = drive.items.get(self.request.file_id)
        if item is None:
            raise FakeHttpError(404, "notFound")
        self.fh.write(item.content)
        return None, True
