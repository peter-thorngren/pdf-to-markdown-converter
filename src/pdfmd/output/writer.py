"""Safe, paired, atomic local output writing.

The converted Markdown file and its quality report are treated as a unit:

* Existing outputs are never replaced unless ``overwrite`` is set.
* Files owned by a *different* source (detected through the
  ``pdfmd_source_key`` front-matter field) are never replaced; a
  disambiguated filename is used instead.
* Both files are first written to temporary files in the destination
  directory, fsynced, then moved into place with ``os.replace``. If any
  step fails, previous files are restored so the pair stays consistent.

Nothing in this module talks to the network.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from pdfmd.output.directories import OutputLayout, check_free_space, check_writable, ensure_within
from pdfmd.output.naming import converted_filename, disambiguated_stem, report_filename
from pdfmd.utils.errors import OutputPermissionError, OutputWriteError, UnsafePathError
from pdfmd.utils.logging import get_logger
from pdfmd.utils.text import replace_surrogates

log = get_logger("output")

SOURCE_KEY_FIELD = "pdfmd_source_key"
_KEY_RE = re.compile(rf"^{SOURCE_KEY_FIELD}:\s*\"?([0-9a-f]+)\"?\s*$", re.M)
TEMP_PREFIX = ".pdfmd-tmp-"
BACKUP_PREFIX = ".pdfmd-bak-"


def source_key(source_id: str) -> str:
    """Non-reversible key identifying the source (avoids leaking local paths)."""
    return hashlib.sha256(source_id.encode("utf-8")).hexdigest()[:16]


def read_source_key(path: Path) -> str | None:
    """Return the ``pdfmd_source_key`` recorded in a file's front matter."""
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            head = fh.read(4096)
    except OSError:
        return None
    if not head.startswith("---"):
        return None
    match = _KEY_RE.search(head)
    return match.group(1) if match else None


@dataclass
class PairPlan:
    stem: str
    converted_path: Path
    report_path: Path
    action: str  # "write" or "skip"
    reason: str | None = None
    replaces_existing: bool = False
    notes: list[str] = field(default_factory=list)


def _paths(layout: OutputLayout, stem: str) -> tuple[Path, Path]:
    document_dir = ensure_within(layout.root, layout.root / stem)
    converted_dir = document_dir / layout.converted.name
    reports_dir = document_dir / layout.reports.name
    converted = ensure_within(document_dir, converted_dir / converted_filename(stem))
    report = ensure_within(document_dir, reports_dir / report_filename(stem))
    return converted, report


def plan_pair(
    layout: OutputLayout,
    stem: str,
    source_id: str,
    *,
    overwrite: bool,
    _attempt: int = 0,
) -> PairPlan:
    """Decide where (and whether) to write the output pair for one source."""
    if Path(stem).name != stem or stem in {"", ".", ".."}:
        raise UnsafePathError(f"Invalid output stem: {stem!r}")
    converted, report = _paths(layout, stem)
    key = source_key(source_id)
    existing = [p for p in (converted, report) if p.exists()]
    if not existing:
        return PairPlan(stem, converted, report, "write")

    owners = {read_source_key(p) for p in existing}
    if owners != {key}:
        # At least one file belongs to another source (or was not written by pdfmd).
        if _attempt == 0:
            alt = disambiguated_stem(stem, source_id)
            plan = plan_pair(layout, alt, source_id, overwrite=overwrite, _attempt=1)
            plan.notes.append(
                f"'{converted.name}' already exists for a different source; "
                f"using '{alt}' to avoid overwriting it."
            )
            return plan
        raise OutputWriteError(
            f"Cannot find a safe output name for {stem!r}: files exist for a different source"
        )

    if overwrite:
        return PairPlan(stem, converted, report, "write", replaces_existing=True)
    if len(existing) == 2:
        reason = "output already exists (use --overwrite to replace both files)"
    else:
        reason = (
            f"incomplete previous output ({existing[0].name} only); "
            "use --overwrite to regenerate both files"
        )
    return PairPlan(stem, converted, report, "skip", reason=reason)


def _write_temp(directory: Path, content: str) -> Path:
    fd, name = tempfile.mkstemp(prefix=TEMP_PREFIX, suffix=".md", dir=directory)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise
    return tmp


def prepare_pair(plan: PairPlan) -> None:
    """Create and verify the per-document destination folders."""
    for directory in {plan.converted_path.parent, plan.report_path.parent}:
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except PermissionError as exc:
            raise OutputPermissionError(
                f"Cannot create output directory {directory}: {exc}"
            ) from exc
        except OSError as exc:
            raise OutputWriteError(f"Cannot create output directory {directory}: {exc}") from exc
        check_writable(directory)


def write_pair(
    plan: PairPlan, converted_md: str | None, report_md: str
) -> tuple[Path | None, Path]:
    """Atomically write the output pair described by ``plan``.

    ``converted_md`` is ``None`` when processing failed: only the report is
    written and any stale converted file from the same source is removed so it
    cannot be mistaken for a current, successful conversion.
    """
    if plan.action != "write":
        raise OutputWriteError(f"Plan for {plan.stem} is not writable: {plan.reason}")

    report_md = replace_surrogates(report_md)
    if converted_md is not None:
        converted_md = replace_surrogates(converted_md)
    targets: list[tuple[Path, str]] = [(plan.report_path, report_md)]
    if converted_md is not None:
        targets.insert(0, (plan.converted_path, converted_md))

    prepare_pair(plan)
    needed = sum(len(c.encode("utf-8")) for _, c in targets) * 2
    for directory in {p.parent for p, _ in targets}:
        check_free_space(directory, needed)

    temps: list[tuple[Path, Path]] = []
    backups: list[tuple[Path, Path]] = []
    placed: list[Path] = []
    try:
        for target, content in targets:
            temps.append((_write_temp(target.parent, content), target))
        # Stale converted file (same source) when this run produced none.
        stale = (
            plan.converted_path if converted_md is None and plan.converted_path.exists() else None
        )
        for target in [t for _, t in temps] + ([stale] if stale else []):
            if target.exists():
                fd, bname = tempfile.mkstemp(prefix=BACKUP_PREFIX, dir=target.parent)
                os.close(fd)
                backup = Path(bname)
                os.replace(target, backup)
                backups.append((backup, target))
        for tmp, target in temps:
            os.replace(tmp, target)
            placed.append(target)
    except PermissionError as exc:
        _rollback(temps, backups, placed)
        raise OutputPermissionError(f"Permission denied writing output: {exc}") from exc
    except OSError as exc:
        _rollback(temps, backups, placed)
        raise OutputWriteError(f"Failed to write output for {plan.stem}: {exc}") from exc

    for backup, _ in backups:
        with contextlib.suppress(OSError):
            backup.unlink()
    return (plan.converted_path if converted_md is not None else None), plan.report_path


def _rollback(
    temps: list[tuple[Path, Path]], backups: list[tuple[Path, Path]], placed: list[Path]
) -> None:
    for target in placed:
        with contextlib.suppress(OSError):
            target.unlink()
    for tmp, _ in temps:
        with contextlib.suppress(OSError):
            tmp.unlink()
    for backup, target in backups:
        with contextlib.suppress(OSError):
            os.replace(backup, target)
    log.error("Output write failed; previous files were restored")


def cleanup_stray_temp_files(layout: OutputLayout) -> int:
    """Remove temp/backup files left behind by a crashed earlier run."""
    removed = 0
    if not layout.root.is_dir():
        return removed
    for path in layout.root.rglob(f"{TEMP_PREFIX}*"):
        if path.is_file():
            with contextlib.suppress(OSError):
                path.unlink()
                removed += 1
    return removed
