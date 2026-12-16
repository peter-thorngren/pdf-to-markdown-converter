"""Output directory layout, validation and safety checks."""

from __future__ import annotations

import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from pdfmd.utils.errors import (
    InsufficientDiskSpaceError,
    OutputPermissionError,
    UnsafePathError,
)

MIN_FREE_BYTES = 5 * 1024 * 1024  # always keep a small safety margin


@dataclass(frozen=True)
class OutputLayout:
    root: Path
    converted: Path
    reports: Path
    manifests: Path
    logs: Path

    @classmethod
    def build(
        cls,
        root: Path,
        converted: str = "converted",
        reports: str = "reports",
        manifests: str = "manifests",
        logs: str = "logs",
    ) -> OutputLayout:
        base = root.expanduser().resolve()
        return cls(base, base / converted, base / reports, base / manifests, base / logs)

    def ensure(self, *, manifests: bool = False, logs: bool = False) -> None:
        """Create required directories and verify they are writable."""
        dirs = [self.root, self.converted, self.reports]
        if manifests:
            dirs.append(self.manifests)
        if logs:
            dirs.append(self.logs)
        for directory in dirs:
            if directory.exists() and not directory.is_dir():
                raise OutputPermissionError(
                    f"Output path exists and is not a directory: {directory}"
                )
            try:
                directory.mkdir(parents=True, exist_ok=True)
            except PermissionError as exc:
                raise OutputPermissionError(f"Cannot create directory {directory}: {exc}") from exc
            except OSError as exc:
                raise OutputPermissionError(f"Cannot create directory {directory}: {exc}") from exc
            check_writable(directory)


def check_writable(directory: Path) -> None:
    """Verify writability by actually creating (and removing) a temp file."""
    if not os.access(directory, os.W_OK | os.X_OK):
        raise OutputPermissionError(f"Output directory is not writable: {directory}")
    try:
        fd, name = tempfile.mkstemp(prefix=".pdfmd-probe-", dir=directory)
        os.close(fd)
        Path(name).unlink()
    except OSError as exc:
        raise OutputPermissionError(
            f"Output directory is not writable: {directory}: {exc}"
        ) from exc


def ensure_within(base: Path, candidate: Path) -> Path:
    """Resolve ``candidate`` and ensure it stays inside ``base`` (traversal guard)."""
    base_resolved = base.resolve()
    resolved = candidate.resolve()
    if not resolved.is_relative_to(base_resolved):
        raise UnsafePathError(f"Refusing to write outside output directory: {candidate}")
    return resolved


def check_free_space(directory: Path, required_bytes: int) -> None:
    """Raise if the filesystem holding ``directory`` lacks space (best effort)."""
    try:
        free = shutil.disk_usage(directory).free
    except OSError:
        return  # not determinable on this platform; writes will still be checked
    if free < required_bytes + MIN_FREE_BYTES:
        raise InsufficientDiskSpaceError(
            f"Insufficient disk space in {directory}: {free} bytes free, "
            f"{required_bytes + MIN_FREE_BYTES} required"
        )
