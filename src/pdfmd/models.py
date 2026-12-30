"""Core data models shared across the application."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, Field


class Severity(StrEnum):
    CRITICAL = "critical"
    WARNING = "warning"
    INFO = "info"


class IssueCategory(StrEnum):
    MISSING_TEXT = "Missing text"
    INCORRECT_HEADINGS = "Incorrect headings"
    LOST_TABLE_STRUCTURE = "Lost table structure"
    COMPLEX_TABLE = "Complex table"
    READING_ORDER = "Incorrect reading order"
    OCR_UNCERTAINTY = "OCR uncertainty"
    SCANNED_PAGE = "Scanned page"
    UNSUPPORTED_IMAGE = "Unsupported images"
    DIAGRAM = "Diagram"
    MATH = "Mathematical expressions"
    SPECIAL_CHARACTERS = "Special-character corruption"
    MISSING_LINKS = "Missing links"
    FOOTNOTES = "Footnotes"
    EMPTY_PAGE = "Unexpectedly empty page"
    EXTRACTION_EXCEPTION = "Extraction exception"
    MULTI_COLUMN = "Multi-column layout"


class RecoveryStatus(StrEnum):
    NOT_ATTEMPTED = "Not attempted"
    RECOVERED = "Recovered automatically"
    PARTIAL = "Partially recovered"
    SUGGESTION = "Suggested correction included in this report"
    FAILED = "Recovery attempted, unsuccessful"
    NOT_POSSIBLE = "Automatic recovery not possible"


class Assessment(StrEnum):
    PASSED = "Passed"
    PASSED_WITH_WARNINGS = "Passed with warnings"
    FAILED_QUALITY = "Failed quality checks"
    PROCESSING_FAILED = "Processing failed"


class OutcomeKind(StrEnum):
    """How complete the produced output is."""

    COMPLETE = "complete"
    PARTIAL = "partial"
    FAILED = "failed"
    SKIPPED = "skipped"


class FailureStage(StrEnum):
    DISCOVERY = "discovery"
    DOWNLOAD = "download"
    CONVERSION = "conversion"
    QUALITY = "quality-check"
    WRITE = "local-write"


class ExtractionMethod(StrEnum):
    PRIMARY = "pymupdf4llm"
    PRIMARY_COLUMNS = "pymupdf4llm (legacy column mode)"
    SECONDARY = "pdfplumber"
    TEXT_LAYER = "pymupdf text layer"
    OCR = "tesseract-ocr"
    NONE = "none"


class Issue(BaseModel):
    id: str = ""
    severity: Severity
    category: IssueCategory
    page: int | None = None
    location: str | None = None
    description: str
    original_excerpt: str | None = None
    converted_excerpt: str | None = None
    recommendation: str = ""
    recovery: RecoveryStatus = RecoveryStatus.NOT_ATTEMPTED
    suggested_markdown: str | None = None
    needs_review: bool = True


class PageAnalysis(BaseModel):
    """Facts gathered about one page during the Examine step."""

    number: int
    native_text: str = ""
    native_word_count: int = 0
    char_count: int = 0
    image_count: int = 0
    image_coverage: float = 0.0
    drawing_count: int = 0
    link_uris: list[str] = Field(default_factory=list)
    is_scanned: bool = False
    is_garbled: bool = False  # the text layer exists but cannot be decoded
    is_empty: bool = False
    column_count: int = 1
    rotation: int = 0  # recorded before extraction: PyMuPDF4LLM resets it in memory
    has_math_fonts: bool = False
    fonts: list[str] = Field(default_factory=list)


class PageResult(BaseModel):
    number: int
    markdown: str
    method: ExtractionMethod
    word_coverage: float = 1.0
    ocr_confidence: float | None = None
    figure_count: int = 0  # figures that OCR examined
    figures_with_text: int = 0
    figure_confidence: float | None = None


class ConversionResult(BaseModel):
    """Output of the per-document conversion pipeline (no files written yet)."""

    source_name: str
    page_count: int
    markdown: str
    pages: list[PageResult]
    analyses: list[PageAnalysis]
    issues: list[Issue]
    methods: list[ExtractionMethod]
    ocr_requested: bool
    ocr_used: bool
    ocr_available: bool
    ocr_language: str | None = None
    assessment: Assessment
    outcome: OutcomeKind
    title: str | None = None
    duration_seconds: float = 0.0


class SourceDocument(BaseModel):
    """A PDF to be processed, local or from Google Drive."""

    name: str
    relative_path: str = ""
    local_path: Path | None = None
    drive_file_id: str | None = None
    drive_parent_id: str | None = None
    size_bytes: int | None = None
    modified_time: str | None = None

    @property
    def source_id(self) -> str:
        """Stable identifier used for collision handling and provenance."""
        if self.drive_file_id:
            return f"gdrive:{self.drive_file_id}"
        if self.local_path is not None:
            return f"local:{self.local_path.resolve().as_posix()}"
        return f"name:{self.relative_path or self.name}"


class DocumentResult(BaseModel):
    """Final per-document status reported in the batch summary and manifest."""

    source: SourceDocument
    outcome: OutcomeKind
    assessment: Assessment | None = None
    converted_path: Path | None = None
    report_path: Path | None = None
    failure_stage: FailureStage | None = None
    error: str | None = None
    warnings: int = 0
    critical: int = 0
    info: int = 0
    page_count: int | None = None
    skipped_reason: str | None = None
    duration_seconds: float = 0.0
    drive_upload_ids: list[str] = Field(default_factory=list)
    upload_error: str | None = None


class BatchSummary(BaseModel):
    started_at: datetime
    finished_at: datetime | None = None
    output_dir: Path
    discovered: int = 0
    results: list[DocumentResult] = Field(default_factory=list)
    dry_run: bool = False
    manifest_path: Path | None = None

    def count(self, outcome: OutcomeKind) -> int:
        return sum(1 for r in self.results if r.outcome == outcome)

    @property
    def failed(self) -> int:
        return self.count(OutcomeKind.FAILED)

    @property
    def partial(self) -> int:
        return self.count(OutcomeKind.PARTIAL)

    @property
    def completed(self) -> int:
        return self.count(OutcomeKind.COMPLETE)

    @property
    def skipped(self) -> int:
        return self.count(OutcomeKind.SKIPPED)

    @property
    def uploaded(self) -> int:
        return sum(1 for r in self.results if r.drive_upload_ids)

    @property
    def upload_failed(self) -> int:
        return sum(1 for r in self.results if r.upload_error)

    @property
    def total_warnings(self) -> int:
        return sum(r.warnings for r in self.results)
