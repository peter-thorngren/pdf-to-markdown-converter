"""Quality analyzer: runs all detectors and classifies the result."""

from __future__ import annotations

from pdfmd.models import Assessment, Issue, Severity
from pdfmd.quality.detectors import (
    PAGE_DETECTORS,
    DetectionContext,
    detect_heading_hierarchy,
    detect_ocr_language,
)
from pdfmd.utils.errors import QualityCheckError
from pdfmd.utils.logging import get_logger

log = get_logger("quality")

_SEVERITY_ORDER = {Severity.CRITICAL: 0, Severity.WARNING: 1, Severity.INFO: 2}


def analyze(ctx: DetectionContext) -> list[Issue]:
    """Run every detector on every page.

    A crashing detector raises :class:`QualityCheckError`, which the batch
    reports as a quality-check failure (distinct from conversion failure)."""
    issues: list[Issue] = []
    for number in sorted(ctx.pages):
        for detector in PAGE_DETECTORS:
            try:
                issues.extend(detector(ctx, number))
            except Exception as exc:
                log.warning("Detector %s failed on page %d: %s", detector.__name__, number, exc)
                raise QualityCheckError(
                    f"{detector.__name__} failed on page {number}: {exc}"
                ) from exc
    issues.extend(detect_heading_hierarchy(ctx))
    issues.extend(detect_ocr_language(ctx))
    return number_issues(issues)


def number_issues(issues: list[Issue]) -> list[Issue]:
    ordered = sorted(
        issues, key=lambda i: (i.page if i.page is not None else 0, _SEVERITY_ORDER[i.severity])
    )
    for index, issue in enumerate(ordered, start=1):
        issue.id = f"Q{index:03d}"
    return ordered


def classify(issues: list[Issue]) -> Assessment:
    """A completed extraction is never automatically 'accurate': any warning
    downgrades the result and any critical finding fails it."""
    if any(i.severity == Severity.CRITICAL for i in issues):
        return Assessment.FAILED_QUALITY
    if any(i.severity == Severity.WARNING for i in issues):
        return Assessment.PASSED_WITH_WARNINGS
    return Assessment.PASSED
