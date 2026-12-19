"""In-memory fake of the Google Drive v3 API surface used by pdfmd.

It implements ``files().list/get/get_media`` and the ``create``/``update`` calls
used for uploading output, and records every call so tests can assert exactly
which operations were issued.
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


_QUOTED = r"'((?:[^'\\]|\\.)*)'"


def _unquote(value: str) -> str:
    return re.sub(r"\\(.)", r"\1", value)


@dataclass
class FakeMedia:
    """Stand-in for MediaIoBaseUpload carrying the bytes to upload."""

    data: bytes
    mime_type: str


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
        name_m = re.search(r"name = " + _QUOTED, q)
        mime_m = re.search(r"mimeType = " + _QUOTED, q)
        name = _unquote(name_m.group(1)) if name_m else None
        mime = _unquote(mime_m.group(1)) if mime_m else None

        def run() -> dict[str, Any]:
            kids = [
                i
                for i in self.d.items.values()
                if parent in i.parents
                and not i.trashed
                and (name is None or i.name == name)
                and (mime is None or i.mimeType == mime)
            ]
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

    def create(
        self, body: dict[str, Any], media_body: FakeMedia | None = None, **kwargs: Any
    ) -> _Request:
        self.d.calls.append(("create", body["name"]))

        def run() -> dict[str, Any]:
            self.d.next_id += 1
            item = self.d.add(
                FakeItem(
                    f"CREATED{self.d.next_id:05d}",
                    body["name"],
                    body.get("mimeType", "application/octet-stream"),
                    list(body.get("parents", [])),
                    media_body.data if media_body is not None else b"",
                )
            )
            return {"id": item.id}

        return _Request(run, self.d)

    def update(self, fileId: str, media_body: FakeMedia | None = None, **kwargs: Any) -> _Request:
        self.d.calls.append(("update", fileId))

        def run() -> dict[str, Any]:
            if fileId not in self.d.items:
                raise FakeHttpError(404, "notFound")
            if media_body is not None:
                self.d.items[fileId].content = media_body.data
            return {"id": fileId}

        return _Request(run, self.d)


@dataclass
class FakeDrive:
    items: dict[str, FakeItem] = field(default_factory=dict)
    calls: list[tuple[str, str]] = field(default_factory=list)
    fail_queue: list[Exception | None] = field(default_factory=list)
    download_failures: list[Exception] = field(default_factory=list)
    page_size: int = 1000
    next_id: int = 0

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
