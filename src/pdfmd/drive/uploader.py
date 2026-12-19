"""Upload of converted Markdown files back to Google Drive.

For each Drive source, the files written locally (converted Markdown and quality
report) are uploaded into an output subfolder (default ``output``) of the Drive
folder that contains the PDF. The subfolder is created on first use. A file with
the same name already in that subfolder is updated in place, so re-running a
conversion never creates duplicates.
"""

from __future__ import annotations

import io
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from pdfmd.drive.client import FOLDER_MIME, DriveClient
from pdfmd.models import SourceDocument
from pdfmd.utils.errors import UploadError
from pdfmd.utils.logging import get_logger

log = get_logger("upload")
MARKDOWN_MIME = "text/markdown"

MediaFactory = Callable[[bytes, str], Any]


def _default_media(data: bytes, mime_type: str) -> Any:
    from googleapiclient.http import MediaIoBaseUpload

    return MediaIoBaseUpload(io.BytesIO(data), mimetype=mime_type, resumable=False)


class DriveUploader:
    """Implements the pipeline ``Uploader`` protocol for Google Drive sources."""

    def __init__(
        self,
        client: DriveClient,
        *,
        folder_name: str = "output",
        media_factory: MediaFactory | None = None,
    ) -> None:
        self.client = client
        self.folder_name = folder_name
        self._media = media_factory or _default_media
        self._folders: dict[str, str] = {}

    def output_folder(self, parent_id: str) -> str:
        """Return the ID of the output subfolder in ``parent_id``, creating it if needed."""
        if parent_id not in self._folders:
            existing = self.client.find_child(parent_id, self.folder_name, mime_type=FOLDER_MIME)
            if existing is not None:
                self._folders[parent_id] = existing["id"]
            else:
                self._folders[parent_id] = self.client.create_folder(parent_id, self.folder_name)
                log.info("Created Drive folder %r in %s", self.folder_name, parent_id)
        return self._folders[parent_id]

    def upload(self, source: SourceDocument, files: Sequence[Path]) -> list[str]:
        """Upload ``files`` next to ``source`` in Drive; return the Drive file IDs."""
        if not source.drive_parent_id:
            raise UploadError(f"{source.name} has no Drive parent folder to upload into")
        folder_id = self.output_folder(source.drive_parent_id)
        ids: list[str] = []
        for path in files:
            try:
                data = path.read_bytes()
            except OSError as exc:
                raise UploadError(f"Cannot read {path} for upload: {exc}") from exc
            existing = self.client.find_child(folder_id, path.name)
            file_id = self.client.upload_file(
                folder_id,
                path.name,
                lambda d=data: self._media(d, MARKDOWN_MIME),  # type: ignore[misc]
                mime_type=MARKDOWN_MIME,
                existing_id=existing["id"] if existing else None,
            )
            log.info(
                "%s %s in Drive folder %s/%s",
                "Updated" if existing else "Uploaded",
                path.name,
                source.relative_path.rpartition("/")[0] or ".",
                self.folder_name,
            )
            ids.append(file_id)
        return ids
