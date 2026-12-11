# Financial PDF to Excel — JSON Schema Reference (v1.0)

This reference documents the exact JSON payloads passed between the three standalone scripts (`extract_tables.py`, `audit_subtotals.py`, and `export_workbook.py`), plus the simplified OCR/vision input format accepted by `audit_subtotals.py`.

Because each script runs in isolation (and may execute from a temporary directory without access to sibling files), always pass explicit file paths via `--out` between stages.

---

## 1. Scan Output (`extract_tables.py scan`)

Inspects PDF structure before extraction so the agent can select target pages and detect scanned/image-only pages early.

```json
{
  "schema_version": "1.0",
  "source": {
    "filename": "annual-report-2025.pdf",
    "path": "/abs/path/to/annual-report-2025.pdf",
    "sha256": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    "page_count": 120,
    "extraction_mode": "native_fast"
  },
  "scan_summary": {
    "outline": [
      {"title": "Item 8. Financial Statements", "page": 45, "depth": 0}
    ],
    "pages": [
      {
        "page": 45,
        "text_tokens": 312,
        "candidate_tables": 1,
        "needs_ocr": false,
        "width": 612.0,
        "height": 792.0,
        "heading": "Consolidated Statements of Operations"
      },
      {
        "page": 46,
        "text_tokens": 0,
        "candidate_tables": 0,
        "needs_ocr": true,
        "width": 612.0,
        "height": 792.0,
        "heading": null
      }
    ]
  },
  "warnings": [],
  "tables": []
}
```

When `--out` is provided, `extract_tables.py` writes the full JSON above to the `--out` file and prints a compact status JSON to `stdout`:

```json
{
  "ok": true,
  "mode": "scan",
  "output": "work/scan.json",
  "pages": 120,
  "tables": 0,
  "ocr_pages": [46],
  "warnings": ["Page 46: scanned/image-only (needs_ocr=true)"]
}
```

Key fields:
- `source.sha256`: SHA-256 digest of the input PDF, carried through to the workbook `Audit Summary` tab.
- `scan_summary.outline`: PDF bookmarks/TOC entries (1-indexed page numbers) when available.
- `scan_summary.pages[].needs_ocr`: `true` when a page has zero readable text tokens or predominantly scanned image content (including invisible OCR text layers). Route `needs_ocr: true` pages through the OCR/vision fallback path.

---

## 2. Extracted Tables (`extract_tables.py extract`)

Canonical Schema v1.0 emitted by `extract_tables.py extract` and consumed by `audit_subtotals.py` (or directly by `export_workbook.py`).

```json
{
  "schema_version": "1.0",
  "source": {
    "filename": "annual-report-2025.pdf",
    "path": "/abs/path/to/annual-report-2025.pdf",
    "sha256": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    "page_count": 120,
    "extraction_mode": "native_fast"
  },
  "scan_summary": {
    "outline": [],
    "pages": []
  },
  "warnings": [],
  "tables": [
    {
      "table_id": "t1",
      "title": "Consolidated Statements of Operations",
      "units": "in millions",
      "pages": [45],
      "bbox": [36.0, 120.0, 576.0, 540.0],
      "rows": [
        [
          {
            "text": "Revenue",
            "role": "row_label",
            "value": null,
            "kind": "text",
            "currency": null,
            "format_hint": null,
            "decimals": null,
            "page": 45,
            "bbox": [36.0, 150.0, 140.0, 162.0]
          },
          {
            "text": "$1,250.00",
            "role": "data",
            "value": 1250,
            "kind": "number",
            "currency": "$",
            "format_hint": "en_us_number",
            "decimals": 2,
            "page": 45,
            "bbox": [410.0, 150.0, 470.0, 162.0]
          }
        ]
      ]
    }
  ]
}
```

### Cell Object Fields
| Field | Type | Description |
|---|---|---|
| `text` | `string` | Raw cell text as extracted or transcribed |
| `role` | `string` | One of `header`, `row_label`, `section`, `data`, `subtotal`, `total` |
| `value` | `number \| null` | Parsed numeric value (`int` or `float`) or `null` for non-numeric cells |
| `kind` | `string` | One of `text`, `blank`, `number`, `percent`, `dash_zero` |
| `currency` | `string \| null` | Normalized currency symbol or ISO code (`$`, `€`, `£`, `₹`, `¥`, `CA$`, `USD`, `CHF`, etc.) |
| `format_hint` | `string \| null` | Detected number/display hint (`en_us_number`, `eu_number`, `indian_number`, `accounting`, `currency`, `percent`, `dash_zero`) |
| `decimals` | `integer \| null` | Displayed decimal places (`0`, `1`, `2`, etc.) |
| `page` | `integer \| null` | 1-indexed PDF page number |
| `bbox` | `[float, float, float, float] \| null` | PDF bounding box `[left, top, right, bottom]` in PDF points |

---

## 3. Audited Output (`audit_subtotals.py`)

`audit_subtotals.py` preserves all canonical fields, normalizes cell values with exact `Decimal` arithmetic, optionally stitches multi-page tables (`--stitch`), attaches `subtotals` to each table, and adds a top-level `audit_summary`.

```json
{
  "schema_version": "1.0",
  "source": { "...": "..." },
  "warnings": [],
  "audit_summary": {
    "tables_audited": 1,
    "total_checks": 4,
    "exact": 3,
    "rounding": 1,
    "mismatch": 0,
    "missing_reported": 0,
    "all_passed": true,
    "mismatches": []
  },
  "tables": [
    {
      "table_id": "t1",
      "title": "Consolidated Statements of Operations",
      "units": "in millions",
      "pages": [45],
      "bbox": [36.0, 120.0, 576.0, 540.0],
      "rows": [ "...canonical cell objects..." ],
      "subtotals": [
        {
          "id": "s1",
          "direction": "vertical",
          "kind": "subtotal",
          "target": [4, 1],
          "sources": [[1, 1], [2, 1], [3, 1]],
          "expected": "1250.00",
          "reported": "1250.00",
          "delta": "0.00",
          "status": "exact",
          "badge": "Σ",
          "label": "Total Revenue (2025)"
        }
      ]
    }
  ]
}
```

### Subtotal Check Fields
- `direction`: `"vertical"` (column sum) or `"horizontal"` (row cross-footing sum).
- `kind`: `"subtotal"`, `"grand_total"`, or `"cross_foot"`.
- `target`: `[row_index, col_index]` (0-indexed into `table.rows`).
- `sources`: ordered list of `[row_index, col_index]` summand coordinates.
- `expected`, `reported`, `delta`: exact decimal strings (`delta = reported - expected` or signed difference).
- `status` and `badge`:
  - `"exact"` / `"Σ"`: `delta == 0`
  - `"rounding"` / `"Σ≈"`: `abs(delta) <= rounding_tol * step` (unit of least precision)
  - `"mismatch"` / `"Σ!"`: exceeds rounding tolerance
  - `"missing_reported"` / `"Σ?"`: target cell has no reported numeric value

---

## 4. Simplified Input Format (For Scanned / OCR / Vision Fallback)

When a PDF page has `needs_ocr: true`, the agent can transcribe tables directly into a compact JSON file (or `.csv`) and feed it straight to `audit_subtotals.py`. No bounding boxes or pre-parsed decimals are required — `audit_subtotals.py` automatically infers roles, currencies, negatives, percentages, and decimals.

### Option A: Multi-Table Simplified JSON (Recommended)

```json
{
  "source": {
    "filename": "scanned-q4-statement.pdf",
    "extraction_mode": "vision_ocr"
  },
  "tables": [
    {
      "title": "Consolidated Statement of Income",
      "units": "in thousands",
      "pages": [3],
      "rows": [
        ["Line Item", "2025", "2024"],
        ["Product revenue", "$4,200", "$3,850"],
        ["Service revenue", "$1,800", "$1,650"],
        ["Total revenue", "$6,000", "$5,500"],
        ["Cost of revenue", "(2,100)", "(1,950)"],
        ["Gross profit", "$3,900", "$3,550"]
      ]
    }
  ]
}
```

### Option B: Bare List of Rows or CSV
- A bare JSON array of row arrays (`[["Item", "2025"], ["Cash", "$1,200"], ["Total", "$1,200"]]`) is wrapped automatically as a single table.
- A standard `.csv` file with UTF-8 encoding is also accepted directly by `audit_subtotals.py`.

---

## 5. Export Summary Output (`export_workbook.py`)

`export_workbook.py` writes a concise JSON summary to `stdout` upon completion:

```json
{
  "ok": true,
  "output_path": "/abs/path/to/financial-model.xlsx",
  "sheets": [
    "Audit Summary",
    "Consolidated Statements of Op",
    "Provenance"
  ],
  "table_sheets": [
    "Consolidated Statements of Op"
  ],
  "formulas_written": 12,
  "mismatches_flagged": 0,
  "checks": {
    "exact": 11,
    "rounding": 1,
    "mismatch": 0
  },
  "warnings": []
}
```

---

## 6. Structured Error Payloads

If a dependency is missing or an input PDF is encrypted, corrupt, empty, or unreadable, scripts exit with a non-zero exit code and emit structured JSON so the agent can recover cleanly:

```json
{
  "ok": false,
  "error": "missing_dependency",
  "message": "pypdfium2 is required for PDF extraction. Run with `uv run` or install via `pip install pypdfium2`."
}
```
