"""Read-only Google Drive client.

The underlying API service is wrapped in :class:`ReadOnlyDriveService`, which
exposes only ``files().list``, ``files().get`` and ``files().get_media``. Any
other attribute raises :class:`ReadOnlyViolationError`, so even a programming
mistake cannot create, update, delete, rename, move or share a Drive item.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from typing import Any, TypeVar
from urllib.parse import parse_qs, urlparse

from pdfmd.models import SourceDocument
from pdfmd.utils.errors import (
    AuthenticationError,
    DriveError,
    DriveUnavailableError,
    FolderNotFoundError,
    InsufficientPermissionsError,
    NotAFolderError,
    ReadOnlyViolationError,
)
from pdfmd.utils.logging import get_logger
from pdfmd.utils.retry import error_reason_of, http_status_of, is_transient, retry_call

log = get_logger("drive")
T = TypeVar("T")

FOLDER_MIME = "application/vnd.google-apps.folder"
PDF_MIME = "application/pdf"
SHORTCUT_MIME = "application/vnd.google-apps.shortcut"
ALLOWED_FILE_METHODS = frozenset({"list", "get", "get_media"})
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{10,}$")
_FILE_FIELDS = "id, name, mimeType, size, modifiedTime, shortcutDetails, trashed"


def parse_folder_id(value: str) -> str:
    """Accept a raw folder ID or any common Google Drive folder URL."""
    value = value.strip()
    if _ID_RE.match(value):
        return value
    parsed = urlparse(value)
    if parsed.scheme in {"http", "https"} and parsed.netloc.endswith("google.com"):
        match = re.search(r"/folders/([A-Za-z0-9_-]{10,})", parsed.path)
        if match:
            return match.group(1)
        ids = parse_qs(parsed.query).get("id")
        if ids and _ID_RE.match(ids[0]):
            return ids[0]
    raise DriveError(f"Not a valid Google Drive folder ID or URL: {value!r}")


class _ReadOnlyFiles:
    def __init__(self, files_resource: Any) -> None:
        self._files = files_resource

    def __getattr__(self, name: str) -> Any:
        if name not in ALLOWED_FILE_METHODS:
            raise ReadOnlyViolationError(
                f"Drive operation files().{name} is not permitted (read-only)"
            )
        return getattr(self._files, name)


class ReadOnlyDriveService:
    """Allow-list proxy around a ``googleapiclient`` Drive v3 service."""

    def __init__(self, service: Any) -> None:
        self._service = service

    def files(self) -> _ReadOnlyFiles:
        return _ReadOnlyFiles(self._service.files())

    def __getattr__(self, name: str) -> Any:
        raise ReadOnlyViolationError(f"Drive resource '{name}' is not permitted (read-only)")


def build_service(credentials: Any) -> ReadOnlyDriveService:
    from googleapiclient.discovery import build

    service = build("drive", "v3", credentials=credentials, cache_discovery=False)
    return ReadOnlyDriveService(service)


def translate_http_error(exc: BaseException, context: str) -> DriveError:
    status = http_status_of(exc)
    reason = error_reason_of(exc) or ""
    if status == 401:
        return AuthenticationError(
            f"Google Drive rejected the credentials ({context}). Run 'pdfmd auth login'."
        )
    if status == 403 and is_transient(exc):
        return DriveUnavailableError(
            f"Google Drive rate limit persisted ({context}); try again later."
        )
    if status == 403:
        return InsufficientPermissionsError(
            f"Insufficient permissions for {context} ({reason or 'forbidden'})."
        )
    if status == 404:
        return FolderNotFoundError(f"Not found or not shared with this account: {context}.")
    if is_transient(exc):
        return DriveUnavailableError(
            f"Google Drive unavailable ({context}): {type(exc).__name__}: {exc}"
        )
    return DriveError(f"Google Drive error ({context}): {type(exc).__name__}: {exc}")


class DriveClient:
    """High-level read-only operations: folder lookup, PDF discovery, downloads."""

    def __init__(
        self,
        service: ReadOnlyDriveService,
        *,
        max_retries: int = 5,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self.service = service
        self.max_retries = max_retries
        self._sleep = sleep

    def _call(self, request_factory: Callable[[], Any], context: str) -> Any:
        def run() -> Any:
            return request_factory().execute(num_retries=0)

        kwargs: dict[str, Any] = {"max_attempts": self.max_retries, "description": context}
        if self._sleep is not None:
            kwargs["sleep"] = self._sleep
        try:
            return retry_call(run, **kwargs)
        except DriveError:
            raise
        except Exception as exc:
            raise translate_http_error(exc, context) from exc

    def get_metadata(self, file_id: str) -> dict[str, Any]:
        result: dict[str, Any] = self._call(
            lambda: self.service.files().get(
                fileId=file_id, fields=_FILE_FIELDS, supportsAllDrives=True
            ),
            f"file {file_id}",
        )
        return result

    def get_folder(self, folder_id: str) -> dict[str, Any]:
        meta = self.get_metadata(folder_id)
        if meta.get("mimeType") == SHORTCUT_MIME:
            details = meta.get("shortcutDetails") or {}
            if details.get("targetMimeType") == FOLDER_MIME:
                return self.get_folder(details["targetId"])
        if meta.get("mimeType") != FOLDER_MIME:
            raise NotAFolderError(f"{meta.get('name', folder_id)} is not a folder")
        if meta.get("trashed"):
            raise FolderNotFoundError(f"Folder {meta.get('name', folder_id)} is in the trash")
        return meta

    def _children(self, folder_id: str) -> Iterator[dict[str, Any]]:
        token: str | None = None
        query = f"'{folder_id}' in parents and trashed = false"
        while True:
            response = self._call(
                lambda t=token: self.service.files().list(  # type: ignore[misc]
                    q=query,
                    fields=f"nextPageToken, files({_FILE_FIELDS})",
                    pageSize=1000,
                    pageToken=t,
                    supportsAllDrives=True,
                    includeItemsFromAllDrives=True,
                    orderBy="folder,name",
                ),
                f"folder listing {folder_id}",
            )
            yield from response.get("files", [])
            token = response.get("nextPageToken")
            if not token:
                return

    def list_pdfs(self, folder_id: str, *, recursive: bool = False) -> list[SourceDocument]:
        """Discover PDFs (and shortcuts to PDFs) in a folder, optionally recursively."""
        root = self.get_folder(folder_id)
        found: list[SourceDocument] = []
        seen_files: set[str] = set()
        visited: set[str] = set()

        def walk(fid: str, prefix: str) -> None:
            if fid in visited:
                return
            visited.add(fid)
            for item in self._children(fid):
                mime = item.get("mimeType")
                name = item.get("name", "untitled")
                target_id, target_mime = item["id"], mime
                if mime == SHORTCUT_MIME:
                    details = item.get("shortcutDetails") or {}
                    target_id = details.get("targetId", item["id"])
                    target_mime = details.get("targetMimeType")
                if target_mime == FOLDER_MIME:
                    if recursive:
                        walk(target_id, f"{prefix}{name}/")
                    continue
                is_pdf = target_mime == PDF_MIME or (
                    mime != SHORTCUT_MIME
                    and name.lower().endswith(".pdf")
                    and mime == "application/octet-stream"
                )
                if not is_pdf or target_id in seen_files:
                    continue
                seen_files.add(target_id)
                size = item.get("size")
                found.append(
                    SourceDocument(
                        name=name if name.lower().endswith(".pdf") else f"{name}.pdf",
                        relative_path=f"{prefix}{name}",
                        drive_file_id=target_id,
                        size_bytes=int(size) if size is not None else None,
                        modified_time=item.get("modifiedTime"),
                    )
                )

        walk(root["id"], "")
        log.info("Discovered %d PDF(s) in folder %s", len(found), root.get("name", folder_id))
        return found

    def media_request(self, file_id: str) -> Any:
        return self.service.files().get_media(fileId=file_id, supportsAllDrives=True)
