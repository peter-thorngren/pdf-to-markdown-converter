"""Documentation validation and repository security checks."""

from __future__ import annotations

import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load(script: str):  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location(script, ROOT / "scripts" / f"{script}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_docs_valid() -> None:
    assert _load("check_docs").check() == []


def test_docs_up_to_date() -> None:
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "build_docs.py"), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize(
    "topic",
    [
        "Default location",
        "Custom location",
        "Directory organisation",
        "Filename conventions",
        "Duplicate filenames",
        "Overwrite behaviour",
        "Temporary files",
        "Permissions",
        "Troubleshooting",
    ],
)
def test_local_output_page_covers_topics(topic: str) -> None:
    assert topic in (ROOT / "docs" / "local-output.html").read_text(encoding="utf-8")


def test_docs_mention_scope_and_cli_commands() -> None:
    text = (ROOT / "docs" / "cli-reference.html").read_text(encoding="utf-8")
    for cmd in [
        "pdfmd convert",
        "convert-file",
        "pdfmd health",
        "pdfmd capabilities",
        "pdfmd test",
        "pdfmd config show",
        "auth login",
        "--dry-run",
        "--json",
        "--overwrite",
        "--ocr",
        "--recursive",
    ]:
        assert cmd in text, cmd
    assert "auth/drive" in (ROOT / "docs" / "configuration.html").read_text(encoding="utf-8")


def test_oauth_client_guide_is_linked_and_covers_auth_flow() -> None:
    text = (ROOT / "docs" / "oauth-clients.html").read_text(encoding="utf-8")
    for topic in [
        "Desktop app",
        "credentials.json",
        "token.json",
        "refresh token",
        "localhost",
        "service account",
        "invalid_grant",
    ]:
        assert topic in text, topic
    assert (ROOT / "docs" / "index.html").read_text(encoding="utf-8").find("oauth-clients.html") > 0


def test_check_docs_detects_problems(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load("check_docs")
    (tmp_path / "index.html").write_text(
        "<html><body><a href='missing.html'>x</a><div></body></html>"
    )
    monkeypatch.setattr(mod, "DOCS", tmp_path)
    problems = mod.check()
    assert any("missing page" in p for p in problems)
    assert any("broken link" in p for p in problems)
    assert any("doctype" in p for p in problems)


def test_check_docs_validates_oauth_page(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load("check_docs")
    docs = tmp_path / "docs"
    shutil.copytree(ROOT / "docs", docs)
    monkeypatch.setattr(mod, "DOCS", docs)
    oauth = docs / "oauth-clients.html"
    oauth.write_text(
        oauth.read_text(encoding="utf-8").replace(
            "</main>", "<div></main><a href='index.html#missing-anchor'>broken</a>"
        ),
        encoding="utf-8",
    )
    problems = mod.check()
    assert any("oauth-clients.html: unexpected" in p for p in problems)
    assert any(
        "oauth-clients.html: missing anchor index.html#missing-anchor" in p for p in problems
    )
    oauth.unlink()
    assert "missing page oauth-clients.html" in mod.check()


def test_no_secrets_in_repository() -> None:
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "check_secrets.py")],
        capture_output=True,
        text=True,
        check=False,
        cwd=ROOT,
    )
    assert result.returncode == 0, result.stdout


def test_secret_scanner_detects_tokens(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    mod = _load("check_secrets")
    fake = "ya29." + "a" * 30
    (tmp_path / "leak.txt").write_text(f"token={fake}", encoding="utf-8")
    (tmp_path / "credentials.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(mod, "ROOT", tmp_path)
    monkeypatch.setattr(mod, "candidate_files", lambda: list(tmp_path.iterdir()))
    assert mod.main() == 1


@pytest.mark.parametrize(
    "pattern",
    [
        "credentials.json",
        "token.json",
        ".env",
        "/output/",
        "downloads/",
        "*.pdf",
        "!tests/fixtures/*.pdf",
        "client_secret*.json",
        "*.log",
    ],
)
def test_gitignore_excludes_sensitive_files(pattern: str) -> None:
    lines = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert pattern in lines


def test_gitignore_does_not_hide_source_packages() -> None:
    lines = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "output/" not in lines  # would also ignore src/pdfmd/output/


def test_knowledge_and_agents_files_state_core_rule() -> None:
    for name in ("KNOWLEDGE.md", "AGENTS.md"):
        text = (ROOT / name).read_text(encoding="utf-8").lower()
        assert "read/write" in text and "local" in text, name


def test_knowledge_has_required_sections() -> None:
    text = (ROOT / "KNOWLEDGE.md").read_text(encoding="utf-8")
    for section in [
        "Project overview",
        "Application architecture",
        "Technology decisions",
        "Google Drive access design",
        "Local output architecture",
        "Configuration reference",
        "Conversion pipeline",
        "Quality-assessment methodology",
        "Output naming conventions",
        "Error handling",
        "Security decisions",
        "Testing strategy",
        "Known limitations",
        "Troubleshooting",
        "Development history",
        "Future improvements",
    ]:
        assert section in text, section
