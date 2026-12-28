"""Output filename conventions and deterministic collision handling.

``Annual Report.pdf`` -> ``Annual_Report/converted/Annual_Report.md`` and
``Annual_Report/reports/Annual_Report_conversion_report.md``.

When two sources in the same batch normalise to the same stem (compared
case-insensitively, because Windows and macOS filesystems usually are), every
member of the collision group gets a 6-character suffix derived from its
stable source identifier (Drive file ID or absolute local path), e.g.
``Annual_Report_a1b2c3``. The suffix does not depend on processing order.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

from pdfmd.utils.text import replace_surrogates

REPORT_SUFFIX = "_conversion_report"
# The stem appears twice in every output path (folder and file name), so it is kept
# short enough for the 260-character path limit on Windows. The byte limit keeps
# "<stem>_<hash>_conversion_report.md" below the 255-byte file name limit on Linux.
MAX_STEM_LENGTH = 80
MAX_STEM_BYTES = 200
_WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}  # fmt: skip
_INVALID = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_SEPARATORS = re.compile(r"[\s_]+")


def sanitize_stem(name: str) -> str:
    """Turn an arbitrary source filename into a safe, portable file stem."""
    stem = name
    if stem.lower().endswith(".pdf"):
        stem = stem[:-4]
    stem = unicodedata.normalize("NFC", replace_surrogates(stem))
    stem = _INVALID.sub("_", stem)
    stem = stem.replace("..", "_")
    stem = _SEPARATORS.sub("_", stem).strip(" ._-")
    if not stem:
        stem = "document"
    if stem.split(".")[0].upper() in _WINDOWS_RESERVED:
        stem = f"_{stem}"
    if len(stem) > MAX_STEM_LENGTH or len(stem.encode("utf-8")) > MAX_STEM_BYTES:
        stem = stem[:MAX_STEM_LENGTH].encode("utf-8")[:MAX_STEM_BYTES].decode("utf-8", "ignore")
        stem = stem.rstrip(" ._-")
    return stem


def short_hash(source_id: str, length: int = 6) -> str:
    return hashlib.sha256(source_id.encode("utf-8")).hexdigest()[:length]


def disambiguated_stem(stem: str, source_id: str) -> str:
    return f"{stem}_{short_hash(source_id)}"


def converted_filename(stem: str) -> str:
    return f"{stem}.md"


def report_filename(stem: str) -> str:
    return f"{stem}{REPORT_SUFFIX}.md"


@dataclass(frozen=True)
class NamedSource:
    source_id: str
    name: str


def assign_stems(sources: Iterable[NamedSource]) -> dict[str, str]:
    """Map each ``source_id`` to a unique output stem for the batch."""
    items = list(sources)
    groups: dict[str, list[NamedSource]] = defaultdict(list)
    for item in items:
        groups[sanitize_stem(item.name).casefold()].append(item)

    result: dict[str, str] = {}
    for members in groups.values():
        unique_ids = {m.source_id for m in members}
        for member in members:
            stem = sanitize_stem(member.name)
            result[member.source_id] = (
                disambiguated_stem(stem, member.source_id) if len(unique_ids) > 1 else stem
            )
    return result
