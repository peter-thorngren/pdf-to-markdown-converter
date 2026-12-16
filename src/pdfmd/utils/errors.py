"""Exception hierarchy.

Each stage of processing raises its own error type so that the batch summary
can distinguish download failures, conversion failures, quality-check failures
and local write failures.
"""

from __future__ import annotations


class PdfmdError(Exception):
    """Base class for all application errors."""

    exit_code: int = 1


class ConfigurationError(PdfmdError):
    """Invalid or missing configuration."""

    exit_code = 2


# --- Google Drive (input side) -------------------------------------------------


class DriveError(PdfmdError):
    """Base class for Google Drive problems."""

    exit_code = 4


class AuthenticationError(DriveError):
    """Credentials are missing, invalid or expired and cannot be refreshed."""

    exit_code = 3


class InsufficientPermissionsError(DriveError):
    """The authenticated account cannot read the requested resource."""


class FolderNotFoundError(DriveError):
    """The folder ID does not exist or is not visible to the account."""


class NotAFolderError(DriveError):
    """The given ID refers to a file, not a folder."""


class DriveUnavailableError(DriveError):
    """Network failures or rate limits persisted after all retries."""


class DownloadError(DriveError):
    """A PDF could not be downloaded or the download was incomplete."""


class ReadOnlyViolationError(DriveError):
    """Raised if any code path attempts a non read-only Drive operation."""


# --- Conversion ----------------------------------------------------------------


class ConversionError(PdfmdError):
    """The PDF could not be converted (malformed, encrypted, engine failure)."""


class QualityCheckError(PdfmdError):
    """The quality analysis itself crashed."""


# --- Local output --------------------------------------------------------------


class OutputError(PdfmdError):
    """Base class for local filesystem output errors."""


class UnsafePathError(OutputError):
    """A computed output path escapes the output directory."""


class OutputPermissionError(OutputError):
    """The output directory is not writable."""


class InsufficientDiskSpaceError(OutputError):
    """Not enough free space to write output files."""


class OutputWriteError(OutputError):
    """A write or atomic replace failed."""
