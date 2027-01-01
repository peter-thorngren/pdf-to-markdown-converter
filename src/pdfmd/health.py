"""Application health checks (``pdfmd health``).

Local checks never touch the network. The Google Drive connectivity check
runs only when explicitly requested (``--network``).
"""

from __future__ import annotations

import importlib.metadata
import platform
import sys
import tempfile
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel

from pdfmd import __version__
from pdfmd.config import Settings
from pdfmd.output.directories import OutputLayout, check_writable


class Status(StrEnum):
    OK = "ok"
    WARN = "warn"
    FAIL = "fail"
    SKIP = "skipped"


class Check(BaseModel):
    name: str
    status: Status
    detail: str
    scope: str = "local"  # "local" or "network"


class HealthReport(BaseModel):
    checks: list[Check]

    @property
    def healthy(self) -> bool:
        return all(c.status != Status.FAIL for c in self.checks)


REQUIRED = [
    "pymupdf",
    "pymupdf4llm",
    "pdfplumber",
    "typer",
    "rich",
    "pydantic",
    "pydantic-settings",
    "numpy",
    "google-api-python-client",
    "google-auth",
    "google-auth-oauthlib",
    "google-auth-httplib2",
]
OPTIONAL = ["pytesseract", "Pillow"]


def _version(dist: str) -> str | None:
    try:
        return importlib.metadata.version(dist)
    except importlib.metadata.PackageNotFoundError:
        return None


def run_health(settings: Settings, *, network: bool = False) -> HealthReport:
    checks: list[Check] = [
        Check(name="Application version", status=Status.OK, detail=f"pdfmd {__version__}"),
        Check(
            name="Python version",
            status=Status.OK if (3, 12) <= sys.version_info < (3, 14) else Status.FAIL,
            detail=platform.python_version()
            + ("" if (3, 12) <= sys.version_info < (3, 14) else " (Python 3.12 or 3.13 required)"),
        ),
        Check(
            name="Operating system",
            status=Status.OK,
            detail=f"{platform.system()} {platform.release()} ({platform.machine()})",
        ),
    ]
    missing = [d for d in REQUIRED if _version(d) is None]
    checks.append(
        Check(
            name="Required dependencies",
            status=Status.FAIL if missing else Status.OK,
            detail=("missing: " + ", ".join(missing))
            if missing
            else ", ".join(f"{d} {_version(d)}" for d in REQUIRED[:3])
            + f" (+{len(REQUIRED) - 3} more)",
        )
    )
    opt_missing = [d for d in OPTIONAL if _version(d) is None]
    checks.append(
        Check(
            name="Optional dependencies",
            status=Status.WARN if opt_missing else Status.OK,
            detail=("not installed: " + ", ".join(opt_missing) + " (OCR unavailable)")
            if opt_missing
            else ", ".join(f"{d} {_version(d)}" for d in OPTIONAL),
        )
    )
    checks.append(_engine_check())
    from pdfmd.conversion import ocr

    ocr.configure(settings.tesseract_cmd)
    ocr_ok, ocr_detail = ocr.ocr_status()
    if ocr_ok:
        ocr_detail += "; languages: " + (", ".join(ocr.installed_languages()) or "unknown")
    checks.append(
        Check(
            name="OCR engine",
            status=Status.OK if ocr_ok else Status.WARN,
            detail=ocr_detail + ("" if ocr_ok else " - optional, needed only for --ocr"),
        )
    )
    checks.append(
        Check(
            name="Configuration",
            status=Status.OK,
            detail="valid"
            + (
                f" ({type(settings)._toml_file})"
                if type(settings)._toml_file
                else " (defaults/env)"
            ),
        )
    )
    checks.extend(_output_checks(settings))
    checks.append(_temp_check(settings))
    checks.append(_auth_check(settings))
    checks.append(
        _network_check(settings)
        if network
        else Check(
            name="Google Drive connectivity",
            status=Status.SKIP,
            scope="network",
            detail="not checked (use --network)",
        )
    )
    return HealthReport(checks=checks)


def _engine_check() -> Check:
    try:
        import pymupdf

        doc = pymupdf.open()
        doc.new_page().insert_text((72, 72), "health check")
        data = doc.tobytes()
        doc.close()
        from pdfmd.conversion.extractor import extract_primary

        with pymupdf.open(stream=data, filetype="pdf") as d:
            md = extract_primary(d)
        ok = "health check" in " ".join(md.values())
        return Check(
            name="Conversion engine",
            status=Status.OK if ok else Status.FAIL,
            detail=f"PyMuPDF4LLM {_version('pymupdf4llm')} "
            + ("working" if ok else "produced no text"),
        )
    except Exception as exc:
        return Check(
            name="Conversion engine", status=Status.FAIL, detail=f"{type(exc).__name__}: {exc}"
        )


def _output_checks(settings: Settings) -> list[Check]:
    layout = OutputLayout.build(
        settings.output_dir, settings.converted_subdir, settings.reports_subdir
    )
    root = layout.root
    existing = root if root.exists() else next((p for p in root.parents if p.exists()), None)
    availability = Check(
        name="Local output directory",
        status=Status.OK if root.is_dir() else (Status.OK if existing else Status.FAIL),
        detail=f"{root} " + ("exists" if root.is_dir() else "will be created on first conversion"),
    )
    try:
        if existing is None or not existing.is_dir():
            raise PermissionError(f"{root} cannot be created")
        check_writable(existing)
        perm = Check(
            name="Local output permissions", status=Status.OK, detail=f"{existing} is writable"
        )
    except Exception as exc:
        perm = Check(name="Local output permissions", status=Status.FAIL, detail=str(exc))
    return [availability, perm]


def _temp_check(settings: Settings) -> Check:
    tmp = settings.effective_temp_dir
    try:
        with tempfile.TemporaryDirectory(prefix="pdfmd-health-", dir=tmp) as d:
            (Path(d) / "probe").write_bytes(b"ok")
        return Check(name="Temporary directory", status=Status.OK, detail=f"{tmp} is writable")
    except Exception as exc:
        return Check(name="Temporary directory", status=Status.FAIL, detail=f"{tmp}: {exc}")


def _auth_check(settings: Settings) -> Check:
    from pdfmd.drive.auth import auth_status

    st = auth_status(settings)
    status = Status.OK if st.authenticated else Status.WARN
    return Check(
        name="Google Drive authentication",
        status=status,
        detail=st.message,
        scope="local (token file only)",
    )


def _network_check(settings: Settings) -> Check:
    try:
        from pdfmd.drive.auth import load_credentials
        from pdfmd.drive.client import build_service

        service = build_service(load_credentials(settings))
        service.files().list(pageSize=1, fields="files(id)").execute(num_retries=1)
        return Check(
            name="Google Drive connectivity",
            status=Status.OK,
            scope="network",
            detail="Drive API reachable with read/write credentials",
        )
    except Exception as exc:
        return Check(
            name="Google Drive connectivity",
            status=Status.FAIL,
            scope="network",
            detail=f"{type(exc).__name__}: {exc}",
        )
