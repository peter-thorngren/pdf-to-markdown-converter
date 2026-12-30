from __future__ import annotations

import os
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest

from pdfmd.config import Settings

FIXTURES = Path(__file__).parent / "fixtures"


def _tesseract_available() -> bool:
    from pdfmd.conversion.ocr import ocr_status

    return ocr_status()[0]


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    from pdfmd.conversion.ocr import installed_languages

    available = _tesseract_available()
    swedish = available and "swe" in installed_languages()
    for item in items:
        if "ocr" in item.keywords and not available:
            item.add_marker(pytest.mark.skip(reason="Tesseract OCR engine not installed"))
        if "ocr_swe" in item.keywords and not swedish:
            item.add_marker(pytest.mark.skip(reason="Swedish Tesseract data not installed"))


@pytest.fixture(autouse=True)
def isolated_env(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Path]:
    """Keep tests away from the real user config, tokens and cwd output."""
    home = tmp_path_factory.mktemp("cfg")
    for key in list(os.environ):
        if key.startswith("PDFMD_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("PDFMD_CREDENTIALS_FILE", str(home / "credentials.json"))
    monkeypatch.setenv("PDFMD_TOKEN_FILE", str(home / "token.json"))
    work = tmp_path_factory.mktemp("work")
    monkeypatch.chdir(work)
    Settings._toml_file = None
    yield home
    Settings._toml_file = None


@pytest.fixture
def fixtures_dir() -> Path:
    return FIXTURES


@pytest.fixture
def sample_pdf(tmp_path: Path) -> Path:
    dest = tmp_path / "in" / "sample.pdf"
    dest.parent.mkdir()
    shutil.copyfile(FIXTURES / "sample.pdf", dest)
    return dest


@pytest.fixture
def out_dir(tmp_path: Path) -> Path:
    return tmp_path / "out"
