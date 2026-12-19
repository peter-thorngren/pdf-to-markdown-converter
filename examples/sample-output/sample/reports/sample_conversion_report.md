---
document_type: pdfmd-conversion-report
pdfmd_source_key: 1e9891b1998d01e6
assessment: "Passed"
generated: "2026-12-16T19:54:37+00:00"
---

# Conversion Quality Report: sample.pdf

**Final assessment: Passed**

## Document Information

| Field | Value |
|---|---|
| Original PDF filename | sample.pdf |
| Source location | sample.pdf |
| Google Drive file ID | n/a (local file) |
| Processing timestamp | 2026-12-16T19:54:37+00:00 |
| Page count | 3 |
| Extraction method | pymupdf4llm |
| OCR status | Disabled |
| Application version | pdfmd 1.0.0 |
| Local converted file | ./sample-output/sample/converted/sample.md |
| Local report file | ./sample-output/sample/reports/sample_conversion_report.md |
| Processing time | 0.82 s |

## Conversion Summary

| Field | Value |
|---|---|
| Pages processed | 3 |
| Pages with detected issues (warnings or critical) | 0 |
| Number of issues | 1 |
| Critical issues | 0 |
| Warnings | 0 |
| Informational findings | 1 |
| Conversion completeness | complete |

## Detailed Findings

### Q001 · 🔵 Info · Missing links

| Field | Value |
|---|---|
| Issue identifier | Q001 |
| Severity | info |
| Page | 1 |
| Problem category | Missing links |
| Automatic recovery | Recovered automatically |

**Description:** 2 hyperlink(s) dropped by the primary engine were re-attached to their anchor text.

**Converted content excerpt:** `https://example.com/pdfmd/docs, https://example.org/faq`

**Recommended action:** Add the listed hyperlinks to the converted file at the matching anchor text. No action needed unless the anchor text is ambiguous.

## Review Checklist

- [ ] Spot-check the converted file against the original PDF.
- [ ] Confirm headings, lists and tables match the original structure.

## Final Assessment

**Passed**

No problems were detected. A light review is still recommended.

### Limitations of automated verification

Automated verification compares the converted Markdown with the PDF's own text layer and with an independent parser (pdfplumber). It can detect missing words, lost tables, missing links, undecodable characters, scanned pages and structural anomalies, but it **cannot** confirm that wording, numbers, table cell alignment, reading order or heading levels are semantically correct, and it cannot see content inside images. A result of *Passed* means no problems were detected, not that the conversion is guaranteed to be accurate. Review important documents against the original PDF.
