# pdfmd Project Knowledge

> **Core rule:** pdfmd has **read/write access** to Google Drive (full `drive`
> scope). All converted Markdown files and quality reports are written to the
> **local filesystem**. With `--upload` (`drive_upload`), they are also uploaded to an
> `output` subfolder next to each source PDF in Drive; otherwise a run only lists and
> downloads source PDFs. The only network traffic at runtime is Google OAuth and Drive API calls.

This file is the persistent knowledge base for the project. Keep it current when
behaviour, decisions or limitations change.

## 1. Project overview

`pdfmd` (PDF to Markdown Converter) is a Python 3.12/3.13 CLI that converts PDFs from a
user-specified Google Drive folder (or the local disk) into Markdown. For every
successful or partial conversion it writes two local files:

1. `output/<name>/converted/<name>.md`: the converted content, with provenance front matter.
2. `output/<name>/reports/<name>_conversion_report.md`: a quality report with findings,
   excerpts, recovery status and recommended corrections.

Failed conversions write only a report when possible, through the same paired writer.
Partial converted files carry a warning banner and *Failed quality checks*.

Version: 1.0.0. Licence: AGPL-3.0-or-later (required by the PyMuPDF dependency).

## 2. Application architecture

```
cli.py ──► pipeline.BatchProcessor ──► Fetcher (LocalFetcher | drive.DriveFetcher)
                    │                         │
                    │                         └─► drive.client (Drive v3 service)
                    ├─► conversion.engine.convert_pdf ─► extractor / cleanup / ocr* / markdown
                    │                                └─► quality.analyzer ─► detectors
                    ├─► quality.report (render report / failure report)
                    ├─► output.writer (paired atomic writes) ─► output.naming / directories
                    └─► drive.uploader (optional verified-pair upload)
```

* `conversion/`, `quality/` and `output/` never import Drive or Google modules
  (enforced by `tests/integration/test_drive.py::test_output_modules_never_import_drive`).
* `pipeline.Fetcher` is a protocol: a context manager yielding a local PDF path.
  `DriveFetcher` downloads into a private temp dir and disposes the PDF after local
  processing (also on errors), before upload. The per-run directory is cleaned up at batch end.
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

## 4. Google Drive access design

* Only scope: `https://www.googleapis.com/auth/drive` (full read/write; constant
  `config.DRIVE_SCOPES`, not configurable). Chosen by the project owner on 2026-12-19
  over `drive.readonly` + `drive.file`, which would only allow writing files the app
  itself created.
* Stored tokens with any other scope, including old `drive.readonly` tokens, are
  rejected (`drive/auth.py::_check_scopes`); users must log out and log in again.
* `build_service` returns the raw `googleapiclient` Drive v3 service; there is no
  allow-list proxy, so any Drive API method can be called.
* Tests: scope constant, scope rejection, and a full mocked batch asserting that a
  conversion run without `--upload` only issues read calls.
* Upload (`drive/uploader.py`, opt-in via `--upload`/`drive_upload`): after the local
  pair is written and verified, both files go to `<PDF's Drive folder>/<drive_output_folder>/`
  (default `output`), flat, using the local file names. `SourceDocument.drive_parent_id`
  is the folder the PDF (or the shortcut to it) sits in. The output folder is looked up
  by name + folder MIME type and created if missing (cached per run). An existing file
  with the same name is updated (`files().update`), never duplicated. Skipped
  documents are not uploaded; failure reports are. Upload errors never touch local
  output; they set `DocumentResult.upload_error` and make the exit code 1. Uploads
  are separate API calls, not a remote transaction: one file can change before
  the other fails. Report-only uploads never delete stale remote converted files.
  Drive
  query strings escape `\` and `'` (`client._quote`). The relative report link in the
  converted Markdown points at the local layout and does not resolve in Drive.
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
* Paired write (`output/writer.py`): temp files in target dirs → fsync →
  backup existing → individual atomic `os.replace` calls → on write errors attempt
  to restore backups and delete temps. Not a single crash-proof filesystem transaction.
* Free-space check (needed × 2 + 5 MB), writability probe, traversal guard
  (`ensure_within`), verification read-back of `pdfmd_source_key` before cleanup.
* Each source PDF has its own output folder. The converted Markdown and report are
  stored in the configured `converted_subdir` and `reports_subdir` within that folder.
* Existing outputs: skipped unless `--overwrite` (decided before download). With
  overwrite, both files are replaced; if the new run produces no converted file, the
  stale one is removed, except after a failed download, which keeps the earlier pair. Files without our source key (or another source's key) are
  never overwritten; a disambiguated name is used instead.

## 6. Configuration reference

Precedence: CLI > `PDFMD_*` env > `.env` > TOML (`--config`, `PDFMD_CONFIG_FILE`,
`./pdfmd.toml`, `<user config dir>/config.toml`) > defaults. The user config
directory already includes `pdfmd`. Relative paths resolve from cwd, not the TOML
file's location; `~` is expanded in configured paths.

| Key | Default |
|---|---|
| output_dir | `./output` |
| converted_subdir / reports_subdir / manifests_subdir / logs_subdir | `converted` / `reports` / `manifests` / `logs` |
| temp_dir | system temp |
| recursive / overwrite / ocr / retain_downloads / drive_upload | `false` |
| drive_output_folder | `output` |
| ocr_language / ocr_dpi / tesseract_cmd | `auto` / `300` / search PATH and usual Windows folders |
| log_level | `INFO` |
| write_log_file / write_manifest | `false` / `true` |
| page_markers / include_headers_footers | `true` / `true` |
| max_retries | `5` |
| credentials_file / token_file | `<user config dir>/credentials.json` / `token.json` |

`pdfmd config show` prints values; credentials are shown only as path + present/missing.
Dry runs suppress file logging, download temp setup, conversion, manifests and uploads.
They do not require a working primary conversion engine. Drive discovery still uses
OAuth/Drive APIs and may refresh and save an expired cached token.

## 7. Conversion pipeline

1. Download (Drive only) → 2. Examine (PyMuPDF: text layer, images & coverage,
drawings, URI links + anchor text, fonts, column blocks, heading/footnote candidates
from font sizes) → 3. Extract (PyMuPDF4LLM layout mode, `use_ocr=False`) →
4. Validate (word coverage vs text layer; column order via 8-word unique probes and
longest increasing subsequence) → 5. Recover (OCR for image-only and undecodable pages, and for figures, if `--ocr`;
pdfplumber when coverage < 90% and clearly better; legacy column mode when order is
wrong and coverage not worse; the PDF text layer instead of pdfplumber on rotated pages;
links on the wrong text are unwrapped, then every link is attached to its exact anchor text,
using the preceding words to pick between repeated anchors; table rows split by a literal `|`
are escaped when pdfplumber confirms the cells) → 6. Report →
7. Save and verify → 8. Dispose downloaded PDF → 9. Optional upload.

Post-processing (`conversion/markdown.py`): strip bold inside headings, blank lines
around headings, `- 1 Item` → `1. Item` for sequential runs, tight lists, ligature
expansion. `conversion/cleanup.py` then repairs what needs the text layer as a reference:
hyphens at line ends, merged list items, contents pages, false highlights, wrapped cells and
running headers. `conversion/markup.py` repairs bold marks, headings, divided table headers and
columns flattened to a paragraph; `markdown.join_merged_cells` puts text that was cut at column
lines back into its merged cell. Pages with code blocks are left alone.
`conversion/fonts.py` runs before extraction: it adds missing `ToUnicode` entries for ligatures
named like `f_t` (in memory only), without which MuPDF drops letters.

OCR of a page (`ocr.recognise_page`): find ruled tables, erase their lines and print coloured
cells as dark on white (`ocr_image.find_grids`) → cut out pictures (`find_pictures`) → Tesseract
with Sauvola thresholding → turn the page and retry if confidence is below 65 → second sparse
pass, only if the page has coloured areas → bullets, bold print and doubtful list items from the
pixels → pictures on their own at 500 dpi. `ocr_layout.page_to_markdown` then places the words
in the cells of the grids and finds headings, lists, contents and running headers. Page markers `<!-- pdfmd:page N -->`. OCR/pdfplumber text is preceded by
an HTML comment naming the method.

## 8. Quality-assessment methodology

14 page detectors + 2 document checks (`quality/detectors.py`): page errors,
scanned page/OCR uncertainty, missing text, empty page, headings, tables (lost /
complex), reading order, links, special characters, math, images, diagrams,
footnotes, text in figures, heading hierarchy, missing OCR language data. Thresholds: coverage warn < 0.90, critical < 0.60;
OCR mean confidence warn < 85, critical < 60, low-confidence word < 60;
figure text warn < 75. A table is reported as complex only if the
Markdown lacks its rows or has a merged cell in the wrong place. Doubtful OCR words are a warning
from 5 words and 5% of the page.

Classification (`quality/analyzer.py::classify`): any critical → *Failed quality
checks*; any warning → *Passed with warnings*; else *Passed*. Exceptions →
*Processing failed*. Outcome: no extracted words → `failed` (no converted file);
critical issues → `partial` (banner in converted file); else `complete`.
A completed extraction is never automatically "accurate"; reports state the limits.

## 9. Output naming conventions

`sanitize_stem`: drop `.pdf`, NFC, replace `<>:"/\|?*` and control chars, remove `..`,
collapse whitespace/underscores to `_`, trim `._-`, prefix Windows reserved names
with `_`, max 80 chars and 200 bytes (the stem appears twice in each path; keep
the output root short because deeply nested paths can still exceed Windows limits),
fallback `document`. Collisions within a batch (casefolded)
→ every member gets its own folder with `_<sha256(source_id)[:6]>` appended.
`source_id` = `gdrive:<fileId>` or `local:<absolute posix path>`. Front matter stores `pdfmd_source_key`
= `sha256(source_id)[:16]` (the key contains no local path; reports separately
include source/output paths for diagnostics).

## 10. Error handling

Stage-specific exceptions (`utils/errors.py`): `DriveError` family (auth 3,
access 4), `DownloadError`, `ConversionError`, `QualityCheckError`, `OutputError`
family (5). Batch continues on per-document failures; failure reports are written
when possible; completed outputs are never removed by later failures. CLI exit codes:
0 ok, 1 documents failed/partial or upload failed (also failed health/self-test),
2 usage/config, 3 auth, 4 Drive, 5 output, 130 interrupt.

## 11. Security decisions

* Full read/write `drive` scope (owner decision, 2026-12-19); no allow-list proxy.
  The app can modify or delete any Drive file the account can reach, so code that
  writes to Drive needs careful review.
* Tokens stored in user config dir with 0600 (dir 0700), atomic write; never in repo.
* Log redaction filter for tokens/secrets; `config show` never prints secrets.
* OCR is local; no external OCR/AI services or telemetry. Opt-in Drive uploads contain
  document text, excerpts and local output paths in reports; other output stays local.
  `pdfmd test` blocks sockets.
* Temp downloads in `mkdtemp` (0700 where supported), disposed after local processing
  and on errors. Retention/removal errors are logged; hard termination or filesystem
  errors can leave temporary files.
* `.gitignore` excludes credentials, tokens, `.env`, `/output/`, downloads, logs and
  all PDFs except synthetic fixtures; `scripts/check_secrets.py` runs in tests and CI.
* Manifests contain metadata only (names, paths, counts), never document text.

## 12. Testing strategy

* `pytest` suite: unit, integration (conversion regression, pipeline/filesystem,
  Drive mocks + scope checks, OAuth), CLI, docs/security. Coverage target ≥ 85%
  (CI `--cov-fail-under=85`); measured 96% on 2026-12-30 (402 passed on Linux
  with Tesseract 5.3 and Swedish data).
* Fixtures are synthetic, generated by `tests/fixtures/generate_fixtures.py`
  (reportlab + PyMuPDF). `sample.pdf` is copied into `src/pdfmd/resources/`.
* OCR tests are marked `ocr` and auto-skip if Tesseract is missing; `ocr_swe` tests also need
  the Swedish language data. CI installs both on Linux only.
* Drive is never contacted in tests; `tests/fakes.py` provides an in-memory API.
* `pdfmd test` is the user-facing offline self-test (18 checks).

## 13. Known limitations

* Automated tests use fully mocked Drive APIs, so live account, sharing, consent and
  Drive-policy behaviour is not exercised in CI. A live read/download/conversion/
  upload run was verified on 2026-12-19; `pdfmd health --network` tests general Drive
  connectivity only, not a selected folder's read/write permissions.
* Images and vector diagrams are detected and reported, not extracted or described.
* Math is kept as flattened text, not LaTeX.
* OCR rebuilds headings, lists, contents, bold print and tables from the image and word positions.
  Tables without ruled lines need clear columns. Markdown has no merged cells: the text stands in
  the first position. Italics and links are lost, and quality depends on the scan.
* Small scanned forms and charts with sideways text are read poorly and reported.
* Labels on maps and photographs are often incomplete. Figures on rotated pages are not read.
* Heading, footnote and column detection are heuristics; tables are cross-checked
  only when pdfplumber can see ruling lines.
* Nested list depth depends on PyMuPDF4LLM's indentation detection.
* Shortcut targets carry no size metadata, so their download size cannot be verified.
* Password-protected PDFs are not supported (reported as processing failures).
* Windows/macOS are covered by CI; local development used Linux.
* Python 3.14+ is not supported: `onnxruntime` (needed by PyMuPDF4LLM 2.1+) has no wheel there,
  and pip then silently installs the empty `pymupdf4llm` 2.0 placeholder.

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
* 2026-12-19: Switched Drive access from read-only to read/write: scope changed from
  `drive.readonly` to `drive`; removed the `ReadOnlyDriveService` allow-list proxy,
  `ReadOnlyViolationError` and the source-scan tests that forbade write/upload calls.
  Existing tokens must be re-created with `pdfmd auth logout` + `pdfmd auth login`.
  At this point the newly granted write capability was not yet exposed by a product workflow.
* 2026-12-19: Added optional upload of converted Markdown and reports to an `output`
  subfolder next to each PDF in Drive (`--upload`, `drive_upload`,
  `drive_output_folder`); new `tests/integration/test_upload.py`.
* 2026-12-19: Audited the README, configuration example and generated documentation
  against the read/write Drive implementation. Clarified save-before-upload ordering,
  idempotent flat uploads, local-only manifests/logs/downloads, and partial OCR limitations.
* 2026-12-19: Added a dedicated OAuth client guide covering Desktop client creation,
  consent, localhost callbacks, client/token file roles, refresh behaviour, Drive use,
  headless login, security, revocation and common authentication diagnostics. The docs
  now distinguish the installed OAuth flow from unsupported service-account/API-key clients.
* 2026-12-28: Full application test. Fixed: links attached to a whole paragraph or the wrong
  words (PyMuPDF4LLM 2.3 now emits links itself); `|` inside table cells; `#` comments in code
  treated as headings; sideways text on rotated pages; long or multi-line PDF titles; long
  non-Latin file names; blank documents reported as "Passed"; earlier output lost when an
  `--overwrite` download failed; raw tracebacks for offline token refresh, denied consent and
  truncated PDFs; crash when output is redirected on Windows; `~` in configured paths;
  contradictory upload entry in `pdfmd capabilities`. Stem limit reduced from 120 to 80, so
  documents with longer names get a new output folder when converted again.
  Regression tests: `tests/integration/test_regressions.py`.

* 2026-12-30: Better Swedish conversion and OCR, tested on a 335-page Swedish handbook (not in the
  repository: public repo, no personal documents). Measured on 14 of its pages rendered as images,
  words recovered: `eng` 65% (no word with å/ä/ö right), `swe` 92%, `swe+eng` 90%, `swe` with
  Sauvola thresholding (`thresholding_method=2`, Tesseract 5+) 99%. Hence `ocr_language = auto`,
  one language at a time, and Sauvola for pages. `tessdata_best` was slower and no better, and
  300 dpi was best. Pages get a second Otsu pass for light text on dark areas. Figures need
  500 dpi and three merged readings. OCR text is laid out from Tesseract's hOCR output.
  New modules `cleanup.py`, `ocr_jobs.py`, `ocr_layout.py`; new settings `--ocr-language` and
  `tesseract_cmd`. Handbook result: 1 critical / 180 warnings before, 0 / 42 after without OCR,
  0 / 31 with `--ocr`.
* 2026-12-30: Second round with six more Swedish handbooks (601 pages, more than half stored
  as images; not in the repository). With `--ocr`: 6 critical / 155 warnings before, 3 / 31 after,
  partly because the text is better and partly because the checks raise fewer false alarms.
  The 3 critical pages are forms whose small print cannot be read by eye either. A higher
  resolution did not help them. New modules `ocr_image.py` (ruled tables, pictures, bullets and
  bold print from the pixels), `markup.py` and `fonts.py`; numpy is now a direct dependency.
  Lessons: Tesseract skips or garbles text near ruled lines, so lines are erased first; it reads
  picture texture as letters and mixes it into nearby lines, so pictures are cut out first; it
  reads round bullets as `e`, `«` or `.`, so bullets are recognised by shape; it reports no bold,
  so stroke width is compared with the rest of the page. The second Otsu pass only runs on pages
  with coloured areas, which saves about half of the time on plain pages.
* 2026-12-31: On Python 3.15 pip installed the empty `pymupdf4llm` 2.0 placeholder (no
  `onnxruntime` wheel), so every page silently fell back to pdfplumber and `pdfmd test` failed
  12/18. Capped `requires-python` to `>=3.12,<3.14` and added `require_primary_engine()`, which
  makes `convert`, `convert-file`, `health` batches and `pdfmd test` fail fast with a clear
  message. Test: `tests/integration/test_regressions.py`.
* 2026-12-31: Recover a short native-text page from the PyMuPDF text layer when primary
  extraction loses every word, and flag it if recovery fails. Reports now include per-page
  extraction diagnostics and count missing word occurrences correctly. Text-layer overlap
  remains a heuristic, not an accuracy measure.
* 2026-12-31: Added `scripts/compare_benchmarks.py` to compare local batch manifests. It
  refuses different source sets, but cannot verify matching PDF contents, configuration or
  runtime conditions, and does not claim ground-truth accuracy.
* 2026-12-31: When primary extraction introduces critically corrupted characters, recover
  from the PDF text layer only if it is substantially cleaner and retains at least 90%
  of both native and primary-extraction words. The report warns that the plain-text fallback
  loses structure.
* 2027-01-01: Combined the two lines of work above. Lines read by OCR are put in before that
  check, so a page with one unreadable font keeps its structure. Without OCR, a text layer that
  gives wrong letters for unknown characters no longer counts as cleaner.
* 2027-01-01: Reconciled documentation, examples and agent rules with failed/report-only
  output, optional upload privacy, non-atomic remote uploads, download disposal order,
  rollback/crash limitations, config path resolution and CI behavior. Dry runs now avoid
  file logs and download temp setup and do not require the primary engine; OAuth refresh
  remains possible for Drive discovery. Health rejects Python versions outside 3.12/3.13
  and checks all required distributions. Failure reports are verified before upload.
  The HTML checker now validates the OAuth page as well as its links and anchors.

## 16. Future improvements

* Optional image extraction to `output/<stem>/converted/<stem>_images/` with alt-text placeholders.
* LaTeX reconstruction for math (local models only, opt-in).
* Incremental Drive sync using `modifiedTime` to re-convert only changed files.
* Parallel processing with a bounded worker pool.
* Support for password-protected PDFs via a prompt or keyring.
* HTML rendering of quality reports; aggregate batch report.
