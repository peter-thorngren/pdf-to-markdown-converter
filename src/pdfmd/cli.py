"""Command-line interface (``pdfmd``).

Exit codes:
    0  success (all documents converted, possibly with warnings, or skipped)
    1  one or more documents failed, were only partially converted, or failed to upload
       (also: ``pdfmd test``/``pdfmd health`` found a failure)
    2  usage or configuration error
    3  Google Drive authentication error
    4  Google Drive access error (folder not found, permissions, network)
    5  local output error (directory not writable, disk full)
    130 interrupted by the user
"""

from __future__ import annotations

import io
import json
import sys
import time
from collections.abc import Sequence
from contextlib import nullcontext
from pathlib import Path
from typing import Annotated, Any, NoReturn

import typer
from rich.console import Console
from rich.markup import escape
from rich.progress import (
    BarColumn,
    MofNCompleteColumn,
    Progress,
    SpinnerColumn,
    TextColumn,
    TimeElapsedColumn,
)
from rich.table import Table

from pdfmd import __version__
from pdfmd.config import Settings, load_settings
from pdfmd.conversion.engine import ConversionOptions
from pdfmd.conversion.extractor import require_primary_engine
from pdfmd.conversion.ocr import configure as configure_ocr
from pdfmd.models import BatchSummary, DocumentResult, OutcomeKind, SourceDocument
from pdfmd.output.directories import OutputLayout
from pdfmd.pipeline import (
    BatchOptions,
    BatchProcessor,
    Fetcher,
    LocalFetcher,
    Uploader,
    exit_code_for,
    summary_to_dict,
)
from pdfmd.utils.errors import (
    AuthenticationError,
    ConfigurationError,
    DriveError,
    OutputError,
    OutputPermissionError,
    PdfmdError,
)
from pdfmd.utils.logging import configure_logging

EXIT_OK, EXIT_DOCS_FAILED, EXIT_USAGE, EXIT_AUTH, EXIT_DRIVE, EXIT_OUTPUT = 0, 1, 2, 3, 4, 5

app = typer.Typer(
    name="pdfmd",
    help="PDF to Markdown Converter. Google Drive access is read/write; all output is written locally.",
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,
)
auth_app = typer.Typer(help="Google Drive authentication (read/write scope).", no_args_is_help=True)
config_app = typer.Typer(help="Configuration commands.", no_args_is_help=True)
app.add_typer(auth_app, name="auth")
app.add_typer(config_app, name="config")

console = Console()
err_console = Console(stderr=True)


class State:
    config_file: Path | None = None


state = State()

# ---- shared options ------------------------------------------------------------
OutputOpt = Annotated[
    Path | None, typer.Option("--output", "-o", help="Local output directory (default ./output).")
]
OverwriteOpt = Annotated[
    bool | None, typer.Option("--overwrite/--no-overwrite", help="Replace existing output files.")
]
OcrOpt = Annotated[
    bool | None,
    typer.Option("--ocr/--no-ocr", help="Read scanned pages and text in figures with local OCR."),
]
OcrLangOpt = Annotated[
    str | None,
    typer.Option(
        "--ocr-language", help="Tesseract language(s), e.g. swe or swe+eng (default: auto)."
    ),
]
RecursiveOpt = Annotated[
    bool | None, typer.Option("--recursive/--no-recursive", "-r", help="Include subfolders.")
]
DryRunOpt = Annotated[
    bool, typer.Option("--dry-run", help="List files and planned output paths; write nothing.")
]
VerboseOpt = Annotated[bool, typer.Option("--verbose", "-v", help="Verbose (DEBUG) logging.")]
JsonOpt = Annotated[bool, typer.Option("--json", help="Machine-readable JSON output on stdout.")]


def _settings(verbose: bool = False, **overrides: Any) -> Settings:
    settings = load_settings(state.config_file, **overrides)
    level = "DEBUG" if verbose else settings.log_level
    log_file = None
    if settings.write_log_file:
        log_file = (
            OutputLayout.build(settings.output_dir, logs=settings.logs_subdir).logs / "pdfmd.log"
        )
    try:
        configure_logging(level, console=err_console, log_file=log_file)
    except OSError as exc:
        raise OutputPermissionError(f"Cannot write log file {log_file}: {exc}") from exc
    return settings


def _fail(message: str, code: int, as_json: bool = False) -> NoReturn:
    if as_json:
        _print_json(json.dumps({"error": message, "exit_code": code}))
    else:
        err_console.print(f"[bold red]Error:[/] {escape(message)}")
    raise typer.Exit(code)


def _exit_code_for_error(exc: PdfmdError) -> int:
    if isinstance(exc, AuthenticationError):
        return EXIT_AUTH
    if isinstance(exc, DriveError):
        return EXIT_DRIVE
    if isinstance(exc, ConfigurationError):
        return EXIT_USAGE
    if isinstance(exc, OutputError):
        return EXIT_OUTPUT
    return EXIT_DOCS_FAILED


def version_callback(value: bool) -> None:
    if value:
        console.print(f"pdfmd {__version__}")
        raise typer.Exit()


@app.callback()
def main_callback(
    config: Annotated[
        Path | None, typer.Option("--config", help="Path to a pdfmd TOML config file.")
    ] = None,
    _version: Annotated[
        bool,
        typer.Option(
            "--version", callback=version_callback, is_eager=True, help="Show version and exit."
        ),
    ] = False,
) -> None:
    """PDF to Markdown Converter."""
    state.config_file = config


@app.command()
def version(json_out: JsonOpt = False) -> None:
    """Display version information."""
    import platform

    import pymupdf
    import pymupdf4llm

    info = {
        "pdfmd": __version__,
        "python": platform.python_version(),
        "pymupdf": pymupdf.__version__,
        "pymupdf4llm": pymupdf4llm.__version__,
    }
    if json_out:
        _print_json(json.dumps(info))
    else:
        console.print(
            f"pdfmd {__version__} (Python {info['python']}, PyMuPDF {info['pymupdf']}, "
            f"PyMuPDF4LLM {info['pymupdf4llm']})"
        )


# ---- conversion ------------------------------------------------------------------


def _run_batch(
    settings: Settings,
    sources: Sequence[SourceDocument],
    fetcher: Fetcher,
    *,
    dry_run: bool,
    json_out: bool,
    uploader: Uploader | None = None,
) -> BatchSummary:
    layout = OutputLayout.build(
        settings.output_dir,
        settings.converted_subdir,
        settings.reports_subdir,
        settings.manifests_subdir,
        settings.logs_subdir,
    )
    configure_ocr(settings.tesseract_cmd)
    if not dry_run:
        require_primary_engine()
    options = BatchOptions(
        overwrite=settings.overwrite,
        dry_run=dry_run,
        write_manifest=settings.write_manifest,
        conversion=ConversionOptions(
            ocr=settings.ocr,
            ocr_language=settings.ocr_language,
            ocr_dpi=settings.ocr_dpi,
            include_headers_footers=settings.include_headers_footers,
            page_markers=settings.page_markers,
        ),
    )
    if not json_out:
        console.print(f"[bold]Files discovered:[/] {len(sources)}")
        console.print(f"[bold]Local output directory:[/] {escape(str(layout.root))}")
        if uploader is not None:
            console.print(
                f"[bold]Drive upload:[/] into the '{escape(settings.drive_output_folder)}' "
                "subfolder next to each PDF"
            )
        if dry_run:
            console.print("[yellow]Dry run: nothing will be downloaded or written.[/]")
    started = time.monotonic()
    if json_out or not sources:
        summary = BatchProcessor(layout, fetcher, options, uploader=uploader).run(sources)
    else:
        with Progress(
            SpinnerColumn(),
            TextColumn("{task.description}"),
            BarColumn(),
            MofNCompleteColumn(),
            TimeElapsedColumn(),
            console=console,
        ) as progress:
            task = progress.add_task("Starting", total=len(sources))
            counters = {"done": 0, "failed": 0, "warnings": 0}

            def on_progress(
                event: str, source: SourceDocument | None, result: DocumentResult | None
            ) -> None:
                if event == "start" and source is not None:
                    progress.update(
                        task,
                        description=f"Converting [cyan]{escape(source.relative_path or source.name)}[/]",
                    )
                elif event == "done" and result is not None:
                    counters["done"] += 1
                    counters["failed"] += result.outcome == OutcomeKind.FAILED
                    counters["warnings"] += result.warnings
                    progress.console.print(_result_line(result))
                    progress.update(
                        task,
                        advance=1,
                        description=(
                            f"completed {counters['done']} · failed {counters['failed']} · "
                            f"warnings {counters['warnings']}"
                        ),
                    )

            summary = BatchProcessor(
                layout, fetcher, options, progress=on_progress, uploader=uploader
            ).run(sources)
    elapsed = time.monotonic() - started
    if json_out:
        data = summary_to_dict(summary)
        data["elapsed_seconds"] = round(elapsed, 2)
        _print_json(json.dumps(data, default=str))
    else:
        _print_summary(summary, elapsed)
    return summary


_ICONS = {
    OutcomeKind.COMPLETE: "[green]✓[/]",
    OutcomeKind.PARTIAL: "[yellow]◐[/]",
    OutcomeKind.FAILED: "[red]✗[/]",
    OutcomeKind.SKIPPED: "[dim]–[/]",
}


def _upload_note(r: DocumentResult) -> str:
    if r.upload_error:
        return f" · [red]Drive upload failed: {escape(r.upload_error)}[/]"
    if r.drive_upload_ids:
        return " · uploaded to Drive"
    return ""


def _result_line(r: DocumentResult) -> str:
    return _result_text(r) + _upload_note(r)


def _result_text(r: DocumentResult) -> str:
    name = escape(r.source.relative_path or r.source.name)
    if r.outcome == OutcomeKind.SKIPPED:
        return f"{_ICONS[r.outcome]} {name}: skipped ({escape(r.skipped_reason or '')})"
    if r.outcome == OutcomeKind.FAILED:
        stage = r.failure_stage.value if r.failure_stage else "unknown"
        return f"{_ICONS[r.outcome]} {name}: [red]failed[/] at {stage}: {escape(r.error or '')}"
    return (
        f"{_ICONS[r.outcome]} {name}: {r.assessment.value if r.assessment else ''} "
        f"({r.critical} critical, {r.warnings} warnings, {r.info} info)"
    )


def _print_summary(summary: BatchSummary, elapsed: float) -> None:
    table = Table(title="Conversion summary", show_header=True)
    for col in ("File", "Result", "Issues", "Converted file / reason"):
        table.add_column(col, overflow="fold")
    for r in summary.results:
        if r.outcome == OutcomeKind.SKIPPED:
            detail = (
                f"{r.skipped_reason}: {r.converted_path}"
                if summary.dry_run
                else (r.skipped_reason or "")
            )
        elif r.outcome == OutcomeKind.FAILED:
            detail = f"{r.failure_stage.value if r.failure_stage else ''}: {r.error}"
        else:
            detail = str(r.converted_path)
        result = (
            r.assessment.value
            if r.assessment and r.outcome != OutcomeKind.SKIPPED
            else r.outcome.value
        )
        table.add_row(
            escape(r.source.relative_path or r.source.name),
            f"{_ICONS[r.outcome]} {result}",
            f"{r.critical}C/{r.warnings}W/{r.info}I"
            if r.outcome in (OutcomeKind.COMPLETE, OutcomeKind.PARTIAL)
            else "",
            escape(detail),
        )
    if summary.results:
        console.print(table)
    console.print(
        f"[bold]Discovered[/] {summary.discovered} · [green]complete {summary.completed}[/] · "
        f"[yellow]partial {summary.partial}[/] · [red]failed {summary.failed}[/] · "
        f"skipped {summary.skipped} · warnings {summary.total_warnings} · elapsed {elapsed:.1f}s"
    )
    if summary.uploaded or summary.upload_failed:
        console.print(
            f"[bold]Drive upload:[/] {summary.uploaded} document(s) uploaded"
            + (f" · [red]{summary.upload_failed} failed[/]" if summary.upload_failed else "")
        )
    console.print(f"[bold]Output:[/] {escape(str(summary.output_dir))}")
    if summary.manifest_path:
        console.print(f"[dim]Manifest: {escape(str(summary.manifest_path))}[/]")


def _local_sources(path: Path, recursive: bool) -> list[SourceDocument]:
    path = path.expanduser()
    if path.is_file():
        return [
            SourceDocument(
                name=path.name,
                relative_path=path.name,
                local_path=path.resolve(),
                size_bytes=path.stat().st_size,
            )
        ]
    if path.is_dir():
        pattern = "**/*" if recursive else "*"
        files = sorted(p for p in path.glob(pattern) if p.is_file() and p.suffix.lower() == ".pdf")
        return [
            SourceDocument(
                name=p.name,
                relative_path=p.relative_to(path).as_posix(),
                local_path=p.resolve(),
                size_bytes=p.stat().st_size,
            )
            for p in files
        ]
    raise ConfigurationError(f"Input not found: {path}")


@app.command("convert-file")
def convert_file(
    input_path: Annotated[
        Path, typer.Option("--input", "-i", help="Local PDF file (or a directory of PDFs).")
    ],
    output: OutputOpt = None,
    overwrite: OverwriteOpt = None,
    ocr: OcrOpt = None,
    ocr_language: OcrLangOpt = None,
    recursive: RecursiveOpt = None,
    dry_run: DryRunOpt = False,
    verbose: VerboseOpt = False,
    json_out: JsonOpt = False,
) -> None:
    """Convert a PDF already on this computer. No Google Drive authentication is needed."""
    try:
        settings = _settings(
            verbose,
            write_log_file=False if dry_run else None,
            output_dir=output,
            overwrite=overwrite,
            ocr=ocr,
            ocr_language=ocr_language,
            recursive=recursive,
        )
        sources = _local_sources(input_path, settings.recursive)
        if not sources:
            _fail(f"No PDF files found in {input_path}", EXIT_USAGE, json_out)
        summary = _run_batch(settings, sources, LocalFetcher(), dry_run=dry_run, json_out=json_out)
    except PdfmdError as exc:
        _fail(str(exc), _exit_code_for_error(exc), json_out)
    except KeyboardInterrupt:
        _fail("Interrupted", 130, json_out)
    raise typer.Exit(exit_code_for(summary))


@app.command()
def convert(
    folder: Annotated[str, typer.Option("--folder", "-f", help="Google Drive folder ID or URL.")],
    output: OutputOpt = None,
    recursive: RecursiveOpt = None,
    overwrite: OverwriteOpt = None,
    ocr: OcrOpt = None,
    ocr_language: OcrLangOpt = None,
    keep_pdfs: Annotated[
        bool | None,
        typer.Option(
            "--keep-pdfs/--no-keep-pdfs", help="Retain downloaded PDFs in <output>/downloads."
        ),
    ] = None,
    upload: Annotated[
        bool | None,
        typer.Option(
            "--upload/--no-upload",
            help="Also upload the Markdown files to an output subfolder next to each PDF in Drive.",
        ),
    ] = None,
    dry_run: DryRunOpt = False,
    verbose: VerboseOpt = False,
    json_out: JsonOpt = False,
) -> None:
    """Download PDFs from a Google Drive folder, convert them locally, optionally upload."""
    from pdfmd.drive.auth import load_credentials
    from pdfmd.drive.client import DriveClient, build_service, parse_folder_id
    from pdfmd.drive.downloader import DriveFetcher
    from pdfmd.drive.uploader import DriveUploader

    try:
        settings = _settings(
            verbose,
            write_log_file=False if dry_run else None,
            output_dir=output,
            overwrite=overwrite,
            ocr=ocr,
            ocr_language=ocr_language,
            recursive=recursive,
            retain_downloads=keep_pdfs,
            drive_upload=upload,
        )
        folder_id = parse_folder_id(folder)
        client = DriveClient(
            build_service(load_credentials(settings)), max_retries=settings.max_retries
        )
        if not json_out:
            console.print(
                f"Discovering PDFs in Google Drive folder [cyan]{folder_id}[/] "
                f"({'recursive' if settings.recursive else 'top level only'})…"
            )
        sources = client.list_pdfs(folder_id, recursive=settings.recursive)
        if not sources:
            if json_out:
                _print_json(json.dumps({"discovered": 0, "results": []}))
            else:
                console.print("[yellow]The folder contains no PDF files.[/]")
            raise typer.Exit(EXIT_OK)
        retain = (
            (OutputLayout.build(settings.output_dir).root / "downloads")
            if settings.retain_downloads
            else None
        )
        uploader = (
            DriveUploader(client, folder_name=settings.drive_output_folder)
            if settings.drive_upload
            else None
        )
        drive_fetcher = DriveFetcher(client, temp_root=settings.temp_dir, retain_dir=retain)
        with nullcontext(drive_fetcher) if dry_run else drive_fetcher as fetcher:
            summary = _run_batch(
                settings, sources, fetcher, dry_run=dry_run, json_out=json_out, uploader=uploader
            )
    except PdfmdError as exc:
        _fail(str(exc), _exit_code_for_error(exc), json_out)
    except KeyboardInterrupt:
        _fail("Interrupted; temporary downloads were removed.", 130, json_out)
    raise typer.Exit(exit_code_for(summary))


# ---- diagnostics -------------------------------------------------------------------


@app.command()
def health(
    network: Annotated[
        bool, typer.Option("--network", help="Also test Google Drive connectivity.")
    ] = False,
    verbose: VerboseOpt = False,
    json_out: JsonOpt = False,
) -> None:
    """Display application health information (local checks; network on request)."""
    from pdfmd.health import Status, run_health

    try:
        settings = _settings(verbose)
    except PdfmdError as exc:
        _fail(str(exc), _exit_code_for_error(exc), json_out)
    report = run_health(settings, network=network)
    if json_out:
        _print_json(
            json.dumps(
                {
                    "healthy": report.healthy,
                    "checks": [c.model_dump(mode="json") for c in report.checks],
                }
            )
        )
    else:
        style = {
            Status.OK: "[green]OK[/]",
            Status.WARN: "[yellow]WARN[/]",
            Status.FAIL: "[red]FAIL[/]",
            Status.SKIP: "[dim]SKIP[/]",
        }
        table = Table(title="pdfmd health")
        for col in ("Check", "Status", "Scope", "Detail"):
            table.add_column(col, overflow="fold")
        for c in report.checks:
            table.add_row(c.name, style[c.status], c.scope, escape(c.detail))
        console.print(table)
        console.print("[green]Healthy[/]" if report.healthy else "[red]Unhealthy[/]")
    raise typer.Exit(EXIT_OK if report.healthy else EXIT_DOCS_FAILED)


@app.command()
def capabilities(json_out: JsonOpt = False) -> None:
    """Display implemented and available conversion features."""
    from pdfmd.capabilities import list_capabilities

    try:
        settings = _settings()
    except PdfmdError as exc:
        _fail(str(exc), _exit_code_for_error(exc), json_out)
    caps = list_capabilities(settings)
    if json_out:
        _print_json(json.dumps([c.model_dump() for c in caps]))
        return
    table = Table(title="pdfmd capabilities")
    for col in ("Capability", "Available", "Detail"):
        table.add_column(col, overflow="fold")
    for c in caps:
        table.add_row(c.name, "[green]yes[/]" if c.available else "[red]no[/]", escape(c.detail))
    console.print(table)


@app.command("test")
def self_test(
    keep: Annotated[
        bool, typer.Option("--keep", "--debug", help="Keep the generated test output.")
    ] = False,
    ocr: OcrOpt = None,
    json_out: JsonOpt = False,
) -> None:
    """Convert the bundled test PDF locally and validate the generated files."""
    from pdfmd.selftest import run_selftest

    configure_logging("WARNING", console=err_console)
    try:
        require_primary_engine()
    except PdfmdError as exc:
        _fail(str(exc), _exit_code_for_error(exc), json_out)
    result = run_selftest(keep=keep, ocr=bool(ocr))
    if json_out:
        _print_json(
            json.dumps(
                {
                    "passed": result.passed,
                    "output_dir": result.output_dir,
                    "checks": [c.model_dump() for c in result.checks],
                }
            )
        )
    else:
        for c in result.checks:
            mark = "[green]PASS[/]" if c.passed else "[red]FAIL[/]"
            console.print(
                f"{mark} {c.name}" + (f" [dim]({escape(c.detail)})[/]" if c.detail else "")
            )
        n_pass = sum(c.passed for c in result.checks)
        console.print(f"\n{n_pass}/{len(result.checks)} checks passed.")
        if result.output_dir:
            console.print(f"Test output kept at {escape(result.output_dir)}")
    raise typer.Exit(EXIT_OK if result.passed else EXIT_DOCS_FAILED)


@config_app.command("show")
def config_show(json_out: JsonOpt = False) -> None:
    """Display non-sensitive application configuration."""
    try:
        settings = _settings()
    except PdfmdError as exc:
        _fail(str(exc), _exit_code_for_error(exc), json_out)
    data = settings.public_dict()
    if json_out:
        _print_json(json.dumps(data, default=str))
        return
    table = Table(title="pdfmd configuration (no secrets shown)")
    table.add_column("Setting")
    table.add_column("Value", overflow="fold")
    for key, value in data.items():
        table.add_row(key, escape(str(value)))
    console.print(table)


# ---- auth ----------------------------------------------------------------------------


@auth_app.command("login")
def auth_login(
    no_browser: Annotated[
        bool, typer.Option("--no-browser", help="Print the URL instead of opening a browser.")
    ] = False,
    port: Annotated[int, typer.Option("--port", help="Local callback port (0 = random).")] = 0,
) -> None:
    """Start Google Drive authentication (requests the read/write drive scope)."""
    from pdfmd.drive.auth import login

    try:
        settings = _settings()
        login(settings, open_browser=not no_browser, port=port)
    except PdfmdError as exc:
        _fail(str(exc), _exit_code_for_error(exc))
    console.print("[green]Authenticated with read/write Google Drive access.[/]")


@auth_app.command("status")
def auth_status_cmd(json_out: JsonOpt = False) -> None:
    """Display Google Drive authentication status (reads the local token only)."""
    from pdfmd.drive.auth import auth_status

    try:
        settings = _settings()
    except PdfmdError as exc:
        _fail(str(exc), _exit_code_for_error(exc), json_out)
    st = auth_status(settings)
    if json_out:
        _print_json(st.model_dump_json())
    else:
        console.print(
            f"OAuth client file: {escape(st.credentials_file)} "
            f"({'present' if st.credentials_present else 'missing'})"
        )
        console.print(
            f"Token file: {escape(st.token_file)} ({'present' if st.token_present else 'missing'})"
        )
        if st.scopes:
            console.print(f"Scopes: {', '.join(st.scopes)}")
        console.print(("[green]" if st.authenticated else "[yellow]") + escape(st.message) + "[/]")
    raise typer.Exit(EXIT_OK if st.authenticated else EXIT_AUTH)


@auth_app.command("logout")
def auth_logout() -> None:
    """Delete the locally cached token (nothing in Google Drive is changed)."""
    from pdfmd.drive.auth import logout

    try:
        settings = _settings()
    except PdfmdError as exc:
        _fail(str(exc), _exit_code_for_error(exc))
    console.print("Local token removed." if logout(settings) else "No local token found.")


def _make_streams_safe() -> None:
    """Never crash on characters the terminal encoding lacks.

    On Windows, redirected output uses a legacy code page (e.g. cp1252) that has
    no check marks and few non-Latin letters; such characters print as ``?``.
    """
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(errors="replace")


def _print_json(text: str) -> None:
    """Print JSON as pure ASCII unless the stream is UTF-8, so it always stays valid."""
    utf8 = (console.encoding or "").lower().replace("-", "").startswith("utf8")
    console.print_json(text, ensure_ascii=not utf8)


def main() -> None:
    _make_streams_safe()
    try:
        app()
    except KeyboardInterrupt:  # pragma: no cover
        err_console.print("Interrupted")
        sys.exit(130)
