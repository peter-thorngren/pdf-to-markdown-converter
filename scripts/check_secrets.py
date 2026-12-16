"""Fail if credentials, tokens or personal output files are present in the repository.

Scans files tracked by git (or all files when git is unavailable), excluding
the virtual environment. Usage: python scripts/check_secrets.py
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATTERNS = {
    "Google OAuth access token": re.compile(r"ya29\.[0-9A-Za-z_\-]{20,}"),
    "Google refresh token": re.compile(r"\b1//0[0-9A-Za-z_\-]{30,}"),
    "Google OAuth client secret": re.compile(r"GOCSPX-[0-9A-Za-z_\-]{20,}"),
    "Google API key": re.compile(r"AIza[0-9A-Za-z_\-]{35}"),
    "Private key": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    "GitHub token": re.compile(r"\bgh[pousr]_[0-9A-Za-z]{36,}"),
}
FORBIDDEN_NAMES = {"credentials.json", "token.json", "client_secret.json", ".env"}
FORBIDDEN_DIRS = ("output/", "downloads/")
SKIP_DIRS = {
    ".venv",
    ".git",
    "__pycache__",
    ".mypy_cache",
    ".ruff_cache",
    ".pytest_cache",
    "htmlcov",
}


def candidate_files() -> list[Path]:
    try:
        out = subprocess.run(
            ["git", "ls-files", "-co", "--exclude-standard"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        return [ROOT / line for line in out.splitlines() if line]
    except (OSError, subprocess.CalledProcessError):
        return [
            p
            for p in ROOT.rglob("*")
            if p.is_file() and not SKIP_DIRS & set(p.relative_to(ROOT).parts)
        ]


def main() -> int:
    problems: list[str] = []
    for path in candidate_files():
        rel = path.relative_to(ROOT).as_posix()
        if path.name in FORBIDDEN_NAMES or path.name.startswith("client_secret"):
            problems.append(f"{rel}: credential file must not be committed")
        if rel.startswith(FORBIDDEN_DIRS):
            problems.append(f"{rel}: generated output must not be committed")
        if path.suffix.lower() in {".pdf", ".png", ".jpg"} or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for label, pattern in PATTERNS.items():
            if pattern.search(text):
                problems.append(f"{rel}: possible {label}")
    for p in problems:
        print(p)
    print("no secrets found" if not problems else f"{len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
