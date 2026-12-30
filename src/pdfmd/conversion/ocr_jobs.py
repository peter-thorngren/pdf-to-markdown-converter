"""Runs OCR for a document: which pages and figures, in which language, in parallel.

Rendering happens here in the calling thread because PyMuPDF is not thread-safe.
Only the Tesseract processes run side by side, and only a few rendered images are
kept in memory at a time.
"""

from __future__ import annotations

import os
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from pdfmd.conversion.extractor import ExaminationResult
from pdfmd.conversion.ocr import (
    FIGURE_DPI,
    Box,
    OcrImage,
    OcrResult,
    choose_language,
    installed_languages,
    probe_language,
    recognise_figure,
    recognise_page,
    render,
)
from pdfmd.utils.logging import get_logger
from pdfmd.utils.text import words

log = get_logger("ocr")

MAX_WORKERS = 4


@dataclass
class DocumentOcr:
    """Everything OCR found in one document."""

    language: str | None = None
    missing_languages: tuple[str, ...] = ()
    pages: dict[int, OcrResult] = field(default_factory=dict)
    figures: dict[tuple[int, int], OcrResult] = field(default_factory=dict)
    errors: dict[int, str] = field(default_factory=dict)


def _in_parallel[K, T](
    tasks: Iterable[tuple[K, Callable[[], T]]], workers: int
) -> Iterator[tuple[K, T | Exception]]:
    """Run tasks in threads, taking the next one only when there is room for it."""

    def finish(key: K, future: Future[T]) -> tuple[K, T | Exception]:
        try:
            return key, future.result()
        except Exception as exc:
            return key, exc

    waiting: deque[tuple[K, Future[T]]] = deque()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for key, task in tasks:
            waiting.append((key, pool.submit(task)))
            if len(waiting) >= workers * 2:
                yield finish(*waiting.popleft())
        while waiting:
            yield finish(*waiting.popleft())


def run_ocr(
    doc: Any,
    exam: ExaminationResult,
    *,
    pages: Sequence[int],
    figures: dict[int, list[Box]],
    language: str,
    dpi: int,
) -> DocumentOcr:
    """Read whole ``pages`` and the ``figures`` on the other pages."""
    result = DocumentOcr()
    figure_jobs = [
        (n, i, box)
        for n, boxes in sorted(figures.items())
        # The engine works on the unrotated page, where the text would be sideways.
        if n not in pages and not exam.analyses[n - 1].rotation
        for i, box in enumerate(boxes)
    ]
    if not pages and not figure_jobs:
        return result

    def page_image(number: int) -> OcrImage:
        page = doc[number - 1]
        # PyMuPDF4LLM resets the rotation in memory; the scan must be read upright.
        page.set_rotation(exam.analyses[number - 1].rotation)
        return render(page, dpi=dpi)

    installed = installed_languages()
    native = " ".join(a.native_text for a in exam.analyses if a.number not in pages)
    choice = choose_language(
        language, sample=native, pdf_language=exam.language, installed=installed
    )
    code = choice.code
    if not code:
        code = probe_language(page_image(pages[0]), installed) if pages else "eng"
    result.language, result.missing_languages = code, choice.missing
    if choice.missing:
        log.warning(
            "Tesseract language data not installed: %s; using %s", ", ".join(choice.missing), code
        )
    log.info("OCR of %d page(s) and %d figure(s) in %s", len(pages), len(figure_jobs), code)
    vocabulary = set(words(native))

    def tasks() -> Iterator[tuple[tuple[int, int | None], Callable[[], OcrResult]]]:
        for n in pages:
            image = page_image(n)
            yield (n, None), partial(recognise_page, image, language=code)
        for n, i, box in figure_jobs:
            figure = render(doc[n - 1], dpi=FIGURE_DPI, clip=box)
            known = [Box(*w[:4]) for w in exam.page_texts[n].words]
            yield (
                (n, i),
                partial(
                    recognise_figure, figure, language=code, native=known, vocabulary=vocabulary
                ),
            )

    for (n, index), outcome in _in_parallel(tasks(), min(MAX_WORKERS, os.cpu_count() or 1)):
        if isinstance(outcome, Exception):
            result.errors[n] = f"OCR failed: {type(outcome).__name__}: {outcome}"
        elif index is None:
            result.pages[n] = outcome
        elif outcome.word_count:
            result.figures[n, index] = outcome
    return result
