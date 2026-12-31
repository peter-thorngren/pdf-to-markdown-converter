from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "compare_benchmarks.py"


def _manifest(name: str, *, critical: int, elapsed: float) -> dict[str, object]:
    return {
        "results": [
            {
                "source": {"name": name, "relative_path": name},
                "page_count": 2,
                "outcome": "partial" if critical else "complete",
                "critical": critical,
                "warnings": 1,
                "duration_seconds": elapsed,
            }
        ]
    }


def test_compare_manifests_and_reject_mismatched_corpora(tmp_path: Path) -> None:
    before, after = tmp_path / "before.json", tmp_path / "after.json"
    before.write_text(json.dumps(_manifest("test.pdf", critical=1, elapsed=4)), encoding="utf-8")
    after.write_text(json.dumps(_manifest("test.pdf", critical=0, elapsed=3)), encoding="utf-8")
    command = [sys.executable, str(SCRIPT), str(before), str(after)]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
    assert "partial / complete | 1 / 0 | 1 / 1 | 4.00 / 3.00" in result.stdout
    assert "not extraction accuracy" in result.stdout

    after.write_text(json.dumps(_manifest("other.pdf", critical=0, elapsed=3)), encoding="utf-8")
    mismatch = subprocess.run(command, capture_output=True, text=True, check=False)
    assert mismatch.returncode != 0
    assert "Source sets differ" in mismatch.stderr
