# PDF to Markdown Converter (`pdfmd`)

Convert PDFs from a Google Drive folder, or from your own computer, into clean
Markdown, with a **conversion quality report** for every document.

> **pdfmd has read/write access to Google Drive.** It requests the full `drive`
> OAuth scope. All converted Markdown files and quality reports are written to your
> local filesystem; with `--upload` they are also uploaded to an `output` subfolder
> next to each PDF in Drive.

## Features

- Structured Markdown: headings, paragraphs, bullet/numbered lists, tables, links,
  special characters, multi-column reading order.
- One quality report per PDF: issues with page, excerpts, severity, recovery status
  and a recommended fix; final assessment *Passed*, *Passed with warnings*,
  *Failed quality checks* or *Processing failed*.
- Automatic recovery: column-aware re-extraction, pdfplumber fallback, hyperlink
  re-attachment, optional **local** Tesseract OCR for scanned pages and text
  in figures, in the language of the document.
- Safe local output: atomic paired writes, overwrite protection, deterministic
  duplicate-name handling, path-traversal protection, temp-file cleanup.
- Optional idempotent Drive upload: the verified Markdown/report pair is created
  or updated in an `output` folder next to each source PDF.
- Diagnostics: `pdfmd health`, `pdfmd capabilities`, `pdfmd test` (offline self-test).

## Install

Requires Python 3.12 or 3.13 (3.14+ is not supported yet). Tesseract is optional (only for `--ocr`); install its data
for the languages of your documents, for example Swedish. See `docs/installation.html`.

```bash
git clone https://github.com/peter-thorngren/pdf-to-markdown-converter.git
cd pdf-to-markdown-converter
python -m venv .venv
source .venv/bin/activate   # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -e ".[ocr]"        # or ".[dev]" for development
pdfmd test
```

## Use

```bash
# Local PDF: no Google account, no network
pdfmd convert-file --input "/path/to/document.pdf"
pdfmd convert-file --input ./pdfs --recursive --output ./md
pdfmd convert-file --input scan.pdf --ocr           # read scanned pages and figures

# Google Drive folder (one-time OAuth setup: docs/configuration.html)
pdfmd auth login
pdfmd convert --folder FOLDER_ID_OR_URL
pdfmd convert --folder FOLDER_ID --output "/Users/me/Documents/ConvertedPDFs" --recursive
pdfmd convert --folder FOLDER_ID --dry-run          # preview, no downloads or conversion output
pdfmd convert --folder FOLDER_ID --upload           # also upload Markdown to <PDF folder>/output in Drive

# Diagnostics
pdfmd health [--network]
pdfmd capabilities
pdfmd config show
pdfmd auth status
pdfmd version
```

Common options: `--output`, `--recursive`, `--overwrite`, `--ocr`, `--ocr-language`, `--dry-run`,
`--verbose`, `--json`, `--keep-pdfs` and `--upload` (Drive only).
Exit codes: 0 ok, 1 documents failed/partial or upload failed, 2 usage/config, 3 auth, 4 Drive access,
5 local output, 130 interrupted.

## Output

```
output/
├── Annual_Report/
│   ├── converted/Annual_Report.md
│   └── reports/Annual_Report_conversion_report.md
└── manifests/batch-<timestamp>.json
```

Each PDF gets a folder named after its sanitized filename. Duplicate names get a stable
suffix from the Drive file ID (`Annual_Report_a1b2c3/`).
Existing files are never overwritten without `--overwrite`. See
[`examples/sample-output/`](examples/sample-output/) for a real converted file and report.
Successful and partial conversions write both files; failed conversions write only a
report when possible, never a misleading converted file. Partial files carry a warning banner.
With Drive conversion, `--upload` copies only the verified Markdown/report pair;
for failed conversions it copies only the verified report. Manifests, logs and retained
PDFs remain local. The two Drive files are uploaded separately, not as an atomic remote pair.

## Documentation

Open [`docs/index.html`](docs/index.html) in a browser (works offline). Pages:
installation, getting started, configuration, in-depth OAuth client/authentication setup, CLI reference,
architecture, conversion, quality reports, local output, testing, troubleshooting.

Project knowledge: [`KNOWLEDGE.md`](KNOWLEDGE.md). Rules for AI agents: [`AGENTS.md`](AGENTS.md).

## Development

```bash
pip install -e ".[dev]"
ruff check src tests scripts && ruff format --check src tests scripts
mypy
pytest --cov=pdfmd --cov-fail-under=85
python scripts/build_docs.py --check && python scripts/check_docs.py
python scripts/check_secrets.py
```

## Licence

AGPL-3.0-or-later (PyMuPDF, a core dependency, is AGPL-licensed). See [LICENSE](LICENSE).
