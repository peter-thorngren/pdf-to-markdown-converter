"""Batch orchestration: Download -> Convert -> Report -> Save -> Dispose PDF -> Upload.

Every document is processed independently; a failure in one never stops the
batch and never removes completed output of another document.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from pdfmd import __version__
from pdfmd.conversion.engine import ConversionOptions, convert_pdf
from pdfmd.conversion.markdown import render_converted_document
from pdfmd.models import (
    Assessment,
    BatchSummary,
    DocumentResult,
    FailureStage,
    OutcomeKind,
    Severity,
    SourceDocument,
)
from pdfmd.output.directories import OutputLayout
from pdfmd.output.naming import NamedSource, assign_stems
from pdfmd.output.writer import (
    PairPlan,
    plan_pair,
    prepare_pair,
    read_source_key,
    source_key,
    write_pair,
)
from pdfmd.quality.report import render_failure_report, render_report
from pdfmd.utils.errors import (
    ConversionError,
    DriveError,
    OutputError,
    PdfmdError,
    QualityCheckError,
)
from pdfmd.utils.logging import get_logger

log = get_logger("pipeline")


class Fetcher(Protocol):
    """Provides a local PDF path for a source for the duration of a ``with`` block."""

    def fetch(self, source: SourceDocument) -> AbstractContextManager[Path]: ...


class LocalFetcher:
    """Local files need no download; the original file is never modified or deleted."""

    def fetch(self, source: SourceDocument) -> AbstractContextManager[Path]:
        @contextmanager
        def _cm() -> Iterator[Path]:
            if source.local_path is None:
                raise ConversionError(f"No local path for {source.name}")
            yield source.local_path

        return _cm()


class Uploader(Protocol):
    """Copies a document's written output files to a remote location."""

    def upload(self, source: SourceDocument, files: Sequence[Path]) -> list[str]: ...


ProgressCallback = Callable[[str, SourceDocument | None, DocumentResult | None], None]


@dataclass
class BatchOptions:
    overwrite: bool = False
    dry_run: bool = False
    write_manifest: bool = True
    conversion: ConversionOptions = field(default_factory=ConversionOptions)


def _relpath(target: Path, start: Path) -> str:
    try:
        return Path(os.path.relpath(target, start)).as_posix()
    except ValueError:  # different drives on Windows
        return target.as_posix()


class BatchProcessor:
    def __init__(
        self,
        layout: OutputLayout,
        fetcher: Fetcher,
        options: BatchOptions,
        progress: ProgressCallback | None = None,
        uploader: Uploader | None = None,
    ) -> None:
        self.layout = layout
        self.fetcher = fetcher
        self.options = options
        self.progress = progress or (lambda *_: None)
        self.uploader = uploader

    def run(self, sources: Sequence[SourceDocument]) -> BatchSummary:
        summary = BatchSummary(
            started_at=datetime.now(UTC),
            output_dir=self.layout.root,
            discovered=len(sources),
            dry_run=self.options.dry_run,
        )
        if not self.options.dry_run:
            self.layout.ensure(manifests=self.options.write_manifest)
        stems = assign_stems(NamedSource(s.source_id, s.name) for s in sources)
        self.progress("discovered", None, None)
        for source in sources:
            self.progress("start", source, None)
            result = self._process_one(source, stems[source.source_id])
            summary.results.append(result)
            self.progress("done", source, result)
        summary.finished_at = datetime.now(UTC)
        if self.options.write_manifest and not self.options.dry_run:
            summary.manifest_path = self._write_manifest(summary)
        return summary

    # -- per document ---------------------------------------------------------

    def _process_one(self, source: SourceDocument, stem: str) -> DocumentResult:
        started = time.perf_counter()
        try:
            plan = plan_pair(self.layout, stem, source.source_id, overwrite=self.options.overwrite)
        except (OutputError, OSError) as exc:
            return self._failed(source, FailureStage.WRITE, str(exc), started)

        if self.options.dry_run:
            return DocumentResult(
                source=source,
                outcome=OutcomeKind.SKIPPED,
                converted_path=plan.converted_path,
                report_path=plan.report_path,
                skipped_reason="dry run" if plan.action == "write" else f"dry run; {plan.reason}",
            )
        if plan.action == "skip":
            return DocumentResult(
                source=source,
                outcome=OutcomeKind.SKIPPED,
                converted_path=plan.converted_path,
                report_path=plan.report_path,
                skipped_reason=plan.reason,
            )

        result = self._produce(source, plan, started)
        self._upload(source, result)
        return result

    def _produce(self, source: SourceDocument, plan: PairPlan, started: float) -> DocumentResult:
        try:
            prepare_pair(plan)
            with self.fetcher.fetch(source) as pdf_path:
                return self._convert_and_write(source, pdf_path, plan, started)
        except DriveError as exc:
            if plan.replaces_existing and plan.converted_path.exists():
                # Nothing new was produced, so the earlier pair is still the best output.
                error = f"{exc} (the existing output files were kept)"
                return self._failed(source, FailureStage.DOWNLOAD, error, started)
            return self._failure_with_report(source, plan, FailureStage.DOWNLOAD, exc, started)
        except OutputError as exc:
            return self._failed(source, FailureStage.WRITE, str(exc), started)
        except PdfmdError as exc:
            return self._failure_with_report(source, plan, FailureStage.CONVERSION, exc, started)
        except Exception as exc:  # unexpected: keep the batch going
            log.exception("Unexpected error processing %s", source.name)
            return self._failure_with_report(source, plan, FailureStage.CONVERSION, exc, started)

    def _upload(self, source: SourceDocument, result: DocumentResult) -> None:
        """Upload the files just written; a failure never affects the local output."""
        files = [p for p in (result.converted_path, result.report_path) if p is not None]
        if self.uploader is None or not files:
            return
        try:
            result.drive_upload_ids = self.uploader.upload(source, files)
        except Exception as exc:
            error = str(exc) if isinstance(exc, PdfmdError) else f"{type(exc).__name__}: {exc}"
            log.error("Upload of %s output to Google Drive failed: %s", source.name, error)
            result.upload_error = error

    def _convert_and_write(
        self, source: SourceDocument, pdf_path: Path, plan: PairPlan, started: float
    ) -> DocumentResult:
        try:
            result = convert_pdf(pdf_path, self.options.conversion, source_name=source.name)
        except QualityCheckError as exc:
            return self._failure_with_report(source, plan, FailureStage.QUALITY, exc, started)
        except ConversionError as exc:
            return self._failure_with_report(source, plan, FailureStage.CONVERSION, exc, started)

        generated = datetime.now().astimezone()
        key = source_key(source.source_id)
        write_converted = result.outcome != OutcomeKind.FAILED
        converted_md = None
        if write_converted:
            converted_md = render_converted_document(
                body=result.markdown,
                title=result.title,
                source_name=source.name,
                source_key=key,
                drive_file_id=source.drive_file_id,
                generated=generated,
                assessment=result.assessment.value,
                report_relpath=_relpath(plan.report_path, plan.converted_path.parent),
                partial=result.outcome == OutcomeKind.PARTIAL,
                page_count=result.page_count,
            )
        report_md = render_report(
            result=result,
            source=source,
            source_key=key,
            generated=generated,
            converted_path=plan.converted_path if write_converted else None,
            report_path=plan.report_path,
            notes=plan.notes,
        )
        written_md, written_report = write_pair(plan, converted_md, report_md)
        self._verify(written_md, written_report, key)
        counts = {s: sum(1 for i in result.issues if i.severity == s) for s in Severity}
        return DocumentResult(
            source=source,
            outcome=result.outcome,
            assessment=result.assessment,
            converted_path=written_md,
            report_path=written_report,
            failure_stage=FailureStage.CONVERSION if result.outcome == OutcomeKind.FAILED else None,
            error="no text could be extracted" if result.outcome == OutcomeKind.FAILED else None,
            critical=counts[Severity.CRITICAL],
            warnings=counts[Severity.WARNING],
            info=counts[Severity.INFO],
            page_count=result.page_count,
            duration_seconds=round(time.perf_counter() - started, 3),
        )

    @staticmethod
    def _verify(converted: Path | None, report: Path, key: str) -> None:
        """Step 'verify output files are written successfully' before cleanup."""
        for path in (p for p in (converted, report) if p is not None):
            if not path.is_file() or path.stat().st_size == 0 or read_source_key(path) != key:
                from pdfmd.utils.errors import OutputWriteError

                raise OutputWriteError(f"Verification failed for written file {path}")

    def _failure_with_report(
        self,
        source: SourceDocument,
        plan: PairPlan,
        stage: FailureStage,
        exc: BaseException,
        started: float,
    ) -> DocumentResult:
        error = f"{type(exc).__name__}: {exc}" if not isinstance(exc, PdfmdError) else str(exc)
        log.debug("%s failed during %s: %s", source.name, stage.value, error)
        report_path: Path | None = None
        try:
            report_md = render_failure_report(
                source=source,
                source_key=source_key(source.source_id),
                generated=datetime.now().astimezone(),
                stage=stage,
                error=error,
                report_path=plan.report_path,
                diagnostics=[f"pdfmd {__version__}", f"source id: {source.source_id}"],
            )
            _, report_path = write_pair(plan, None, report_md)
            self._verify(None, report_path, source_key(source.source_id))
        except OutputError as write_exc:
            report_path = None
            log.error("Could not write failure report for %s: %s", source.name, write_exc)
        result = self._failed(source, stage, error, started)
        result.report_path = report_path
        result.assessment = Assessment.PROCESSING_FAILED
        return result

    @staticmethod
    def _failed(
        source: SourceDocument, stage: FailureStage, error: str, started: float
    ) -> DocumentResult:
        return DocumentResult(
            source=source,
            outcome=OutcomeKind.FAILED,
            failure_stage=stage,
            error=error,
            assessment=Assessment.PROCESSING_FAILED,
            duration_seconds=round(time.perf_counter() - started, 3),
        )

    def _write_manifest(self, summary: BatchSummary) -> Path | None:
        """Write a JSON batch manifest (metadata only, never document content)."""
        stamp = summary.started_at.strftime("%Y%m%dT%H%M%S%fZ")
        path = self.layout.manifests / f"batch-{stamp}.json"
        try:
            payload = summary_to_dict(summary)
            tmp = path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, path)
            return path
        except OSError as exc:
            log.warning("Could not write manifest: %s", exc)
            return None


def summary_to_dict(summary: BatchSummary) -> dict[str, object]:
    data = summary.model_dump(mode="json")
    data["totals"] = {
        "discovered": summary.discovered,
        "completed": summary.completed,
        "partial": summary.partial,
        "failed": summary.failed,
        "skipped": summary.skipped,
        "warnings": summary.total_warnings,
        "uploaded": summary.uploaded,
        "upload_failed": summary.upload_failed,
    }
    data["pdfmd_version"] = __version__
    return data


def exit_code_for(summary: BatchSummary) -> int:
    """0 = all converted (or skipped); 1 = a failed or partial document, or a failed upload."""
    return 1 if (summary.failed or summary.partial or summary.upload_failed) else 0
