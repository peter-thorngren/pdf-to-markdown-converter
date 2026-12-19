# pdfmd Project Knowledge

> **Core rule:** Google Drive is a **read-only input source**. All converted Markdown
> files and quality reports are written **exclusively to the local filesystem**. The
> application contains no functionality that uploads, creates, modifies, renames,
> moves, shares or deletes anything in Google Drive. The only network traffic at
> runtime is Google OAuth and reading/downloading source PDFs.

This file is the persistent knowledge base for the project. Keep it current when
behaviour, decisions or limitations change.

## 1. Project overview

`pdfmd` (PDF to Markdown Converter) is a Python 3.12+ CLI that converts PDFs from a
user-specified Google Drive folder (or the local disk) into Markdown. For every
processed PDF it writes two local files:

1. `output/<name>/converted/<name>.md`: the converted content, with provenance front matter.
2. `output/<name>/reports/<name>_conversion_report.md`: a quality report with findings,
   excerpts, recovery status and recommended corrections.

Version: 1.0.0. Licence: AGPL-3.0-or-later (required by the PyMuPDF dependency).

## 2. Application architecture

```
cli.py ──► pipeline.BatchProcessor ──► Fetcher (LocalFetcher | drive.DriveFetcher)
                    │                         │
                    │                         └─► drive.client (ReadOnlyDriveService proxy)
                    ├─► conversion.engine.convert_pdf ─► extractor / ocr / markdown
                    │                                └─► quality.analyzer ─► detectors
                    ├─► quality.report (render report / failure report)
                    └─► output.writer (paired atomic writes) ─► output.naming / directories
```

* `conversion/`, `quality/` and `output/` never import Drive or Google modules
  (enforced by `tests/integration/test_drive.py::test_output_modules_never_import_drive`).
* `pipeline.Fetcher` is a protocol: a context manager yielding a local PDF path.
  `DriveFetcher` downloads into a private temp dir and deletes after verified output.
* Data models are Pydantic (`models.py`): `Issue`, `PageAnalysis`, `PageResult`,
  `ConversionResult`, `SourceDocument`, `DocumentResult`, `BatchSummary`.

## 3. Technology decisions

| Choice | Reason |
|---|---|
| PyMuPDF4LLM 2.x (layout mode) | Best structural Markdown (headings, lists, tables) among maintained options; fast; local. |
| PyMuPDF4LLM legacy mode | Its column detection fixes reading order on some multi-column pages where layout mode interleaves columns. Used only as recovery. |
| pdfplumber | Independent parser (pdfminer.six) for cross-checking tables and recovering text. MIT. |
| Tesseract via pytesseract | Mature, local, offline OCR with per-word confidence. Optional extra. |
| Typer + Rich | Typed CLI, good help output and progress bars. |
| Pydantic Settings | Typed config with TOML, env, `.env` and CLI override layering. |
| google-api-python-client + google-auth-oauthlib | Official Drive v3 client and installed-app OAuth flow. |
| hatchling, Ruff, mypy (strict), pytest, pytest-cov | Modern, fast toolchain. |

Considered and not used: `marker`/`nougat`/`docling` (heavy ML models, GPU/large
downloads), cloud OCR/AI services (forbidden without authorisation).

PyMuPDF is AGPL-3.0; therefore pdfmd is AGPL-3.0-or-later. A commercial PyMuPDF
licence from Artifex would be needed for closed-source distribution.

## 4. Google Drive read-only design

* Only scope: `https://www.googleapis.com/auth/drive.readonly` (constant
  `config.DRIVE_SCOPES`, not configurable). `drive.file` cannot see existing files;
  `drive.metadata.readonly` cannot download, so this is the minimum workable scope.
* Stored tokens with any other scope are rejected (`drive/auth.py::_check_scopes`).
* `ReadOnlyDriveService` allow-list proxy exposes only `files().list`, `files().get`,
  `files().get_media`; everything else raises `ReadOnlyViolationError`.
* Tests: AST scan of `src/` for upload/write primitives, proxy rejection tests, and a
  full mocked batch asserting only read calls were issued.
* Folder IDs and URLs (`/folders/<id>`, `/u/N/folders/<id>`, `open?id=<id>`) accepted.
  Shortcuts to PDFs and folders are followed; cycles are prevented; Google-native
  files (Docs, Sheets) are ignored.
* Retries: exponential backoff (1, 2, 4, 8… s, max 32 s, +≤10% jitter) for 408/429/5xx,
  403 rate-limit reasons, connection/timeout/SSL errors. Max attempts = `max_retries`.

## 5. Local output architecture

```
output/
├── <stem>/
│   ├── converted/   <stem>.md
│   └── reports/     <stem>_conversion_report.md
├── manifests/   batch-<UTC timestamp>.json   (metadata only)
├── logs/        pdfmd.log                     (only if write_log_file)
└── downloads/   retained PDFs                 (only with --keep-pdfs)
```

* Default `./output` (relative to cwd), overridable with `--output`/config/env.
* Paired atomic write (`output/writer.py`): temp files in target dirs → fsync →
  backup existing → `os.replace` → on failure restore backups and delete temps.
* Free-space check (needed × 2 + 5 MB), writability probe, traversal guard
  (`ensure_within`), verification read-back of `pdfmd_source_key` before cleanup.
* Each source PDF has its own output folder. The converted Markdown and report are
  stored in the configured `converted_subdir` and `reports_subdir` within that folder.
* Existing outputs: skipped unless `--overwrite` (decided before download). With
  overwrite, both files are replaced; if the new run produces no converted file, the
  stale one is removed. Files without our source key (or another source's key) are
  never overwritten; a disambiguated name is used instead.

## 6. Configuration reference

Precedence: CLI > `PDFMD_*` env > `.env` > TOML (`--config`, `PDFMD_CONFIG_FILE`,
`./pdfmd.toml`, `<user config dir>/pdfmd/config.toml`) > defaults.

| Key | Default |
|---|---|
| output_dir | `./output` |
| converted_subdir / reports_subdir / manifests_subdir / logs_subdir | `converted` / `reports` / `manifests` / `logs` |
| temp_dir | system temp |
| recursive / overwrite / ocr / retain_downloads | `false` |
| ocr_language / ocr_dpi | `eng` / `300` |
| log_level | `INFO` |
| write_log_file / write_manifest | `false` / `true` |
| page_markers / include_headers_footers | `true` / `true` |
| max_retries | `5` |
| credentials_file / token_file | `<user config dir>/credentials.json` / `token.json` |

`pdfmd config show` prints values; credentials are shown only as path + present/missing.

## 7. Conversion pipeline

1. Download (Drive only) → 2. Examine (PyMuPDF: text layer, images & coverage,
drawings, URI links + anchor text, fonts, column blocks, heading/footnote candidates
from font sizes) → 3. Extract (PyMuPDF4LLM layout mode, `use_ocr=False`) →
4. Validate (word coverage vs text layer; column order via 8-word unique probes and
longest increasing subsequence) → 5. Recover (OCR for image-only pages if `--ocr`;
pdfplumber when coverage < 90% and clearly better; legacy column mode when order is
wrong and coverage not worse; link re-attachment by exact anchor text) → 6. Report →
7. Save → 8. Clean up.

Post-processing (`conversion/markdown.py`): strip bold inside headings, blank lines
around headings, `- 1 Item` → `1. Item` for sequential runs, tight lists, ligature
expansion. Page markers `<!-- pdfmd:page N -->`. OCR/pdfplumber text is preceded by
an HTML comment naming the method.

## 8. Quality-assessment methodology

13 page detectors + 1 document detector (`quality/detectors.py`): page errors,
scanned page/OCR uncertainty, missing text, empty page, headings, tables (lost /
complex), reading order, links, special characters, math, images, diagrams,
footnotes, heading hierarchy. Thresholds: coverage warn < 0.90, critical < 0.60;
OCR mean confidence warn < 85, critical < 60, low-confidence word < 60.

Classification (`quality/analyzer.py::classify`): any critical → *Failed quality
checks*; any warning → *Passed with warnings*; else *Passed*. Exceptions →
*Processing failed*. Outcome: no extracted words → `failed` (no converted file);
critical issues → `partial` (banner in converted file); else `complete`.
A completed extraction is never automatically "accurate"; reports state the limits.

## 9. Output naming conventions

`sanitize_stem`: drop `.pdf`, NFC, replace `<>:"/\|?*` and control chars, remove `..`,
collapse whitespace/underscores to `_`, trim `._-`, prefix Windows reserved names
with `_`, max 120 chars, fallback `document`. Collisions within a batch (casefolded)
→ every member gets its own folder with `_<sha256(source_id)[:6]>` appended.
`source_id` = `gdrive:<fileId>` or `local:<absolute posix path>`. Front matter stores `pdfmd_source_key`
= `sha256(source_id)[:16]` (no local paths leak into files).

## 10. Error handling

Stage-specific exceptions (`utils/errors.py`): `DriveError` family (auth 3,
access 4), `DownloadError`, `ConversionError`, `QualityCheckError`, `OutputError`
family (5). Batch continues on per-document failures; failure reports are written
when possible; completed outputs are never removed by later failures. CLI exit codes:
0 ok, 1 documents failed/partial, 2 usage/config, 3 auth, 4 Drive, 5 output, 130 interrupt.

## 11. Security decisions

* Read-only scope; allow-list proxy; no upload code; tests enforce it.
* Tokens stored in user config dir with 0600 (dir 0700), atomic write; never in repo.
* Log redaction filter for tokens/secrets; `config show` never prints secrets.
* No document content sent anywhere; OCR is local; `pdfmd test` blocks sockets.
* Temp downloads in `mkdtemp` (0700), deleted after verified output and on errors.
* `.gitignore` excludes credentials, tokens, `.env`, `/output/`, downloads, logs and
  all PDFs except synthetic fixtures; `scripts/check_secrets.py` runs in tests and CI.
* Manifests contain metadata only (names, paths, counts), never document text.

## 12. Testing strategy

* `pytest` suite: unit, integration (conversion regression, pipeline/filesystem,
  Drive mocks + isolation, OAuth), CLI, docs/security. Coverage target ≥ 85%
  (CI `--cov-fail-under=85`); measured 95% at v1.0.0 (2026-12-16, 254 tests).
* Fixtures are synthetic, generated by `tests/fixtures/generate_fixtures.py`
  (reportlab + PyMuPDF). `sample.pdf` is copied into `src/pdfmd/resources/`.
* OCR tests are marked `ocr` and auto-skip if Tesseract is missing.
* Drive is never contacted in tests; `tests/fakes.py` provides an in-memory API.
* `pdfmd test` is the user-facing offline self-test (18 checks).

## 13. Known limitations

* **Live Google Drive was not exercised during development** (no credentials in the
  build environment). The Drive layer is covered by mocked tests only; run
  `pdfmd auth login` and `pdfmd health --network` to verify against a real account.
* Images and vector diagrams are detected and reported, not extracted or described.
* Math is kept as flattened text, not LaTeX.
* OCR text has no layout (headings/tables) and quality depends on scan quality.
* Heading, footnote and column detection are heuristics; tables are cross-checked
  only when pdfplumber can see ruling lines.
* Nested list depth depends on PyMuPDF4LLM's indentation detection.
* Shortcut targets carry no size metadata, so their download size cannot be verified.
* Password-protected PDFs are not supported (reported as processing failures).
* Windows/macOS are covered by CI; local development used Linux.

## 14. Troubleshooting

See `docs/troubleshooting.html`. Most common: missing OAuth client file (save
Desktop client JSON at `pdfmd config show` path), expired testing-mode refresh
tokens (re-run `pdfmd auth login`), scanned pages (`--ocr --overwrite`), skipped
documents (`--overwrite`).

## 15. Development history

* 2026-12-16: v1.0.0 built from specification v1.1 (local-only output
  architecture). Phases: environment inspection, local pipeline, quality reports,
  local output, Drive integration, CLI/diagnostics, tests, docs, CI, delivery.
  Notable findings: PyMuPDF4LLM 2.2 layout mode drops hyperlinks (added anchor-text
  re-attachment) and can interleave columns (added legacy column-mode recovery);
  generic `Symbol` font removed from math-font heuristics (used for bullets).
* 2026-12-19: Grouped each PDF's Markdown and quality report in its own output
  folder while preserving configurable `converted/` and `reports/` subfolders.

## 16. Future improvements

* Optional image extraction to `output/<stem>/converted/<stem>_images/` with alt-text placeholders.
* LaTeX reconstruction for math (local models only, opt-in).
* Incremental Drive sync using `modifiedTime` to re-convert only changed files.
* Parallel processing with a bounded worker pool.
* Support for password-protected PDFs via a prompt or keyring.
* HTML rendering of quality reports; aggregate batch report.
