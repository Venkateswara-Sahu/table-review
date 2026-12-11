---
name: financial-pdf-to-excel
description: Extract financial tables from PDFs (10-K, 10-Q, annual reports, earnings releases, audit schedules, bank statements) into formula-driven Excel workbooks (.xlsx) with automated Decimal subtotal verification and PDF cell bounding-box provenance. Use when the user asks to convert a financial PDF to Excel, tie out or audit financial statement totals, extract multi-page accounting tables, or build an Excel model from a PDF report.
summary: Convert financial PDFs (10-Ks, annual reports, statements) into audit-ready Excel workbooks with live =SUM() formulas, automated vertical/grand/cross-footing subtotal checks, accounting number formatting, and cell-level PDF bounding-box provenance.
version: 1.0.0
tags:
  - finance
  - pdf
  - excel
  - accounting
  - audit
  - tables
keywords:
  - financial-pdf-to-excel
  - 10-k
  - 10-q
  - annual-report
  - financial-statements
  - excel-formulas
  - subtotal-verification
  - cross-footing
  - accounting-tables
  - openpyxl
  - pypdfium2
use_cases:
  - Convert 10-K and 10-Q income statements, balance sheets, and cash flow statements from PDF into formatted Excel workbooks with live =SUM() formulas
  - Audit financial tables for vertical subtotals, grand totals, and horizontal cross-footing discrepancies before analysis
  - Stitch multi-page financial schedules into one clean spreadsheet while preserving every cell's PDF page and bounding box
  - Turn vision- or OCR-transcribed tables from scanned financial PDFs into verified, formula-backed Excel spreadsheets
---

# Financial PDF to Excel

Extract tables from financial PDFs, mathematically verify every vertical subtotal, grand total, and horizontal cross-footing check with exact `Decimal` arithmetic, and export an analyst-ready `.xlsx` workbook with live `=SUM(...)` formulas, accounting number formatting, an `Audit Summary` tab, and a cell-level `Provenance` tab.

All three scripts in `scripts/` are **100% offline, standalone single-file CLIs**:
- `scripts/extract_tables.py` — Zero-ML native PDF scanner & table extractor (`pypdfium2`, optional `pypdf` for bookmarks/TOC).
- `scripts/audit_subtotals.py` — Pure Python stdlib financial parser, multi-page table stitcher, and `Decimal` subtotal auditor (zero external dependencies).
- `scripts/export_workbook.py` — Formula-driven Excel workbook builder (`openpyxl`).

> **Important isolation rule:** Each script runs completely standalone (including when copied to a temporary directory) and never imports sibling scripts or reads relative package files. Always create a working directory (such as `./work`) and pass explicit file paths via `--out` from one step to the next.

---

## Runner Selection (Zero-Friction First-Try Setup)

Prefer `uv run` whenever `uv` is installed — `extract_tables.py` and `export_workbook.py` include PEP 723 inline dependency headers so `uv run` resolves `pypdfium2` and `openpyxl` automatically with zero manual setup.

If `uv` is unavailable on `PATH`, fall back cleanly to `python3` (macOS/Linux) or `python` (Windows) after installing the two lightweight packages:

```bash
# macOS / Linux fallback (only if `uv` is not installed)
python3 -m pip install --quiet pypdfium2 openpyxl pypdf
```

```powershell
# Windows PowerShell fallback (only if `uv` is not installed)
python -m pip install --quiet pypdfium2 openpyxl pypdf
```

Set a shell variable (`SKILL_SCRIPTS`) pointing to the directory containing the three scripts before running the pipeline.

---

## Deterministic 3-Step Workflow

### Step 1 — Scan and Extract Tables (`extract_tables.py`)

**Always run `scan` first.** Do not blindly extract a 150-page 10-K before checking its outline, candidate table pages, and `needs_ocr` flags.

#### macOS / Linux (bash/zsh)
```bash
mkdir -p work

# 1A. Scan PDF structure, outline/TOC, candidate table pages, and OCR needs
uv run "$SKILL_SCRIPTS/extract_tables.py" scan "report.pdf" --out work/scan.json

# 1B. Extract target pages (use --pages "45-48,52" from scan.json, or "all" for short PDFs)
uv run "$SKILL_SCRIPTS/extract_tables.py" extract "report.pdf" --pages "45-48" --out work/tables.json
```

#### Windows (PowerShell)
```powershell
New-Item -ItemType Directory -Force -Path work | Out-Null

# 1A. Scan PDF structure, outline/TOC, candidate table pages, and OCR needs
uv run "$SKILL_SCRIPTS\extract_tables.py" scan "report.pdf" --out work\scan.json

# 1B. Extract target pages (use --pages "45-48,52" from scan.json, or "all" for short PDFs)
uv run "$SKILL_SCRIPTS\extract_tables.py" extract "report.pdf" --pages "45-48" --out work\tables.json
```

*(Without `uv`, replace `uv run` with `python3` on macOS/Linux or `python` on Windows.)*

Inspect `work/scan.json`:
1. Check `scan_summary.outline` and `scan_summary.pages` to identify which pages contain the requested statements (e.g., Income Statement, Balance Sheet, Cash Flows).
2. Check each target page's `"needs_ocr"` boolean:
   - If `false`: run Step 1B (`extract`) on those pages.
   - If `true`: follow the **Scanned / Image-Only PDF Fallback Path** below.
3. If `scan` or `extract` returns `{"ok": false, ...}` (e.g., encrypted or corrupted PDF), stop and report the exact error clearly to the user.

---

### Step 2 — Audit Subtotals & Stitch Multi-Page Tables (`audit_subtotals.py`)

Run `audit_subtotals.py` on `work/tables.json` (or on a transcribed OCR JSON / `.csv` file). Add `--stitch` whenever a single financial statement spans consecutive pages.

#### macOS / Linux (bash/zsh)
```bash
uv run "$SKILL_SCRIPTS/audit_subtotals.py" work/tables.json \
  --stitch \
  --rounding-tol 2 \
  --out work/audited.json \
  --report work/audit.md
```

#### Windows (PowerShell)
```powershell
uv run "$SKILL_SCRIPTS\audit_subtotals.py" work\tables.json `
  --stitch `
  --rounding-tol 2 `
  --out work\audited.json `
  --report work\audit.md
```

*(Because `audit_subtotals.py` uses only the Python standard library, `python3` / `python` works directly even without `uv` or `pip`.)*

Optional flags:
- `--stitch`: Merge multi-page continuation tables, stripping repeated header rows while preserving each cell's original `page` and PDF `bbox`.
- `--rounding-tol N`: Allowed rounding difference in units of least precision (default `2`, e.g., `±2` for whole-million tables or `±0.02` for two-decimal tables).
- `--report audit.md`: Writes a concise Markdown verification table you can inspect and summarize for the user.
- `--strict`: Returns exit code `2` if any `Σ!` mismatch exists (useful for automated quality gates).

---

### Step 3 — Export Formula-Driven Excel Workbook (`export_workbook.py`)

Convert `work/audited.json` into a formatted multi-sheet Excel workbook with live `=SUM(...)` formulas, accounting number formats, formula-injection protection, an `Audit Summary` sheet, and a `Provenance` sheet.

#### macOS / Linux (bash/zsh)
```bash
uv run "$SKILL_SCRIPTS/export_workbook.py" work/audited.json --out "financial-statements.xlsx"
```

#### Windows (PowerShell)
```powershell
uv run "$SKILL_SCRIPTS\export_workbook.py" work\audited.json --out "financial-statements.xlsx"
```

Optional flags:
- `--force-formulas`: Write live `=SUM(...)` formulas even on `Σ!` mismatch cells (by default, mismatch cells keep the PDF's reported number so tie-out to the source filing is never silently altered).
- `--no-provenance`: Omit the `Provenance` sheet if the user requests a minimal workbook.

Verify the JSON printed to `stdout` confirms `"ok": true` and inspect `formulas_written`, `mismatches_flagged`, and `sheets`.

---

## Scanned / Image-Only PDF Fallback Path (`needs_ocr: true`)

If `work/scan.json` flags target pages with `"needs_ocr": true` (scanned PDFs, image-only exports, or PDFs with invisible OCR text layers):

1. Inform the user which pages are scanned/image-only.
2. Read those pages using your built-in vision / PDF-page inspection capability (or any local OCR tool available in the user's workspace).
3. Save the transcribed tables to `work/ocr_tables.json` using the simplified JSON format (full specification in `references/json-schema.md`):

```json
{
  "source": { "filename": "scanned-report.pdf", "extraction_mode": "vision_ocr" },
  "tables": [
    {
      "title": "Consolidated Statements of Income",
      "units": "in millions",
      "pages": [12],
      "rows": [
        ["Line Item", "2025", "2024"],
        ["Revenue", "$1,250", "$1,100"],
        ["Cost of revenue", "(450)", "(400)"],
        ["Gross profit", "$800", "$700"]
      ]
    }
  ]
}
```

4. Feed `work/ocr_tables.json` directly into **Step 2 (`audit_subtotals.py`)** and **Step 3 (`export_workbook.py`)**.
   - `audit_subtotals.py` automatically parses currencies, accounting parentheses `(450)`, dash-zero `-`, European/Indian separators, and percentages, then verifies every subtotal!
   - If `audit_subtotals.py` reports a `Σ!` mismatch on a transcribed table, re-inspect that row on the page image to rule out a digit transcription error before exporting.

---

## Verification Badges & Mandatory Reporting Rules

Always inspect `work/audited.json` (or `work/audit.md`) before responding to the user:

| Badge | Status | Meaning | Excel Export Behavior |
|---|---|---|---|
| `Σ` | `exact` | Calculated `Decimal` sum equals reported value (`delta == 0`) | Live `=SUM(...)` formula written |
| `Σ≈` | `rounding` | Difference is within table rounding tolerance (`<= rounding_tol * ULP`) | Live `=SUM(...)` formula written; noted in `Audit Summary` |
| `Σ!` | `mismatch` | Difference exceeds rounding tolerance | **Reported value preserved** (unless `--force-formulas`), cell shaded amber/red with audit comment, logged in `Audit Summary` |

**Non-negotiable audit rule:** NEVER hide, omit, or silently smooth over a `Σ!` mismatch. Always call out every `Σ!` discrepancy explicitly in your response with:
- Table name and row/column label
- Calculated (expected) sum vs. PDF reported value and exact delta
- Likely cause (e.g., continuation page needed `--stitch`, rounding note, OCR digit check, or source-document error)

---

## Final Response Checklist

When delivering the finished `.xlsx` workbook to the user, include:
1. Exact output `.xlsx` file path and list of created sheets.
2. Summary of tables extracted, live `=SUM(...)` formulas written, and source PDF page range.
3. Subtotal verification breakdown: `Σ` exact, `Σ≈` rounding-tolerance, and `Σ!` mismatch counts.
4. Full detail for every `Σ!` mismatch (or explicit confirmation that all checks passed with zero mismatches).
5. Note any pages that required the scanned/OCR fallback path.

---

## Additional References

- `references/json-schema.md` — Complete Canonical Schema v1.0, cell & subtotal object definitions, simplified OCR/CSV input formats, and error payloads.
- `references/ocr-and-edge-cases.md` — Detailed guidance for scanned PDFs, international currency/number formats (US, EU, Indian), running/grand/cross-footing subtotals, multi-page stitching, and Excel formula-injection safety.

## Interactive Visual Review Workbench

For large multi-page scanned filings requiring local Docling OCR, side-by-side optical PDF loupe inspection, inline grid editing with undo/redo, or cell-by-cell audit sign-off, use the open-source `table-review` visual workbench.
