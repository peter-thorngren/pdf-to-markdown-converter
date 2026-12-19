"""Built-in self test (``pdfmd test``).

Converts the bundled synthetic PDF with the local pipeline into a temporary
output directory and validates both generated Markdown files. No Google
Drive connection, credentials or network access are used.
"""

from __future__ import annotations

import re
import shutil
import socket
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from importlib import resources
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from pdfmd.conversion.engine import ConversionOptions
from pdfmd.models import OutcomeKind, SourceDocument
from pdfmd.output.directories import OutputLayout
from pdfmd.pipeline import BatchOptions, BatchProcessor, LocalFetcher

EXPECTED_PHRASES = [
    "PDF Conversion Test Document",
    "Special characters: café, naïve, façade, Zürich, € 1,234.56",
    "zebra-quartz-nine",
    "All regions improved compared with the previous quarter.",
]
EXPECTED_HEADINGS = [
    "1. Introduction",
    "1.1 Key Features",
    "1.2 Processing Steps",
    "2. Quarterly Results",
    "2.1 Observations",
    "3. Conclusion",
]
EXPECTED_LINKS = ["https://example.com/pdfmd/docs", "https://example.org/faq"]
REPORT_SECTIONS = [
    "## Document Information",
    "## Conversion Summary",
    "## Detailed Findings",
    "## Review Checklist",
    "## Final Assessment",
]


class SelfTestCheck(BaseModel):
    name: str
    passed: bool
    detail: str = ""


class SelfTestResult(BaseModel):
    checks: list[SelfTestCheck]
    output_dir: str | None = None

    @property
    def passed(self) -> bool:
        return all(c.passed for c in self.checks)


@contextmanager
def _network_blocked() -> Iterator[None]:
    """Make any socket connection attempt fail, proving the test is offline."""
    original = socket.socket.connect

    def guard(self: socket.socket, *args: Any, **kwargs: Any) -> None:
        raise OSError("network access is disabled during pdfmd test")

    socket.socket.connect = guard  # type: ignore[method-assign,assignment]
    try:
        yield
    finally:
        socket.socket.connect = original  # type: ignore[method-assign]


def sample_pdf_path() -> Path:
    return Path(str(resources.files("pdfmd.resources").joinpath("sample.pdf")))


def run_selftest(*, keep: bool = False, ocr: bool = False) -> SelfTestResult:
    checks: list[SelfTestCheck] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        checks.append(SelfTestCheck(name=name, passed=bool(ok), detail=detail))

    pdf = sample_pdf_path()
    check("Bundled test PDF present", pdf.is_file(), str(pdf.name))
    if not pdf.is_file():
        return SelfTestResult(checks=checks)

    tmp = Path(tempfile.mkdtemp(prefix="pdfmd-selftest-"))
    try:
        layout = OutputLayout.build(tmp / "output")
        source = SourceDocument(name="sample.pdf", relative_path="sample.pdf", local_path=pdf)
        processor = BatchProcessor(
            layout,
            LocalFetcher(),
            BatchOptions(write_manifest=True, conversion=ConversionOptions(ocr=ocr)),
        )
        with _network_blocked():
            summary = processor.run([source])
        check("Pipeline ran without Google Drive or network", True, "sockets blocked during run")
        result = summary.results[0]
        check(
            "Conversion completed",
            result.outcome == OutcomeKind.COMPLETE,
            f"outcome={result.outcome.value}, assessment={result.assessment}",
        )
        conv, rep = result.converted_path, result.report_path
        check("Converted Markdown written", bool(conv and conv.is_file()), str(conv))
        check("Quality report written", bool(rep and rep.is_file()), str(rep))
        if not (conv and conv.is_file() and rep and rep.is_file()):
            return SelfTestResult(checks=checks, output_dir=str(tmp) if keep else None)

        md = conv.read_text(encoding="utf-8")
        report = rep.read_text(encoding="utf-8")
        document_dir = conv.parents[1]
        check(
            "Output stored in per-document converted/ and reports/ folders",
            document_dir.parent == layout.root
            and conv.parent == document_dir / layout.converted.name
            and rep.parent == document_dir / layout.reports.name,
        )
        check(
            "Report paired with converted file",
            rep.name == conv.stem + "_conversion_report.md",
            rep.name,
        )
        missing = [p for p in EXPECTED_PHRASES if p not in md]
        check(
            "Expected text present",
            not missing,
            "missing: " + "; ".join(missing) if missing else "4/4 phrases",
        )
        headings = re.findall(r"^#{1,6}\s+(.+)$", md, re.M)
        missing_h = [h for h in EXPECTED_HEADINGS if h not in headings]
        check(
            "Heading structure preserved",
            not missing_h,
            f"missing: {missing_h}" if missing_h else f"{len(EXPECTED_HEADINGS)} headings",
        )
        check("Bullet list preserved", bool(re.search(r"^- Local-only output$", md, re.M)))
        check(
            "Numbered list preserved", bool(re.search(r"^1\. Download the source PDF$", md, re.M))
        )
        check("Table preserved", bool(re.search(r"^\|\s*Region\s*\|\s*Q1\s*\|", md, re.M)))
        missing_l = [u for u in EXPECTED_LINKS if f"]({u})" not in md]
        check("Links preserved", not missing_l, f"missing: {missing_l}" if missing_l else "2 links")
        missing_s = [s for s in REPORT_SECTIONS if s not in report]
        check(
            "Report structure valid",
            not missing_s,
            f"missing: {missing_s}" if missing_s else "5 sections",
        )
        findings = re.findall(r"^### (Q\d{3}) ", report, re.M)
        recs = report.count("**Recommended action:**")
        check(
            "Every finding has a recommendation",
            recs == len(findings),
            f"{len(findings)} findings, {recs} recommendations",
        )
        check(
            "Final assessment stated",
            bool(re.search(r"\*\*Final assessment: (Passed|Passed with warnings)\*\*", report)),
        )
        # Local output handling: second run must not overwrite without --overwrite.
        before = conv.stat().st_mtime_ns
        again = BatchProcessor(layout, LocalFetcher(), BatchOptions(write_manifest=False)).run(
            [source]
        )
        check(
            "Existing output protected without --overwrite",
            again.results[0].outcome == OutcomeKind.SKIPPED and conv.stat().st_mtime_ns == before,
        )
        stray = [p.name for p in layout.root.rglob("*") if p.name.startswith(".pdfmd-")]
        check("No temporary files left behind", not stray, ", ".join(stray))
        return SelfTestResult(checks=checks, output_dir=str(tmp) if keep else None)
    finally:
        if not keep:
            shutil.rmtree(tmp, ignore_errors=True)
