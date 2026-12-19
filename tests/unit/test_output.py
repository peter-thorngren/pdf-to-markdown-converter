from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from pdfmd.output import directories, writer
from pdfmd.output.directories import OutputLayout, check_free_space, ensure_within
from pdfmd.output.writer import (
    cleanup_stray_temp_files,
    plan_pair,
    read_source_key,
    source_key,
    write_pair,
)
from pdfmd.utils.errors import (
    InsufficientDiskSpaceError,
    OutputPermissionError,
    OutputWriteError,
    UnsafePathError,
)


def doc(key_source: str, body: str = "body") -> str:
    return f"---\npdfmd_source_key: {source_key(key_source)}\n---\n{body}\n"


@pytest.fixture
def layout(tmp_path: Path) -> OutputLayout:
    lay = OutputLayout.build(tmp_path / "output")
    lay.ensure()
    return lay


def test_layout_creates_directories(tmp_path: Path) -> None:
    lay = OutputLayout.build(tmp_path / "a" / "b", converted="md", reports="qa")
    lay.ensure(manifests=True, logs=True)
    for d in (lay.root, lay.manifests, lay.logs):
        assert d.is_dir()
    assert lay.converted.name == "md"
    assert lay.reports.name == "qa"


def test_layout_rejects_file_in_place_of_directory(tmp_path: Path) -> None:
    (tmp_path / "output").write_text("x", encoding="utf-8")
    with pytest.raises(OutputPermissionError):
        OutputLayout.build(tmp_path / "output").ensure()


def test_layout_permission_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def deny(self: Path, *a: object, **k: object) -> None:
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "mkdir", deny)
    with pytest.raises(OutputPermissionError):
        OutputLayout.build(tmp_path / "new").ensure()


def test_check_writable_detects_unwritable(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(directories.os, "access", lambda *a: False)
    with pytest.raises(OutputPermissionError):
        directories.check_writable(tmp_path)


def test_check_writable_probe_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*a: object, **k: object) -> None:
        raise OSError("read-only file system")

    monkeypatch.setattr(directories.tempfile, "mkstemp", boom)
    with pytest.raises(OutputPermissionError):
        directories.check_writable(tmp_path)


def test_ensure_within_blocks_traversal(tmp_path: Path) -> None:
    assert ensure_within(tmp_path, tmp_path / "a.md") == (tmp_path / "a.md").resolve()
    with pytest.raises(UnsafePathError):
        ensure_within(tmp_path / "sub", tmp_path / "sub" / ".." / "escape.md")


def test_check_free_space(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    check_free_space(tmp_path, 10)
    usage = shutil.disk_usage(tmp_path)._replace(free=1000)
    monkeypatch.setattr(directories.shutil, "disk_usage", lambda p: usage)
    with pytest.raises(InsufficientDiskSpaceError):
        check_free_space(tmp_path, 10)

    def fail(p: object) -> None:
        raise OSError

    monkeypatch.setattr(directories.shutil, "disk_usage", fail)
    check_free_space(tmp_path, 10**15)  # undeterminable -> no error


def test_plan_and_write_new_pair(layout: OutputLayout) -> None:
    plan = plan_pair(layout, "Doc", "src", overwrite=False)
    assert plan.action == "write"
    conv, rep = write_pair(plan, doc("src", "converted"), doc("src", "report"))
    assert conv == layout.root / "Doc" / "converted" / "Doc.md"
    assert rep == layout.root / "Doc" / "reports" / "Doc_conversion_report.md"
    assert read_source_key(conv) == source_key("src")
    assert not [p for p in layout.root.rglob("*") if p.name.startswith(".pdfmd")]


def test_existing_same_source_skipped_without_overwrite(layout: OutputLayout) -> None:
    write_pair(plan_pair(layout, "Doc", "src", overwrite=False), doc("src"), doc("src"))
    plan = plan_pair(layout, "Doc", "src", overwrite=False)
    assert plan.action == "skip" and "--overwrite" in (plan.reason or "")
    with pytest.raises(OutputWriteError):
        write_pair(plan, "x", "y")


def test_overwrite_replaces_both(layout: OutputLayout) -> None:
    write_pair(
        plan_pair(layout, "Doc", "src", overwrite=False), doc("src", "old"), doc("src", "old")
    )
    plan = plan_pair(layout, "Doc", "src", overwrite=True)
    assert plan.action == "write" and plan.replaces_existing
    conv, rep = write_pair(plan, doc("src", "new"), doc("src", "newrep"))
    assert conv is not None and "new" in conv.read_text(encoding="utf-8")
    assert "newrep" in rep.read_text(encoding="utf-8")


def test_incomplete_previous_output_is_reported(layout: OutputLayout) -> None:
    converted = layout.root / "Doc" / "converted" / "Doc.md"
    converted.parent.mkdir(parents=True)
    converted.write_text(doc("src"), encoding="utf-8")
    plan = plan_pair(layout, "Doc", "src", overwrite=False)
    assert plan.action == "skip" and "incomplete" in (plan.reason or "")


def test_foreign_file_triggers_disambiguation(layout: OutputLayout) -> None:
    foreign = layout.root / "Doc" / "converted" / "Doc.md"
    foreign.parent.mkdir(parents=True)
    foreign.write_text("my own notes, not from pdfmd", encoding="utf-8")
    plan = plan_pair(layout, "Doc", "src", overwrite=True)
    assert plan.stem.startswith("Doc_") and plan.action == "write"
    assert plan.notes
    assert foreign.read_text(encoding="utf-8") == "my own notes, not from pdfmd"


def test_foreign_files_on_both_names_raise(layout: OutputLayout) -> None:
    from pdfmd.output.naming import disambiguated_stem

    converted_dir = layout.root / "Doc" / "converted"
    alternate_dir = layout.root / disambiguated_stem("Doc", "src") / "converted"
    converted_dir.mkdir(parents=True)
    alternate_dir.mkdir(parents=True)
    (converted_dir / "Doc.md").write_text(doc("other"), encoding="utf-8")
    (alternate_dir / f"{disambiguated_stem('Doc', 'src')}.md").write_text(
        doc("other2"), encoding="utf-8"
    )
    with pytest.raises(OutputWriteError):
        plan_pair(layout, "Doc", "src", overwrite=True)


def test_invalid_stem_rejected(layout: OutputLayout) -> None:
    for stem in ("..", "", "a/b"):
        with pytest.raises(UnsafePathError):
            plan_pair(layout, stem, "src", overwrite=False)


def test_failure_report_removes_stale_converted(layout: OutputLayout) -> None:
    plan = plan_pair(layout, "Doc", "src", overwrite=False)
    write_pair(plan, doc("src"), doc("src"))
    plan = plan_pair(layout, "Doc", "src", overwrite=True)
    conv, rep = write_pair(plan, None, doc("src", "failure"))
    assert conv is None
    assert not plan.converted_path.exists()
    assert "failure" in rep.read_text(encoding="utf-8")


def test_write_failure_rolls_back(layout: OutputLayout, monkeypatch: pytest.MonkeyPatch) -> None:
    write_pair(
        plan_pair(layout, "Doc", "src", overwrite=False), doc("src", "OLD"), doc("src", "OLDREP")
    )
    plan = plan_pair(layout, "Doc", "src", overwrite=True)
    real_replace = os.replace
    calls = {"n": 0}

    def flaky(src: str | Path, dst: str | Path) -> None:
        # Let backups and the first placement succeed, fail on the report placement.
        if Path(src).name.startswith(writer.TEMP_PREFIX):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("disk error")
        real_replace(src, dst)

    monkeypatch.setattr(writer.os, "replace", flaky)
    with pytest.raises(OutputWriteError):
        write_pair(plan, doc("src", "NEW"), doc("src", "NEWREP"))
    monkeypatch.setattr(writer.os, "replace", real_replace)
    assert "OLD" in plan.converted_path.read_text(encoding="utf-8")
    assert "OLDREP" in plan.report_path.read_text(encoding="utf-8")
    leftovers = [p.name for p in layout.root.rglob("*") if p.name.startswith(".pdfmd")]
    assert leftovers == []


def test_permission_error_during_write(
    layout: OutputLayout, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = plan_pair(layout, "Doc", "src", overwrite=False)

    def deny(*a: object, **k: object) -> None:
        raise PermissionError("denied")

    monkeypatch.setattr(writer.tempfile, "mkstemp", deny)
    with pytest.raises(OutputPermissionError):
        write_pair(plan, "a", "b")
    assert not plan.converted_path.exists()


def test_insufficient_disk_space_prevents_partial_write(
    layout: OutputLayout, monkeypatch: pytest.MonkeyPatch
) -> None:
    usage = shutil.disk_usage(layout.root)._replace(free=10)
    monkeypatch.setattr(directories.shutil, "disk_usage", lambda p: usage)
    with pytest.raises(InsufficientDiskSpaceError):
        write_pair(plan_pair(layout, "Doc", "src", overwrite=False), "a", "b")
    assert not list(layout.root.rglob("*.md"))


def test_read_source_key_edge_cases(tmp_path: Path) -> None:
    assert read_source_key(tmp_path / "missing.md") is None
    plain = tmp_path / "plain.md"
    plain.write_text("no front matter", encoding="utf-8")
    assert read_source_key(plain) is None


def test_cleanup_stray_temp_files(layout: OutputLayout) -> None:
    converted = layout.root / "Doc" / "converted"
    reports = layout.root / "Doc" / "reports"
    converted.mkdir(parents=True)
    reports.mkdir(parents=True)
    (converted / f"{writer.TEMP_PREFIX}x.md").write_text("tmp", encoding="utf-8")
    (reports / "keep.md").write_text("keep", encoding="utf-8")
    assert cleanup_stray_temp_files(layout) == 1
    assert (reports / "keep.md").exists()


def test_windows_style_paths_are_portable(tmp_path: Path) -> None:
    from pathlib import PureWindowsPath

    from pdfmd.output.naming import sanitize_stem

    win = PureWindowsPath(r"C:\Users\me\Docs\Q1 Report.pdf")
    assert sanitize_stem(win.name) == "Q1_Report"
    assert sanitize_stem(r"C:\evil\..\name.pdf") == "C_evil_name"
