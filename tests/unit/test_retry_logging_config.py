from __future__ import annotations

import json
import logging
import socket
from pathlib import Path

import pytest

from pdfmd.config import DRIVE_SCOPE, DRIVE_SCOPES, load_settings
from pdfmd.utils.errors import ConfigurationError
from pdfmd.utils.logging import JsonFormatter, configure_logging, get_logger, redact
from pdfmd.utils.retry import is_transient, retry_call
from tests.fakes import FakeHttpError

# ---- retry ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (ConnectionError(), True),
        (TimeoutError(), True),
        (socket.gaierror(), True),
        (FakeHttpError(429), True),
        (FakeHttpError(503), True),
        (FakeHttpError(403, "userRateLimitExceeded"), True),
        (FakeHttpError(403, "insufficientPermissions"), False),
        (FakeHttpError(404), False),
        (ValueError("x"), False),
    ],
)
def test_is_transient(exc: Exception, expected: bool) -> None:
    assert is_transient(exc) is expected


def test_retry_backoff_then_success() -> None:
    delays: list[float] = []
    attempts = iter([FakeHttpError(503), FakeHttpError(429), "ok"])

    def fn() -> str:
        value = next(attempts)
        if isinstance(value, Exception):
            raise value
        return value

    assert retry_call(fn, sleep=delays.append, base_delay=1.0) == "ok"
    assert len(delays) == 2
    assert 1.0 <= delays[0] <= 1.1 and 2.0 <= delays[1] <= 2.2  # exponential with jitter


def test_retry_gives_up_after_max_attempts() -> None:
    delays: list[float] = []
    with pytest.raises(FakeHttpError):
        retry_call(
            lambda: (_ for _ in ()).throw(FakeHttpError(500)), max_attempts=3, sleep=delays.append
        )
    assert len(delays) == 2


def test_retry_does_not_retry_permanent_errors() -> None:
    delays: list[float] = []
    with pytest.raises(FakeHttpError):
        retry_call(lambda: (_ for _ in ()).throw(FakeHttpError(404)), sleep=delays.append)
    assert delays == []


def test_retry_respects_max_delay() -> None:
    delays: list[float] = []
    with pytest.raises(ConnectionError):
        retry_call(
            lambda: (_ for _ in ()).throw(ConnectionError()),
            max_attempts=8,
            base_delay=1,
            max_delay=4,
            sleep=delays.append,
        )
    assert max(delays) <= 4.4


# ---- logging ---------------------------------------------------------------------


def test_redact_secrets() -> None:
    raw = 'token ya29.a0AfH6SMBx refresh 1//0gabcdefghijklmnopqrstuvwxyz "client_secret": "GOCSPX-abc"'
    out = redact(raw)
    assert "ya29" not in out and "1//0g" not in out and "GOCSPX" not in out
    assert out.count("[REDACTED]") >= 3


def test_configure_logging_writes_redacted_json(tmp_path: Path) -> None:
    log_file = tmp_path / "logs" / "pdfmd.log"
    logger = configure_logging("DEBUG", log_file=log_file)
    get_logger("x").info("access_token=ya29.secretvalue for %s", "file.pdf")
    for h in logger.handlers:
        h.flush()
    line = json.loads(log_file.read_text(encoding="utf-8").strip().splitlines()[-1])
    assert (
        line["level"] == "INFO" and "secretvalue" not in line["msg"] and "file.pdf" in line["msg"]
    )
    configure_logging("INFO")  # reconfigure closes the file handler


def test_json_formatter_includes_exception() -> None:
    try:
        raise ValueError("boom")
    except ValueError:
        import sys

        record = logging.LogRecord("pdfmd", logging.ERROR, __file__, 1, "msg", None, sys.exc_info())
    record.stage = "conversion"
    data = json.loads(JsonFormatter().format(record))
    assert data["stage"] == "conversion" and "ValueError" in data["exc"]


# ---- config ------------------------------------------------------------------------


def test_defaults() -> None:
    s = load_settings()
    assert s.output_dir == Path("output")
    assert (s.converted_subdir, s.reports_subdir) == ("converted", "reports")
    assert not s.recursive and not s.overwrite and not s.ocr and not s.retain_downloads
    assert s.log_level == "INFO"
    assert s.drive_scopes == (DRIVE_SCOPE,)
    assert s.effective_temp_dir.is_dir()


def test_read_write_scope_constant() -> None:
    assert DRIVE_SCOPES == ("https://www.googleapis.com/auth/drive",)


def test_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PDFMD_OUTPUT_DIR", "/tmp/elsewhere")
    monkeypatch.setenv("PDFMD_OCR", "true")
    monkeypatch.setenv("PDFMD_LOG_LEVEL", "debug")
    s = load_settings()
    assert s.output_dir == Path("/tmp/elsewhere") and s.ocr and s.log_level == "DEBUG"


def test_cli_overrides_beat_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PDFMD_OVERWRITE", "false")
    assert load_settings(overwrite=True).overwrite is True
    assert load_settings(overwrite=None).overwrite is False


def test_toml_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = tmp_path / "pdfmd.toml"
    cfg.write_text('output_dir = "from-toml"\nrecursive = true\n', encoding="utf-8")
    s = load_settings(cfg)
    assert s.output_dir == Path("from-toml") and s.recursive
    monkeypatch.setenv("PDFMD_RECURSIVE", "false")
    assert load_settings(cfg).recursive is False  # env beats file


def test_toml_discovered_in_cwd() -> None:
    Path("pdfmd.toml").write_text("ocr = true\n", encoding="utf-8")
    assert load_settings().ocr is True


def test_config_file_env_var(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = tmp_path / "c.toml"
    cfg.write_text("overwrite = true\n", encoding="utf-8")
    monkeypatch.setenv("PDFMD_CONFIG_FILE", str(cfg))
    assert load_settings().overwrite is True


def test_missing_config_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError):
        load_settings(tmp_path / "nope.toml")


@pytest.mark.parametrize("bad", ["../x", "a/b", "", ".."])
def test_invalid_subdir(bad: str) -> None:
    with pytest.raises(ConfigurationError):
        load_settings(converted_subdir=bad)
    with pytest.raises(ConfigurationError):
        load_settings(drive_output_folder=bad)


def test_drive_upload_defaults() -> None:
    s = load_settings()
    assert s.drive_upload is False and s.drive_output_folder == "output"


def test_invalid_values() -> None:
    with pytest.raises(ConfigurationError):
        load_settings(ocr_dpi=10)
    with pytest.raises(ConfigurationError):
        load_settings(log_level="LOUD")


def test_public_dict_has_no_secrets(isolated_env: Path) -> None:
    (isolated_env / "credentials.json").write_text(
        '{"installed": {"client_secret": "GOCSPX-supersecret"}}'
    )
    (isolated_env / "token.json").write_text('{"refresh_token": "1//secret"}', encoding="utf-8")
    data = load_settings().public_dict()
    dumped = json.dumps(data, default=str)
    assert "supersecret" not in dumped and "1//secret" not in dumped
    assert "present" in data["credentials_file"]
    assert data["google_drive_access"].startswith("read/write")
