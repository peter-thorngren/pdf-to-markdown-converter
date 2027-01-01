"""CLI tests using Typer's CliRunner."""

from __future__ import annotations

import json
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from pdfmd import __version__, cli
from pdfmd.drive.client import DriveClient
from tests.fakes import FOLDER, PDF, FakeDownloader, FakeDrive, FakeItem, FakeMedia

FIX = Path(__file__).resolve().parent / "fixtures"
runner = CliRunner()


def invoke(*args: str) -> Any:
    return runner.invoke(cli.app, list(args), catch_exceptions=False)


def test_help() -> None:
    res = invoke("--help")
    assert res.exit_code == 0
    for cmd in (
        "convert",
        "convert-file",
        "health",
        "capabilities",
        "test",
        "config",
        "auth",
        "version",
    ):
        assert cmd in res.stdout


def test_no_args_shows_help() -> None:
    res = runner.invoke(cli.app, [])
    assert "Usage" in res.stdout


def test_version_command_and_flag() -> None:
    assert __version__ in invoke("version").stdout
    assert invoke("--version").stdout.strip() == f"pdfmd {__version__}"
    data = json.loads(invoke("version", "--json").stdout)
    assert data["pdfmd"] == __version__


def test_convert_file_default_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    res = invoke("convert-file", "--input", str(FIX / "sample.pdf"))
    assert res.exit_code == 0, res.stdout
    assert Path("output/sample/converted/sample.md").is_file()
    assert Path("output/sample/reports/sample_conversion_report.md").is_file()
    assert "Conversion summary" in res.stdout and "Local output directory" in res.stdout


def test_convert_file_custom_output_json(tmp_path: Path) -> None:
    out = tmp_path / "custom dir"
    res = invoke("convert-file", "-i", str(FIX / "sample.pdf"), "--output", str(out), "--json")
    assert res.exit_code == 0
    data = json.loads(res.stdout)
    assert data["totals"]["completed"] == 1
    assert (
        Path(data["results"][0]["converted_path"]).parent
        == (out / "sample" / "converted").resolve()
    )


def test_convert_file_existing_then_overwrite(tmp_path: Path) -> None:
    args = ["convert-file", "-i", str(FIX / "sample.pdf"), "-o", str(tmp_path / "o")]
    assert invoke(*args).exit_code == 0
    res = invoke(*args)
    assert res.exit_code == 0 and "skipped" in res.stdout
    res = invoke(*args, "--overwrite", "--json")
    assert json.loads(res.stdout)["totals"]["completed"] == 1


def test_convert_directory_recursive_and_failures(tmp_path: Path) -> None:
    src = tmp_path / "pdfs"
    (src / "sub").mkdir(parents=True)
    shutil.copyfile(FIX / "sample.pdf", src / "a.pdf")
    shutil.copyfile(FIX / "corrupted.pdf", src / "sub" / "b.pdf")
    res = invoke("convert-file", "-i", str(src), "-o", str(tmp_path / "o"), "--json")
    assert json.loads(res.stdout)["discovered"] == 1 and res.exit_code == 0
    res = invoke(
        "convert-file", "-i", str(src), "-o", str(tmp_path / "o2"), "--recursive", "--json"
    )
    data = json.loads(res.stdout)
    assert data["discovered"] == 2 and data["totals"]["failed"] == 1
    assert res.exit_code == cli.EXIT_DOCS_FAILED


def test_convert_file_dry_run(tmp_path: Path) -> None:
    res = invoke(
        "convert-file", "-i", str(FIX / "sample.pdf"), "-o", str(tmp_path / "o"), "--dry-run"
    )
    assert res.exit_code == 0 and "Dry run" in res.stdout
    assert not (tmp_path / "o").exists()


def test_convert_file_dry_run_without_engine_or_log_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PDFMD_WRITE_LOG_FILE", "true")

    def unavailable() -> None:
        raise AssertionError("Dry runs must not require the conversion engine")

    monkeypatch.setattr(cli, "require_primary_engine", unavailable)
    out = tmp_path / "preview"
    res = invoke(
        "convert-file", "-i", str(FIX / "sample.pdf"), "-o", str(out), "--dry-run", "--json"
    )
    assert res.exit_code == 0
    data = json.loads(res.stdout)
    assert data["discovered"] == 1 and data["results"][0]["skipped_reason"] == "dry run"
    assert not out.exists()


def test_convert_file_verbose_and_ocr_flags(tmp_path: Path) -> None:
    res = invoke(
        "convert-file", "-i", str(FIX / "math.pdf"), "-o", str(tmp_path / "o"), "--verbose", "--ocr"
    )
    assert res.exit_code == 0


def test_convert_file_missing_input(tmp_path: Path) -> None:
    res = invoke("convert-file", "-i", str(tmp_path / "missing.pdf"))
    assert res.exit_code == cli.EXIT_USAGE
    empty = tmp_path / "empty"
    empty.mkdir()
    res = invoke("convert-file", "-i", str(empty), "--json")
    assert res.exit_code == cli.EXIT_USAGE and "No PDF" in json.loads(res.stdout)["error"]


def test_convert_file_unwritable_output(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x", encoding="utf-8")
    res = invoke("convert-file", "-i", str(FIX / "sample.pdf"), "-o", str(blocker))
    assert res.exit_code == cli.EXIT_OUTPUT


def test_log_file_option(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PDFMD_WRITE_LOG_FILE", "true")
    invoke("convert-file", "-i", str(FIX / "sample.pdf"), "-o", str(tmp_path / "o"))
    assert (tmp_path / "o" / "logs" / "pdfmd.log").is_file()


def test_config_file_option(tmp_path: Path) -> None:
    cfg = tmp_path / "c.toml"
    cfg.write_text(f'output_dir = "{(tmp_path / "fromcfg").as_posix()}"\n', encoding="utf-8")
    res = invoke("--config", str(cfg), "config", "show", "--json")
    assert json.loads(res.stdout)["output_dir"].endswith("fromcfg")
    res = invoke("--config", str(tmp_path / "missing.toml"), "config", "show")
    assert res.exit_code == cli.EXIT_USAGE


def test_config_show_hides_secrets(isolated_env: Path) -> None:
    (isolated_env / "token.json").write_text(
        '{"refresh_token": "1//SECRET-REFRESH"}', encoding="utf-8"
    )
    res = invoke("config", "show")
    assert res.exit_code == 0 and "SECRET" not in res.stdout and "read/write" in res.stdout


def test_health(tmp_path: Path) -> None:
    res = invoke("health")
    assert res.exit_code == 0 and "Conversion engine" in res.stdout and "Healthy" in res.stdout
    data = json.loads(invoke("health", "--json").stdout)
    names = {c["name"]: c for c in data["checks"]}
    assert names["Google Drive connectivity"]["status"] == "skipped"
    assert names["Google Drive connectivity"]["scope"] == "network"
    assert names["Local output permissions"]["status"] == "ok"


def test_health_network_without_auth() -> None:
    data = json.loads(invoke("health", "--network", "--json").stdout)
    net = next(c for c in data["checks"] if c["name"] == "Google Drive connectivity")
    assert net["status"] == "fail" and "auth login" in net["detail"]


@pytest.mark.parametrize(
    ("version", "status"),
    [((3, 11), "fail"), ((3, 12), "ok"), ((3, 13), "ok"), ((3, 14), "fail"), ((3, 15), "fail")],
)
def test_health_python_support(
    version: tuple[int, int], status: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pdfmd import health
    from pdfmd.config import load_settings

    monkeypatch.setattr(health, "sys", SimpleNamespace(version_info=version))
    report = health.run_health(load_settings())
    check = next(c for c in report.checks if c.name == "Python version")
    assert check.status == status
    if status == "fail":
        assert "Python 3.12 or 3.13 required" in check.detail
        assert not report.healthy


def test_capabilities_truthful(monkeypatch: pytest.MonkeyPatch) -> None:
    data = {c["name"]: c for c in json.loads(invoke("capabilities", "--json").stdout)}
    assert data["Local PDF conversion"]["available"]
    caps = json.loads(invoke("capabilities", "--json").stdout)
    assert len(data) == len(caps)  # no capability is listed twice
    assert data["Upload to Google Drive"]["available"]
    from pdfmd.conversion import ocr

    monkeypatch.setattr(ocr, "ocr_status", lambda: (False, "Tesseract binary not found"))
    data = {c["name"]: c for c in json.loads(invoke("capabilities", "--json").stdout)}
    assert data["OCR"]["available"] is False
    assert "Capability" in invoke("capabilities").stdout


def test_selftest_command() -> None:
    res = invoke("test")
    assert res.exit_code == 0, res.stdout
    assert "checks passed" in res.stdout and "FAIL" not in res.stdout
    data = json.loads(invoke("test", "--json").stdout)
    assert data["passed"] and data["output_dir"] is None


def test_selftest_keep() -> None:
    data = json.loads(invoke("test", "--keep", "--json").stdout)
    kept = Path(data["output_dir"])
    assert (kept / "output" / "sample" / "converted" / "sample.md").is_file()
    assert (kept / "output" / "sample" / "reports" / "sample_conversion_report.md").is_file()
    shutil.rmtree(kept)


def test_auth_status_unauthenticated() -> None:
    res = invoke("auth", "status")
    assert res.exit_code == cli.EXIT_AUTH and "missing" in res.stdout
    assert json.loads(invoke("auth", "status", "--json").stdout)["authenticated"] is False


def test_auth_status_authenticated(isolated_env: Path) -> None:
    expiry = (datetime.now(UTC) + timedelta(hours=1)).replace(tzinfo=None).isoformat() + "Z"
    (isolated_env / "token.json").write_text(
        json.dumps(
            {
                "token": "ya29.x",
                "refresh_token": "1//r",
                "client_id": "c",
                "client_secret": "s",
                "token_uri": "https://oauth2.googleapis.com/token",
                "scopes": ["https://www.googleapis.com/auth/drive"],
                "expiry": expiry,
            }
        )
    )
    res = invoke("auth", "status")
    assert res.exit_code == 0 and "Authenticated" in res.stdout and "ya29" not in res.stdout


def test_auth_login_without_client_file() -> None:
    res = invoke("auth", "login", "--no-browser")
    assert res.exit_code == cli.EXIT_USAGE and "OAuth client file not found" in res.stderr


def test_auth_login_success(monkeypatch: pytest.MonkeyPatch) -> None:
    from pdfmd.drive import auth

    monkeypatch.setattr(auth, "login", lambda settings, **k: None)
    res = invoke("auth", "login", "--no-browser")
    assert res.exit_code == 0 and "read/write" in res.stdout


def test_auth_logout(isolated_env: Path) -> None:
    assert "No local token" in invoke("auth", "logout").stdout
    (isolated_env / "token.json").write_text("{}", encoding="utf-8")
    assert "removed" in invoke("auth", "logout").stdout


# ---- Drive convert command with a fake Drive ----------------------------------------------


@pytest.fixture
def fake_drive(monkeypatch: pytest.MonkeyPatch) -> FakeDrive:
    import pdfmd.drive.client as client_mod
    from pdfmd.drive import auth, downloader

    d = FakeDrive()
    d.add(FakeItem("ROOTFOLDER01", "Inbox", FOLDER, []))
    d.add(FakeItem("SUBFOLDER01", "Sub", FOLDER, ["ROOTFOLDER01"]))
    d.add(
        FakeItem(
            "FILE_A_0001",
            "Annual Report.pdf",
            PDF,
            ["ROOTFOLDER01"],
            (FIX / "sample.pdf").read_bytes(),
        )
    )
    d.add(
        FakeItem(
            "FILE_B_0002",
            "Annual Report.pdf",
            PDF,
            ["SUBFOLDER01"],
            (FIX / "math.pdf").read_bytes(),
        )
    )
    monkeypatch.setattr(auth, "load_credentials", lambda settings: object())
    monkeypatch.setattr(client_mod, "build_service", lambda creds: d)
    monkeypatch.setattr(downloader, "_default_downloader", FakeDownloader)
    monkeypatch.setattr(DriveClient, "__init__", _fast_client_init)
    return d


def _fast_client_init(
    self: DriveClient, service: Any, *, max_retries: int = 5, sleep: Any = None
) -> None:
    self.service, self.max_retries, self._sleep = service, max_retries, (lambda s: None)


def test_convert_drive_folder(fake_drive: FakeDrive, tmp_path: Path) -> None:
    out = tmp_path / "out"
    url = "https://drive.google.com/drive/folders/ROOTFOLDER01?usp=sharing"
    res = invoke("convert", "--folder", url, "--output", str(out))
    assert res.exit_code == 0, res.stdout
    assert (out / "Annual_Report" / "converted" / "Annual_Report.md").is_file()
    assert "top level only" in res.stdout
    res = invoke(
        "convert", "--folder", "ROOTFOLDER01", "--output", str(out / "r"), "--recursive", "--json"
    )
    data = json.loads(res.stdout)
    assert data["totals"]["completed"] == 2
    names = sorted(Path(r["converted_path"]).name for r in data["results"])
    assert names[0] != names[1] and all(n.startswith("Annual_Report_") for n in names)
    assert {c for c, _ in fake_drive.calls} <= {"list", "get", "get_media"}


def test_convert_drive_upload(
    fake_drive: FakeDrive, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pdfmd.drive import uploader

    monkeypatch.setattr(uploader, "_default_media", FakeMedia)
    out = tmp_path / "out"
    res = invoke("convert", "-f", "ROOTFOLDER01", "-o", str(out), "--upload")
    assert res.exit_code == 0, res.stdout
    flat = " ".join(res.stdout.split())
    assert "uploaded to Drive" in flat and "1 document(s) uploaded" in flat
    folder = next(i for i in fake_drive.items.values() if i.name == "output")
    assert folder.parents == ["ROOTFOLDER01"]
    uploaded = sorted(i.name for i in fake_drive.items.values() if folder.id in i.parents)
    assert uploaded == ["Annual_Report.md", "Annual_Report_conversion_report.md"]
    res = invoke(
        "convert", "-f", "ROOTFOLDER01", "-o", str(out), "--upload", "--overwrite", "--json"
    )
    data = json.loads(res.stdout)
    assert data["totals"]["uploaded"] == 1 and data["totals"]["upload_failed"] == 0
    assert len(data["results"][0]["drive_upload_ids"]) == 2


def test_convert_drive_upload_failure_exit_code(
    fake_drive: FakeDrive, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pdfmd.drive import uploader

    def broken(self: Any, parent_id: str) -> str:
        raise RuntimeError("quota exceeded")

    monkeypatch.setattr(uploader.DriveUploader, "output_folder", broken)
    out = tmp_path / "out"
    res = invoke("convert", "-f", "ROOTFOLDER01", "-o", str(out), "--upload")
    flat = " ".join(res.stdout.split())
    assert res.exit_code == 1 and "Drive upload failed: RuntimeError: quota exceeded" in flat
    assert (out / "Annual_Report" / "converted" / "Annual_Report.md").is_file()


def test_convert_drive_keep_pdfs(fake_drive: FakeDrive, tmp_path: Path) -> None:
    out = tmp_path / "out"
    res = invoke("convert", "-f", "ROOTFOLDER01", "-o", str(out), "--keep-pdfs")
    assert res.exit_code == 0, res.stdout
    assert len(list((out / "downloads").glob("*.pdf"))) == 1


def test_convert_drive_dry_run(fake_drive: FakeDrive, tmp_path: Path) -> None:
    res = invoke("convert", "-f", "ROOTFOLDER01", "-o", str(tmp_path / "o"), "--dry-run")
    assert res.exit_code == 0 and not (tmp_path / "o").exists()
    assert ("get_media", "FILE_A_0001") not in fake_drive.calls


def test_convert_drive_dry_run_without_local_or_remote_writes(
    fake_drive: FakeDrive, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PDFMD_WRITE_LOG_FILE", "true")
    temp = tmp_path / "temporary"
    monkeypatch.setenv("PDFMD_TEMP_DIR", str(temp))
    out = tmp_path / "preview"
    res = invoke(
        "convert",
        "-f",
        "ROOTFOLDER01",
        "-o",
        str(out),
        "--dry-run",
        "--upload",
        "--keep-pdfs",
        "--json",
    )
    assert res.exit_code == 0
    assert json.loads(res.stdout)["discovered"] == 1
    assert not out.exists() and not temp.exists()
    assert {method for method, _ in fake_drive.calls} <= {"get", "list"}


def test_convert_drive_empty_folder(fake_drive: FakeDrive) -> None:
    fake_drive.add(FakeItem("EMPTYFOLDER", "Empty", FOLDER, []))
    res = invoke("convert", "-f", "EMPTYFOLDER")
    assert res.exit_code == 0 and "no PDF" in res.stdout
    assert json.loads(invoke("convert", "-f", "EMPTYFOLDER", "--json").stdout)["discovered"] == 0


def test_convert_drive_errors(fake_drive: FakeDrive) -> None:
    assert invoke("convert", "-f", "MISSINGFOLDER").exit_code == cli.EXIT_DRIVE
    assert invoke("convert", "-f", "not a folder id").exit_code == cli.EXIT_DRIVE


def test_convert_drive_requires_auth() -> None:
    res = invoke("convert", "-f", "ROOTFOLDER01", "--json")
    assert res.exit_code == cli.EXIT_AUTH and "auth login" in json.loads(res.stdout)["error"]
