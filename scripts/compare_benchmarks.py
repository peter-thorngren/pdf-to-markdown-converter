"""Compare two local pdfmd batch manifests without claiming extraction accuracy."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any


def _documents(manifest: dict[str, Any]) -> dict[str, dict[str, Any]]:
    documents: dict[str, dict[str, Any]] = {}
    for result in manifest["results"]:
        source = result["source"]
        name = source["relative_path"] or source["name"]
        if name in documents:
            raise ValueError(f"Duplicate source in manifest: {name}")
        documents[name] = result
    return documents


def compare(baseline: dict[str, Any], candidate: dict[str, Any]) -> str:
    before = _documents(baseline)
    after = _documents(candidate)
    if before.keys() != after.keys():
        missing = sorted(before.keys() - after.keys())
        added = sorted(after.keys() - before.keys())
        raise ValueError(f"Source sets differ; missing: {missing}; added: {added}")
    if not before:
        raise ValueError("Both manifests contain no documents")
    lines = [
        "# Benchmark comparison",
        "",
        "Manifests do not verify source contents, settings, engine versions or runtime conditions. "
        "Confirm these match before interpreting changes. Issue counts are heuristic findings, "
        "not extraction accuracy; OCR confidence is not an error rate.",
        "",
        "| Document | Pages before / after | Outcome before / after | "
        "Critical before / after | Warnings before / after | Seconds before / after |",
        "|---|---|---|---|---|---|",
    ]
    for name in sorted(before):
        old, new = before[name], after[name]
        fields = (
            name,
            f"{old['page_count']} / {new['page_count']}",
            f"{old['outcome']} / {new['outcome']}",
            f"{old['critical']} / {new['critical']}",
            f"{old['warnings']} / {new['warnings']}",
            f"{old['duration_seconds']:.2f} / {new['duration_seconds']:.2f}",
        )
        lines.append(
            "| "
            + " | ".join(str(value).replace("|", "\\|").replace("\n", " ") for value in fields)
            + " |"
        )
    totals = []
    for label, field in (("Critical findings", "critical"), ("Warnings", "warnings")):
        old_count = sum(result[field] for result in before.values())
        new_count = sum(result[field] for result in after.values())
        totals.append(f"- {label}: {old_count} / {new_count} (before / after)")
    old_time = sum(result["duration_seconds"] for result in before.values())
    new_time = sum(result["duration_seconds"] for result in after.values())
    totals.append(f"- Sum of document processing times: {old_time:.2f} / {new_time:.2f} s")
    worst = sorted(
        after, key=lambda name: (-after[name]["critical"], -after[name]["warnings"], name)
    )
    lines += [
        "",
        "## Totals",
        "",
        *totals,
        "",
        "## Most reported findings after",
        "",
        *[
            f"- {name.replace(chr(10), ' ')}: {after[name]['critical']} critical, "
            f"{after[name]['warnings']} warning(s)"
            for name in worst[:3]
        ],
        "",
        "Review the per-document reports for page-level findings and manually verified "
        "references for accuracy, table structure and reading order.",
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path, help="baseline batch manifest")
    parser.add_argument("candidate", type=Path, help="candidate batch manifest")
    args = parser.parse_args()
    try:
        baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
        candidate = json.loads(args.candidate.read_text(encoding="utf-8"))
        output = compare(baseline, candidate)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.error(str(exc))
    print(output, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
