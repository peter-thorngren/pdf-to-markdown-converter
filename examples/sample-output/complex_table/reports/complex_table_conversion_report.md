---
document_type: pdfmd-conversion-report
pdfmd_source_key: 10b3e89d027b272a
assessment: "Passed with warnings"
generated: "2026-12-16T19:54:38+00:00"
---

# Conversion Quality Report: complex_table.pdf

**Final assessment: Passed with warnings**

## Document Information

| Field | Value |
|---|---|
| Original PDF filename | complex_table.pdf |
| Source location | complex_table.pdf |
| Google Drive file ID | n/a (local file) |
| Processing timestamp | 2026-12-16T19:54:38+00:00 |
| Page count | 1 |
| Extraction method | pymupdf4llm |
| OCR status | Disabled |
| Application version | pdfmd 1.0.0 |
| Local converted file | ./sample-output/complex_table/converted/complex_table.md |
| Local report file | ./sample-output/complex_table/reports/complex_table_conversion_report.md |
| Processing time | 0.59 s |

## Conversion Summary

| Field | Value |
|---|---|
| Pages processed | 1 |
| Pages with detected issues (warnings or critical) | 1 |
| Number of issues | 1 |
| Critical issues | 0 |
| Warnings | 1 |
| Informational findings | 0 |
| Conversion completeness | complete |

Pages needing attention: 1

## Detailed Findings

### Q001 · 🟠 Warning · Complex table

| Field | Value |
|---|---|
| Issue identifier | Q001 |
| Severity | warning |
| Page | 1 |
| Content location | table 1 on page |
| Problem category | Complex table |
| Automatic recovery | Automatic recovery not possible |

**Description:** Table 1 has merged or irregular cells (2 empty cell positions); the Markdown version may misalign values.

**Original content excerpt:** `Product \| Sales \| \| Notes`

**Recommended action:** This table has merged or empty cells that Markdown cannot represent. Verify cell alignment manually; consider splitting it into simpler tables or adding a note.

## Review Checklist

- [ ] **Q001** (page 1, Complex table): This table has merged or empty cells that Markdown cannot represent. Verify cell alignment manually; consider splitting it into simpler tables or adding a note.
- [ ] Confirm headings, lists and tables match the original structure.

## Final Assessment

**Passed with warnings**

The document was converted, but the warnings above should be reviewed.

### Limitations of automated verification

Automated verification compares the converted Markdown with the PDF's own text layer and with an independent parser (pdfplumber). It can detect missing words, lost tables, missing links, undecodable characters, scanned pages and structural anomalies, but it **cannot** confirm that wording, numbers, table cell alignment, reading order or heading levels are semantically correct, and it cannot see content inside images. A result of *Passed* means no problems were detected, not that the conversion is guaranteed to be accurate. Review important documents against the original PDF.
