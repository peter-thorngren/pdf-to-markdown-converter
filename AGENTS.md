# Instructions for AI coding agents

These rules are **non-negotiable**. Read `KNOWLEDGE.md` before changing anything.

## Invariants you must preserve

1. **Google Drive is read-only input.** Never add code that uploads, creates,
   updates, copies, renames, moves, trashes or deletes Drive files or folders, or
   changes permissions. Never use `MediaFileUpload`/`MediaIoBaseUpload`.
2. **Only the `drive.readonly` scope.** `config.DRIVE_SCOPES` must stay
   `("https://www.googleapis.com/auth/drive.readonly",)` and must not become configurable.
3. **Keep the `ReadOnlyDriveService` allow-list** (`files().list/get/get_media`).
   Do not bypass it by using the raw `googleapiclient` service.
4. **All output is local.** Converted Markdown, reports, manifests and logs are
   written only under the local output directory. No cloud storage, no external
   document-processing or AI APIs, no telemetry. OCR stays local.
5. **Two files per processed PDF**, written as a pair through `output.writer`
   (atomic, overwrite-protected). Never write output files directly.
6. **No misleading output.** Never write a converted file for a failed conversion;
   partial conversions must carry the partial banner and `Failed quality checks`.
7. **Never commit secrets or personal documents**: credentials, tokens, `.env`,
   `output/`, downloaded PDFs, logs. Only synthetic fixtures may be committed.
8. `conversion/`, `quality/` and `output/` must not import `pdfmd.drive` or Google libraries.

## Workflow

```bash
pip install -e ".[dev]"
ruff check src tests && ruff format --check src tests
mypy
pytest --cov=pdfmd --cov-fail-under=85
pdfmd test
python scripts/build_docs.py --check && python scripts/check_docs.py
python scripts/check_secrets.py
```

* Do not claim tests pass unless you ran them and saw them pass.
* Never skip, delete or weaken the Drive isolation tests in
  `tests/integration/test_drive.py` or the security tests.
* New detectors: add to `quality/detectors.py::PAGE_DETECTORS`, give the category a
  recommendation in `quality/recommendations.py`, and add a test.
* Docs: edit fragments in `docs/_src/`, then run `python scripts/build_docs.py`.
  Do not edit `docs/*.html` directly.
* Regenerate fixtures with `python tests/fixtures/generate_fixtures.py` (synthetic only).
* Update `KNOWLEDGE.md` (decisions, limitations, development history) with every
  meaningful change.
