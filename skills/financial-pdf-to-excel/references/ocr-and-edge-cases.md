# OCR Fallback, Financial Parsing & Edge-Case Playbook

Use this reference when handling scanned financial PDFs, international accounting formats, multi-page statements, subtotal anomalies, or hostile/corrupted files.

---

## 1. Scanned & Image-Only PDFs (`needs_ocr: true`)

`extract_tables.py` is a zero-ML native extractor optimized for born-digital PDFs (SEC 10-K/10-Q filings, digital annual reports, brokerage PDFs). It intentionally skips invisible OCR text layers (PDF text render modes 3 and 7) so poorly OCR'd scans are not silently treated as trustworthy native text.

When `scan` reports `"needs_ocr": true` on target pages:
1. Tell the user clearly which page numbers are scanned/image-only.
2. Inspect those pages using your built-in vision / PDF viewing capability (or any local OCR tool available in the user's environment).
3. Transcribe each financial table into the **Simplified JSON format** documented in `references/json-schema.md`:
   - Preserve exact accounting signs: keep parentheses for negatives, e.g. `"(1,234.50)"` — do not strip parentheses.
   - Preserve currency symbols and unit notes: set `"units": "in millions"` (or `"in thousands"`) when shown in the table header or subtitle.
   - Preserve dash-zero placeholders (`"-"`, `"—"`) rather than leaving cells blank when a dash appears in a numeric column.
   - Keep year column headers (`"2025"`, `"2024"`) in the header row so `audit_subtotals.py` does not sum them.
4. Run `audit_subtotals.py` on the transcribed JSON. Subtotal verification acts as an immediate mathematical cross-check on OCR accuracy: if a transcribed digit was misread (for example `8` read as `3`), `audit_subtotals.py` flags a `Σ!` mismatch on that line item's total!
5. Re-check any `Σ!` row against the page image, fix transcription typos if found, re-run `audit_subtotals.py`, and then run `export_workbook.py`.

If the user has a large multi-page scanned filing requiring automated local OCR and side-by-side optical loupe verification, recommend the open-source `table-review` visual workbench.

---

## 2. International Financial Formats Preserved

`extract_tables.py` and `audit_subtotals.py` parse and preserve:
- **Currencies**: `$`, `US$`, `CA$`, `A$`, `HK$`, `S$`, `NZ$`, `€`/`EUR`, `£`/`GBP`, `₹`/`INR`/`Rs.`/`Rs`, `¥`/`JPY`, `USD`, `CAD`, `AUD`, `CHF`, `CNY`.
- **US / UK grouping**: `1,234,567.89`, `$(1,234.50)`, `($1,234.50)`.
- **European grouping**: `1.234,56`, `1 234,50 €`, `(1.234,56)`.
- **Indian numbering system**: `12,34,567.89` (lakhs/crores grouping).
- **Negatives & zeros**: Accounting parentheses `(450)`, leading minus `-450`, Unicode minus `−450` (`U+2212`), and dash-zero (`-`, `–`, `—`, `--`) inside numeric columns.
- **Percentages**: `12.5%`, `(4.25%)`, `12,5%`.
- **Trailing footnote markers**: `1,234 (1)`, `1,234*`, `1,234 (a)` are stripped cleanly without misinterpreting negative parentheses like `(1,234)`.
- **Split currency symbols**: In 10-K filings, `$` is often right-aligned far to the left of the digits in the same column; `extract_tables.py` automatically glues split currency prefixes back onto their numeric values.

Values intentionally **not** coerced into summable amounts:
- Four-digit years (`1900`–`2099`) in header rows
- Leading-zero identifiers / account codes (`00123`)
- Conflicting currency markers (`$€100`) or ambiguous double signs (`($-100)`)
- Scientific notation or hex literals (`1e6`, `0x10`) and raw spreadsheet formulas (`=1+1`)

---

## 3. Subtotal Detection & Rounding Tolerance

`audit_subtotals.py` uses exact `Decimal` arithmetic (zero floating-point drift) and detects four patterns:
1. **Contiguous vertical subtotals**: e.g., line items summing to `Total current assets` or `Total revenue`.
2. **Running subtotals**: e.g., `Total revenue` minus `Cost of revenue` minus `Operating expenses` equals `Operating income` (linking prior subtotal + subsequent detail rows).
3. **Grand totals**: e.g., `Total assets = Total current assets + Total non-current assets`, summing prior subtotals so detail lines are never double-counted.
4. **Horizontal cross-footing**: rightmost `Total` / `Consolidated` / `Combined` column summing across quarterly or segment columns.

Rows and columns containing ratios, percentages, EPS, weighted-average shares, or basis points (`%`, `per share`, `ratio`, `margin %`, `basic`, `diluted`, `EPS`, `bps`) are excluded from currency sums, and mixed currency families are never combined.

### Handling `Σ≈` vs. `Σ!`
- **Rounding tolerance (`--rounding-tol`)**: Defaults to `2` units of least precision (e.g., `±2` for integer tables in millions, `±0.02` for two-decimal tables). Increase cautiously (e.g. `--rounding-tol 3`) only when a table has many rounded line items and the filing notes `"totals may not add due to rounding"`.
- **Genuine mismatch (`Σ!`)**: Never silence a `Σ!` check. Common causes:
  - A missing row or continuation page (check if the table spills onto the next page and re-run with `--stitch`).
  - A sign inversion in an OCR transcription (an expense entered positive instead of in parentheses).
  - A genuine arithmetic error or footnote adjustment in the source PDF.
- **`export_workbook.py` mismatch policy**: By default, `Σ!` targets keep the **PDF's reported number** (preserving source tie-out), receive an amber/red audit fill plus an Excel cell comment detailing expected vs. reported delta, and are listed in `Audit Summary`. Only pass `--force-formulas` if the user explicitly asks to replace reported totals with live `=SUM(...)` formulas.

---

## 4. Multi-Page Table Stitching (`--stitch`)

Long balance sheets, debt schedules, and footnote tables frequently span 2+ pages with repeated column headers:
1. Extract the full page range in one command: `--pages 45-47`.
2. Pass `--stitch` to `audit_subtotals.py`.
3. `audit_subtotals.py` merges consecutive continuation tables, removes repeated leading header rows (when cell text matches), pads mismatched column widths if needed, and preserves every individual cell's original `page` and `bbox` for the `Provenance` sheet.

---

## 5. Broken Inputs, Security & Workbook Safety

- **Encrypted / password-protected PDFs**: `extract_tables.py` exits with a clean JSON error instead of a traceback. Ask the user for an unlocked copy (do not attempt password cracking).
- **Corrupt / empty / out-of-range PDFs**: Emits structured JSON warnings or errors; inspect the `warnings` array and report clearly.
- **Excel formula injection protection**: Any non-formula text cell beginning with `=`, `+`, `-`, `@`, tab, or carriage return is safely stored as literal text (`data_type="s"` with text quote protection) so untrusted PDF labels can never trigger formula execution in Excel, while true parsed negative numbers remain real numeric values.
- **Illegal characters & sheet names**: Control characters disallowed by OpenXML are stripped cleanly. Sheet titles strip `[]:*?/\\`, truncate to Excel's 31-character limit, deduplicate collisions (`Income Statement (2)`), and properly escape single quotes in cross-sheet references.

---

## 6. Cross-Platform Execution Notes

- **Windows PowerShell**: Quote file paths containing spaces (`"C:\path with spaces\10-K.pdf"`). If non-ASCII currency symbols or `Σ` badges garble in an older PowerShell console, pass `--out` and `--report` paths so all JSON and Markdown outputs are written cleanly in UTF-8.
- **macOS / Linux**: Use `uv run` if available, or `python3` after installing `pypdfium2` and `openpyxl` into a virtual environment.
- **Isolated script execution**: Never assume `scripts/` files can import each other or read sibling files via relative paths. Always write intermediate JSON outputs to an explicit working directory (e.g., `./work/tables.json`) and pass those paths on the command line.
