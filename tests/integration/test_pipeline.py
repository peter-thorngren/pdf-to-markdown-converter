"""Batch pipeline and local output behaviour."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from pdfmd import pipeline
from pdfmd.models import Assessment, FailureStage, OutcomeKind, SourceDocument
from pdfmd.output.directories import OutputLayout
from pdfmd.output.naming import short_hash
from pdfmd.pipeline import BatchOptions, BatchProcessor, LocalFetcher, exit_code_for
from pdfmd.utils.errors import QualityCheckError

FIX = Path(__file__).resolve().parents[1] / "fixtures"


def src(path: Path, rel: str | None = None) -> SourceDocument:
    return SourceDocument(name=path.name, relative_path=rel or path.name, local_path=path)


def run(out: Path, sources: list[SourceDocument], **opts: object) -> pipeline.BatchSummary:
    layout = OutputLayout.build(out)
    return BatchProcessor(layout, LocalFetcher(), BatchOptions(**opts)).run(sources)  # type: ignore[arg-type]


def test_two_files_per_pdf_and_manifest(out_dir: Path) -> None:
    summary = run(out_dir, [src(FIX / "sample.pdf")])
    r = summary.results[0]
    assert r.outcome == OutcomeKind.COMPLETE and r.assessment == Assessment.PASSED
    assert r.converted_path == (out_dir / "sample" / "converted" / "sample.md").resolve()
    assert (
        r.report_path == (out_dir / "sample" / "reports" / "sample_conversion_report.md").resolve()
    )
    text = r.converted_path.read_text(encoding="utf-8")
    assert (
        text.startswith("---\n")
        and 'quality_report: "../reports/sample_conversion_report.md"' in text
    )
    manifest = json.loads(summary.manifest_path.read_text(encoding="utf-8"))  # type: ignore[union-attr]
    assert manifest["totals"]["completed"] == 1
    assert "markdown" not in json.dumps(manifest).lower() or "content" not in manifest
    assert exit_code_for(summary) == 0


def test_default_output_directory_is_created_in_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    summary = run(Path("output"), [src(FIX / "sample.pdf")])
    assert Path("output/sample/converted/sample.md").is_file()
    assert summary.output_dir == Path("output").resolve()


def test_failures_do_not_stop_batch_and_keep_completed_output(out_dir: Path) -> None:
    sources = [src(FIX / n) for n in ("sample.pdf", "corrupted.pdf", "encrypted.pdf", "math.pdf")]
    summary = run(out_dir, sources)
    outcomes = [r.outcome for r in summary.results]
    assert outcomes == [
        OutcomeKind.COMPLETE,
        OutcomeKind.FAILED,
        OutcomeKind.FAILED,
        OutcomeKind.COMPLETE,
    ]
    failed = summary.results[1]
    assert failed.failure_stage == FailureStage.CONVERSION and failed.converted_path is None
    assert failed.report_path and "Processing failed" in failed.report_path.read_text(
        encoding="utf-8"
    )
    assert not (out_dir / "corrupted" / "converted" / "corrupted.md").exists()
    assert (out_dir / "sample" / "converted" / "sample.md").exists()
    assert exit_code_for(summary) == 1


def test_scanned_without_ocr_writes_report_only(out_dir: Path) -> None:
    r = run(out_dir, [src(FIX / "scanned.pdf")]).results[0]
    assert r.outcome == OutcomeKind.FAILED and r.assessment == Assessment.FAILED_QUALITY
    assert (
        r.converted_path is None and not (out_dir / "scanned" / "converted" / "scanned.md").exists()
    )
    assert "no converted Markdown file was written" in r.report_path.read_text(encoding="utf-8")  # type: ignore[union-attr]


def test_partial_conversion_marked(out_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from pdfmd.conversion import engine

    monkeypatch.setattr(
        engine,
        "extract_primary",
        lambda doc, **k: {1: "PDF Conversion Test Document", 2: "", 3: ""},
    )
    monkeypatch.setattr(engine.SecondaryExtractor, "page_text", lambda self, n: "")
    r = run(out_dir, [src(FIX / "sample.pdf")]).results[0]
    assert r.outcome == OutcomeKind.PARTIAL
    assert "Partial conversion" in r.converted_path.read_text(encoding="utf-8")  # type: ignore[union-attr]


def test_duplicate_names_in_batch(tmp_path: Path, out_dir: Path) -> None:
    a = tmp_path / "a" / "Report.pdf"
    b = tmp_path / "b" / "report.pdf"
    for p in (a, b):
        p.parent.mkdir()
        shutil.copyfile(FIX / "sample.pdf", p)
    summary = run(out_dir, [src(a, "a/Report.pdf"), src(b, "b/report.pdf")])
    names = sorted(r.converted_path.name for r in summary.results)  # type: ignore[union-attr]
    assert len({n.lower() for n in names}) == 2
    for r in summary.results:
        stem = r.converted_path.stem  # type: ignore[union-attr]
        assert stem.endswith(short_hash(r.source.source_id))
        assert r.report_path.name == f"{stem}_conversion_report.md"  # type: ignore[union-attr]
        assert r.report_path.parents[1] == r.converted_path.parents[1]  # type: ignore[union-attr]
    assert len({r.converted_path.parents[1] for r in summary.results}) == 2  # type: ignore[union-attr]


def test_existing_output_protected_and_overwrite(out_dir: Path) -> None:
    first = run(out_dir, [src(FIX / "sample.pdf")]).results[0]
    first.converted_path.write_text(
        first.converted_path.read_text(encoding="utf-8") + "\nMANUAL EDIT\n", encoding="utf-8"
    )  # type: ignore[union-attr]
    second = run(out_dir, [src(FIX / "sample.pdf")]).results[0]
    assert second.outcome == OutcomeKind.SKIPPED and "--overwrite" in (second.skipped_reason or "")
    assert "MANUAL EDIT" in first.converted_path.read_text(encoding="utf-8")  # type: ignore[union-attr]
    third = run(out_dir, [src(FIX / "sample.pdf")], overwrite=True).results[0]
    assert third.outcome == OutcomeKind.COMPLETE
    assert "MANUAL EDIT" not in third.converted_path.read_text(encoding="utf-8")  # type: ignore[union-attr]


def test_different_source_same_name_across_runs(tmp_path: Path, out_dir: Path) -> None:
    other = tmp_path / "other" / "sample.pdf"
    other.parent.mkdir()
    shutil.copyfile(FIX / "math.pdf", other)
    run(out_dir, [src(FIX / "sample.pdf")])
    r = run(out_dir, [src(other)]).results[0]
    assert r.outcome == OutcomeKind.COMPLETE and r.converted_path.name != "sample.md"  # type: ignore[union-attr]
    assert "different source" in r.report_path.read_text(encoding="utf-8")  # type: ignore[union-attr]
    assert "zebra-quartz-nine" in (out_dir / "sample" / "converted" / "sample.md").read_text(
        encoding="utf-8"
    )


def test_dry_run_writes_nothing(out_dir: Path) -> None:
    summary = run(out_dir, [src(FIX / "sample.pdf")], dry_run=True)
    assert (
        summary.results[0].outcome == OutcomeKind.SKIPPED
        and summary.results[0].skipped_reason == "dry run"
    )
    assert summary.results[0].converted_path is not None
    assert not out_dir.exists()


def test_write_failure_is_reported_as_local_write(
    out_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pdfmd.utils.errors import OutputWriteError

    def boom(*a: object, **k: object) -> None:
        raise OutputWriteError("disk on fire")

    monkeypatch.setattr(pipeline, "write_pair", boom)
    summary = run(out_dir, [src(FIX / "sample.pdf"), src(FIX / "math.pdf")])
    assert [r.failure_stage for r in summary.results] == [FailureStage.WRITE, FailureStage.WRITE]


def test_quality_check_failure_stage(out_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from pdfmd.conversion import engine

    def crash(ctx: object) -> None:
        raise QualityCheckError("detector exploded")

    monkeypatch.setattr(engine, "analyze", crash)
    r = run(out_dir, [src(FIX / "sample.pdf")]).results[0]
    assert r.failure_stage == FailureStage.QUALITY and r.outcome == OutcomeKind.FAILED
    assert r.report_path and "quality-check" in r.report_path.read_text(encoding="utf-8")


def test_unexpected_exception_is_contained(out_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"n": 0}
    real = pipeline.convert_pdf

    def flaky(*a: object, **k: object) -> object:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("surprise")
        return real(*a, **k)  # type: ignore[arg-type]

    monkeypatch.setattr(pipeline, "convert_pdf", flaky)
    summary = run(out_dir, [src(FIX / "math.pdf"), src(FIX / "sample.pdf")])
    assert summary.results[0].outcome == OutcomeKind.FAILED and "surprise" in (
        summary.results[0].error or ""
    )
    assert summary.results[1].outcome == OutcomeKind.COMPLETE


def test_verification_detects_bad_write(out_dir: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pipeline, "read_source_key", lambda p: "wrong")
    r = run(out_dir, [src(FIX / "sample.pdf")]).results[0]
    assert r.failure_stage == FailureStage.WRITE


def test_unwritable_output_dir_is_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from pdfmd.output import directories
    from pdfmd.utils.errors import OutputPermissionError

    monkeypatch.setattr(directories.os, "access", lambda *a: False)
    with pytest.raises(OutputPermissionError):
        run(tmp_path / "ro", [src(FIX / "sample.pdf")])


def test_progress_callback_events(out_dir: Path) -> None:
    events: list[str] = []
    BatchProcessor(
        OutputLayout.build(out_dir),
        LocalFetcher(),
        BatchOptions(),
        progress=lambda e, s, r: events.append(e),
    ).run([src(FIX / "sample.pdf")])
    assert events == ["discovered", "start", "done"]


def test_local_source_files_untouched(sample_pdf: Path, out_dir: Path) -> None:
    before = sample_pdf.read_bytes()
    run(out_dir, [src(sample_pdf)])
    assert sample_pdf.read_bytes() == before


def test_local_fetcher_requires_path() -> None:
    from pdfmd.utils.errors import ConversionError

    with pytest.raises(ConversionError), LocalFetcher().fetch(SourceDocument(name="x.pdf")):
        pass


def test_manifest_write_failure_is_not_fatal(
    out_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = Path.write_text

    def deny(self: Path, *a: object, **k: object) -> int:
        if self.suffix == ".tmp":
            raise OSError("no space")
        return real(self, *a, **k)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "write_text", deny)
    summary = run(out_dir, [src(FIX / "sample.pdf")])
    assert summary.manifest_path is None and summary.completed == 1
