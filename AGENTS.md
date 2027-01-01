# Instructions for AI coding agents

These rules are **non-negotiable**. Read `KNOWLEDGE.md` before changing anything.

## Invariants you must preserve

1. **Google Drive access is read/write.** The app uses the raw `googleapiclient`
   Drive v3 service with no allow-list. Code that writes, moves, shares or deletes
   Drive items must be deliberate, reviewed and covered by mocked tests; never
   delete or trash Drive items without an explicit user request.
2. **Only the `drive` scope.** `config.DRIVE_SCOPES` must stay
   `("https://www.googleapis.com/auth/drive",)` and must not become configurable.
3. **Tokens with other scopes are rejected** (`drive/auth.py::_check_scopes`).
4. **All output is written locally first.** Converted Markdown, reports, manifests and
   logs are written under the local output directory. The only remote copy is the
   opt-in `--upload` of the verified Markdown pair (or only the verified failure report)
   to the configured Drive subfolder (default `output`) next to the source PDF
   (`drive/uploader.py`). No other cloud storage, no external
   document-processing or AI APIs, no telemetry. OCR stays local.
5. **Two files per successful or partial conversion**, written as a pair through
   `output.writer` (atomic, overwrite-protected). Failed conversions write only a
   report when possible, through the same writer. Never write output files directly.
6. **No misleading output.** Never write a converted file for a failed conversion;
   partial conversions must carry the partial banner and `Failed quality checks`.
7. **Never commit secrets or personal documents**: credentials, tokens, `.env`,
   `output/`, downloaded PDFs, logs. Only synthetic fixtures may be committed.
8. `conversion/`, `quality/` and `output/` must not import `pdfmd.drive` or Google libraries.

## Workflow

```bash
pip install -e ".[dev]"
ruff check src tests scripts && ruff format --check src tests scripts
mypy
pytest --cov=pdfmd --cov-fail-under=85
pdfmd test
python scripts/build_docs.py --check && python scripts/check_docs.py
python scripts/check_secrets.py
```

* Do not claim tests pass unless you ran them and saw them pass.
* Never skip, delete or weaken the Drive scope tests in
  `tests/integration/test_drive.py` or the security tests.
* New detectors: add to `quality/detectors.py::PAGE_DETECTORS`, give the category a
  recommendation in `quality/recommendations.py`, and add a test.
* Docs: edit fragments in `docs/_src/`, then run `python scripts/build_docs.py`.
  Do not edit `docs/*.html` directly.
* Regenerate fixtures with `python tests/fixtures/generate_fixtures.py` (synthetic only).
* Update `KNOWLEDGE.md` (decisions, limitations, development history) with every
  meaningful change.
