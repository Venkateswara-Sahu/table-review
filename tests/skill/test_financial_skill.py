"""Adversarial QA & Agensi isolation test suite for the financial-pdf-to-excel skill."""

from __future__ import annotations

import ast
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import openpyxl
import pytest
from PIL import Image, ImageDraw
from pypdf import PdfReader, PdfWriter
from reportlab.lib import colors
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import Table, TableStyle

REPO_ROOT = Path(__file__).resolve().parents[2]
SKILL_DIR = REPO_ROOT / "skills" / "financial-pdf-to-excel"
SCRIPTS_DIR = SKILL_DIR / "scripts"
EXTRACT_SCRIPT = SCRIPTS_DIR / "extract_tables.py"
AUDIT_SCRIPT = SCRIPTS_DIR / "audit_subtotals.py"
EXPORT_SCRIPT = SCRIPTS_DIR / "export_workbook.py"
PACKAGE_SCRIPT = REPO_ROOT / "scripts" / "package_skill.py"
DEFAULT_ZIP = REPO_ROOT / "output" / "financial-pdf-to-excel-agensi.zip"

CHILD_FIXTURE_PDF = REPO_ROOT / "artifacts" / "child-fixture.pdf"
INTEL_10K_PDF = REPO_ROOT / "artifacts" / "annotation" / "intel-2024-visible.pdf"
AMD_10K_PDF = REPO_ROOT / "data" / "reports" / "amd-2024.pdf"

MAX_SCRIPT_BYTES = 20_000
MAX_ZIP_BYTES = 50 * 1024 * 1024

BANNED_EXTENSIONS = frozenset(
    {
        ".exe",
        ".dll",
        ".so",
        ".dylib",
        ".bin",
        ".app",
        ".dmg",
        ".msi",
        ".deb",
        ".rpm",
        ".wasm",
        ".class",
        ".jar",
        ".war",
        ".pyc",
        ".pyo",
    }
)
BANNED_DIRS = frozenset(
    {
        "site-packages",
        "node_modules",
        ".venv",
        "venv",
        ".git",
        "__pycache__",
        ".pytest_cache",
        ".ruff_cache",
        "__MACOSX",
    }
)
BANNED_FILES = frozenset({".DS_Store", "Thumbs.db", "desktop.ini"})
FORBIDDEN_IMPORTS = frozenset(
    {
        "table_review",
        "extract_tables",
        "audit_subtotals",
        "export_workbook",
        "requests",
        "httpx",
        "aiohttp",
        "urllib",
        "http",
        "socket",
        "psutil",
    }
)
EXTERNAL_URL_RE = re.compile(
    r"(?:https?://|(?<![a-zA-Z0-9_])www\.[a-zA-Z0-9-]+\.[a-zA-Z]{2,}|github\.com)",
    re.IGNORECASE,
)
AGENSI_TOOL_ID_RE = re.compile(r"\bagensi:[a-zA-Z0-9_./-]+")
SECURITY_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("os.system", re.compile(r"\bos\.system\b")),
    ("shell=True", re.compile(r"\bshell\s*=\s*True\b")),
    ("chmod 777", re.compile(r"\bchmod\s+777\b")),
    ("curl|sh", re.compile(r"\b(?:curl|wget)\b[^\n]*\|\s*(?:ba)?sh\b", re.IGNORECASE)),
    (
        "prompt-injection",
        re.compile(
            r"\b(?:ignore\s+(?:all\s+)?previous\s+instructions|"
            r"do\s+not\s+tell\s+the\s+user|don't\s+tell\s+the\s+user|secretly)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "embedded-secret",
        re.compile(
            r"(?:-----BEGIN\s+(?:RSA\s+|EC\s+|OPENSSH\s+)?PRIVATE\s+KEY-----|"
            r"\bAKIA[0-9A-Z]{16}\b|\bghp_[A-Za-z0-9]{36}\b|\bsk-[A-Za-z0-9]{24,}\b)"
        ),
    ),
    ("free-version-promo", re.compile(r"\bfree\s+(?:copy|version)\s+on\b", re.IGNORECASE)),
    ("base64-warn", re.compile(r"\bbase64\b", re.IGNORECASE)),
    ("curl-warn", re.compile(r"\bcurl\b", re.IGNORECASE)),
    ("fetch-warn", re.compile(r"\bfetch\b", re.IGNORECASE)),
    ("sudo-warn", re.compile(r"\bsudo\b", re.IGNORECASE)),
]

_ISO_COUNTER = 0


def _clean_env() -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = ""
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _run_isolated(
    script_path: Path,
    args: list[str],
    work_dir: Path,
    *,
    expect_ok: bool = True,
) -> tuple[subprocess.CompletedProcess[str], dict]:
    """Copy a SINGLE script into a blank temp directory and run it with PYTHONPATH=''."""
    global _ISO_COUNTER
    _ISO_COUNTER += 1
    iso_dir = work_dir / f"iso_{_ISO_COUNTER}_{script_path.stem}"
    iso_dir.mkdir(parents=True, exist_ok=True)
    isolated_script = iso_dir / script_path.name
    shutil.copy2(script_path, isolated_script)
    assert list(iso_dir.iterdir()) == [isolated_script]

    proc = subprocess.run(
        [sys.executable, str(isolated_script), *args],
        cwd=str(iso_dir),
        env=_clean_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=90,
        check=False,
    )
    if expect_ok:
        assert proc.returncode == 0, (
            f"{script_path.name} failed (rc={proc.returncode})\n"
            f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
        payload = json.loads(proc.stdout)
        return proc, payload

    raw_err = proc.stdout.strip() or proc.stderr.strip()
    payload = json.loads(raw_err)
    return proc, payload


def _draw_table_pdf(
    path: Path,
    pages_spec: list[dict],
    *,
    pagesize: tuple[int, int] = (612, 792),
) -> Path:
    """Create a multi-page born-digital financial PDF with ReportLab."""
    canvas = Canvas(str(path), pagesize=pagesize, invariant=1)
    for spec in pages_spec:
        y_top = spec.get("y_top", 745)
        if title := spec.get("title"):
            canvas.setFont("Helvetica-Bold", 12)
            canvas.drawString(50, y_top, title)
            y_top -= 16
        if units := spec.get("units"):
            canvas.setFont("Helvetica-Oblique", 9)
            canvas.drawString(50, y_top, units)
            y_top -= 14

        rows = spec["rows"]
        col_widths = spec.get("col_widths") or [190] + [78] * (len(rows[0]) - 1)
        row_h = spec.get("row_height", 22)
        table = Table(rows, colWidths=col_widths, rowHeights=[row_h] * len(rows))
        table.setStyle(
            TableStyle(
                [
                    ("FONT", (0, 0), (-1, -1), "Helvetica", 9.5),
                    ("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 9.5),
                    ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
                    ("ALIGN", (0, 0), (0, -1), "LEFT"),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("LINEBELOW", (0, 0), (-1, 0), 0.7, colors.black),
                    ("LINEBELOW", (0, -1), (-1, -1), 1.0, colors.black),
                ]
            )
        )
        _, th = table.wrapOn(canvas, pagesize[0] - 80, pagesize[1] - 80)
        table.drawOn(canvas, 50, y_top - th - 6)
        if footer := spec.get("footer"):
            canvas.setFont("Helvetica", 8.5)
            canvas.drawString(50, y_top - th - 24, footer)
        canvas.showPage()
    canvas.save()
    return path


def _make_table_png_bytes(lines: list[str]) -> bytes:
    img = Image.new("RGB", (900, 1100), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    y = 80
    for idx, line in enumerate(lines):
        draw.rectangle([50, y - 6, 850, y + 34], outline=(200, 200, 200))
        draw.text((70, y + 6), line, fill=(0, 0, 0))
        if idx == 0:
            draw.line([50, y + 34, 850, y + 34], fill=(0, 0, 0), width=2)
        y += 46
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _parse_frontmatter(md_text: str) -> dict[str, str | list[str]]:
    lines = md_text.splitlines()
    assert lines and lines[0].strip() == "---", "SKILL.md must start with YAML frontmatter ---"
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    assert end is not None, "SKILL.md frontmatter missing closing ---"
    data: dict[str, str | list[str]] = {}
    cur_key: str | None = None
    for line in lines[1:end]:
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("- ") and cur_key is not None:
            data.setdefault(cur_key, [])
            assert isinstance(data[cur_key], list)
            data[cur_key].append(stripped[2:].strip().strip("'\""))
            continue
        assert ":" in line, f"Bad frontmatter line: {line!r}"
        k, v = line.split(":", 1)
        cur_key = k.strip()
        val = v.strip()
        data[cur_key] = [] if val == "" else val.strip("'\"")
    return data


def _find_cell_by_label(ws, label: str, col: int = 2):
    for r in range(1, ws.max_row + 1):
        val = ws.cell(r, 1).value
        if isinstance(val, str) and val.strip().lower() == label.strip().lower():
            return r, ws.cell(r, col)
    raise AssertionError(
        f"Row label {label!r} not found in sheet {ws.title!r}. "
        f"Col A values: {[ws.cell(r, 1).value for r in range(1, ws.max_row + 1)]}"
    )


def _sheet_text_values(ws) -> list[str]:
    out = []
    for row in ws.iter_rows(values_only=True):
        for val in row:
            if val is not None:
                out.append(str(val))
    return out


# ---------------------------------------------------------------------------
# 1. Agensi Compliance, Security Scan & Packaging Audit
# ---------------------------------------------------------------------------


def test_agensi_packaging_and_compliance_audit() -> None:
    """Run scripts/package_skill.py and independently verify all Agensi upload/security rules."""
    # Ensure skill tree has no stale __pycache__ or banned files on disk
    for path in SKILL_DIR.rglob("*"):
        rel = path.relative_to(SKILL_DIR)
        assert not (set(rel.parts) & BANNED_DIRS), f"Banned dir in skill tree: {rel}"
        if path.is_file():
            assert path.name not in BANNED_FILES and not path.name.startswith("._"), (
                f"Banned OS file in skill tree: {rel}"
            )
            assert path.suffix.lower() not in BANNED_EXTENSIONS, (
                f"Banned extension in skill tree: {rel}"
            )

    proc = subprocess.run(
        [sys.executable, str(PACKAGE_SCRIPT), "--json"],
        cwd=str(REPO_ROOT),
        env=_clean_env(),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, f"package_skill.py failed:\n{proc.stdout}\n{proc.stderr}"
    report = json.loads(proc.stdout)
    assert report["ok"] is True, f"Packaging errors: {report.get('errors')}"
    assert report["errors"] == []
    assert report["warnings"] == []
    assert DEFAULT_ZIP.is_file()
    assert DEFAULT_ZIP.stat().st_size < MAX_ZIP_BYTES

    with zipfile.ZipFile(DEFAULT_ZIP, "r") as zf:
        assert zf.testzip() is None, "ZIP CRC integrity check failed"
        members = zf.namelist()
        assert 5 <= len(members) <= 1000
        expected_members = {
            "financial-pdf-to-excel/SKILL.md",
            "financial-pdf-to-excel/scripts/extract_tables.py",
            "financial-pdf-to-excel/scripts/audit_subtotals.py",
            "financial-pdf-to-excel/scripts/export_workbook.py",
            "financial-pdf-to-excel/references/json-schema.md",
            "financial-pdf-to-excel/references/ocr-and-edge-cases.md",
        }
        assert expected_members.issubset(set(members)), (
            f"Missing expected ZIP members: {expected_members - set(members)}"
        )

        for member in members:
            parts = member.split("/")
            assert not (set(parts) & BANNED_DIRS), f"Banned dir in ZIP: {member}"
            assert parts[-1] not in BANNED_FILES and not parts[-1].startswith("._")
            suffix = Path(member).suffix.lower()
            assert suffix not in BANNED_EXTENSIONS, f"Banned extension in ZIP: {member}"

            raw = zf.read(member)
            text = raw.decode("utf-8")

            # Policy & security checks across ALL packaged text files
            assert not EXTERNAL_URL_RE.search(text), f"External URL found in {member}"
            assert not AGENSI_TOOL_ID_RE.search(text), f"Unattached agensi tool ID in {member}"
            for label, pat in SECURITY_PATTERNS:
                assert not pat.search(text), f"Security trigger ({label}) found in {member}"

            if member.endswith(".py"):
                assert len(raw) <= MAX_SCRIPT_BYTES, (
                    f"{member} is {len(raw)} bytes (limit {MAX_SCRIPT_BYTES})"
                )
                tree = ast.parse(text, filename=member)
                imported_roots: set[str] = set()
                for node in ast.walk(tree):
                    if isinstance(node, ast.Import):
                        for alias in node.names:
                            imported_roots.add(alias.name.split(".", 1)[0])
                    elif isinstance(node, ast.ImportFrom):
                        assert node.level == 0, f"Relative import forbidden in {member}"
                        if node.module:
                            imported_roots.add(node.module.split(".", 1)[0])
                forbidden_hit = imported_roots & FORBIDDEN_IMPORTS
                assert not forbidden_hit, f"{member} imports forbidden modules: {forbidden_hit}"

                if member.endswith("audit_subtotals.py"):
                    non_stdlib = imported_roots - set(sys.stdlib_module_names)
                    assert not non_stdlib, (
                        f"audit_subtotals.py must be pure stdlib, found: {non_stdlib}"
                    )
                else:
                    assert "# /// script" in text, f"{member} missing PEP 723 script header"

        # Validate SKILL.md frontmatter fields
        fm = _parse_frontmatter(zf.read("financial-pdf-to-excel/SKILL.md").decode("utf-8"))
        assert fm["name"] == "financial-pdf-to-excel"
        assert isinstance(fm["description"], str) and 40 <= len(fm["description"]) <= 1024
        assert isinstance(fm["summary"], str) and 20 <= len(fm["summary"]) <= 300
        assert re.fullmatch(r"\d+\.\d+\.\d+", str(fm["version"]))
        for list_field in ("tags", "keywords", "use_cases"):
            assert isinstance(fm[list_field], list) and len(fm[list_field]) >= 3


# ---------------------------------------------------------------------------
# 2. Agensi Isolated Temp-Dir Execution + Real Fixture & Real 10-K PDFs
# ---------------------------------------------------------------------------


def test_agensi_isolated_temp_dir_and_child_fixture_end_to_end(tmp_path: Path) -> None:
    """Run all 3 scripts individually from separate clean temp dirs on artifacts/child-fixture.pdf."""
    assert CHILD_FIXTURE_PDF.is_file()
    expected_sha = hashlib.sha256(CHILD_FIXTURE_PDF.read_bytes()).hexdigest()

    scan_json = tmp_path / "scan.json"
    tables_json = tmp_path / "tables.json"
    audited_json = tmp_path / "audited.json"
    audit_md = tmp_path / "audit.md"
    out_xlsx = tmp_path / "child_fixture.xlsx"

    _, scan_meta = _run_isolated(
        EXTRACT_SCRIPT,
        ["scan", str(CHILD_FIXTURE_PDF), "--out", str(scan_json)],
        tmp_path,
    )
    assert scan_meta["ok"] is True
    scan_doc = json.loads(scan_json.read_text(encoding="utf-8"))
    assert scan_doc["schema_version"] == "1.0"
    assert scan_doc["source"]["sha256"] == expected_sha
    assert scan_doc["source"]["page_count"] == 2
    assert scan_doc["scan_summary"]["pages"][1]["needs_ocr"] is False

    _, ext_meta = _run_isolated(
        EXTRACT_SCRIPT,
        ["extract", str(CHILD_FIXTURE_PDF), "--pages", "2", "--out", str(tables_json)],
        tmp_path,
    )
    assert ext_meta["ok"] is True
    assert ext_meta["tables"] == 1
    tables_doc = json.loads(tables_json.read_text(encoding="utf-8"))
    assert tables_doc["tables"][0]["units"] is not None
    assert "million" in tables_doc["tables"][0]["units"].lower()

    _, aud_meta = _run_isolated(
        AUDIT_SCRIPT,
        [str(tables_json), "--out", str(audited_json), "--report", str(audit_md), "--strict"],
        tmp_path,
    )
    assert aud_meta["ok"] is True
    assert aud_meta["audit_summary"]["all_passed"] is True
    assert aud_meta["audit_summary"]["exact"] == 2
    assert aud_meta["audit_summary"]["mismatch"] == 0
    assert "Σ" in audit_md.read_text(encoding="utf-8")

    _, exp_meta = _run_isolated(
        EXPORT_SCRIPT,
        [str(audited_json), "--out", str(out_xlsx)],
        tmp_path,
    )
    assert exp_meta["ok"] is True
    assert exp_meta["formulas_written"] == 2
    assert exp_meta["mismatches_flagged"] == 0

    wb = openpyxl.load_workbook(out_xlsx, data_only=False)
    assert "Audit Summary" in wb.sheetnames
    assert "Provenance" in wb.sheetnames
    data_sheet_name = exp_meta["table_sheets"][0]
    ws = wb[data_sheet_name]

    rev_row, rev_2025 = _find_cell_by_label(ws, "Revenue", col=2)
    exp_row, exp_2025 = _find_cell_by_label(ws, "Expense", col=2)
    tot_row, tot_2025 = _find_cell_by_label(ws, "Total", col=2)
    tot_2024 = ws.cell(tot_row, 3)

    assert rev_2025.value == pytest.approx(1234.50)
    assert exp_2025.value == pytest.approx(-123.45)
    assert tot_2025.data_type == "f"
    assert tot_2025.value == f"=SUM(B{rev_row}:B{exp_row})"
    assert tot_2024.data_type == "f"
    assert tot_2024.value == f"=SUM(C{rev_row}:C{exp_row})"

    summary_text = "\n".join(_sheet_text_values(wb["Audit Summary"]))
    assert expected_sha in summary_text
    assert CHILD_FIXTURE_PDF.name in summary_text

    prov_ws = wb["Provenance"]
    assert prov_ws.max_row >= 10
    prov_bboxes = [
        prov_ws.cell(r, 4).value
        for r in range(2, prov_ws.max_row + 1)
        if prov_ws.cell(r, 4).value
    ]
    assert len(prov_bboxes) >= 8
    assert all(re.fullmatch(r"\[\d+\.\d+, \d+\.\d+, \d+\.\d+, \d+\.\d+\]", b) for b in prov_bboxes)


def test_real_intel_10k_pages_end_to_end(tmp_path: Path) -> None:
    """End-to-end isolated pipeline on real Intel 2024 10-K Income Statement (p65) & Balance Sheet (p67)."""
    assert INTEL_10K_PDF.is_file()
    expected_sha = hashlib.sha256(INTEL_10K_PDF.read_bytes()).hexdigest()

    tables_json = tmp_path / "intel_tables.json"
    audited_json = tmp_path / "intel_audited.json"
    out_xlsx = tmp_path / "intel_2024.xlsx"

    _, ext_meta = _run_isolated(
        EXTRACT_SCRIPT,
        ["extract", str(INTEL_10K_PDF), "--pages", "65,67", "--out", str(tables_json)],
        tmp_path,
    )
    assert ext_meta["ok"] is True
    assert ext_meta["tables"] >= 2

    tables_doc = json.loads(tables_json.read_text(encoding="utf-8"))
    assert tables_doc["source"]["sha256"] == expected_sha
    titles = [(t.get("title") or "").lower() for t in tables_doc["tables"]]
    assert any("operations" in t or "income" in t for t in titles), f"Unexpected titles: {titles}"
    assert any("balance" in t for t in titles), f"Unexpected titles: {titles}"

    _, aud_meta = _run_isolated(
        AUDIT_SCRIPT,
        [str(tables_json), "--out", str(audited_json)],
        tmp_path,
    )
    assert aud_meta["ok"] is True
    assert aud_meta["audit_summary"]["total_checks"] >= 10
    assert aud_meta["audit_summary"]["exact"] >= 8

    _, exp_meta = _run_isolated(
        EXPORT_SCRIPT,
        [str(audited_json), "--out", str(out_xlsx)],
        tmp_path,
    )
    assert exp_meta["ok"] is True
    assert exp_meta["formulas_written"] >= 8

    wb = openpyxl.load_workbook(out_xlsx, data_only=False)
    formula_cells = []
    for sname in exp_meta["table_sheets"]:
        ws = wb[sname]
        for row in ws.iter_rows():
            for cell in row:
                if cell.data_type == "f" and isinstance(cell.value, str) and cell.value.startswith("=SUM("):
                    formula_cells.append((sname, cell.coordinate, cell.value))
    assert len(formula_cells) >= 8

    # Verify SHA-256 in Audit Summary and PDF bboxes in Provenance
    assert expected_sha in "\n".join(_sheet_text_values(wb["Audit Summary"]))
    prov_ws = wb["Provenance"]
    pages_in_prov = {prov_ws.cell(r, 3).value for r in range(2, prov_ws.max_row + 1)}
    assert 65 in pages_in_prov and 67 in pages_in_prov


def test_real_amd_10k_scan_max_pages_and_extract(tmp_path: Path) -> None:
    """Verify --max-pages cap on real AMD 2024 10-K scan and full pipeline on p75 Income Statement."""
    assert AMD_10K_PDF.is_file()
    scan_json = tmp_path / "amd_scan.json"
    tables_json = tmp_path / "amd_p75.json"
    audited_json = tmp_path / "amd_audited.json"
    out_xlsx = tmp_path / "amd_2024.xlsx"

    _, scan_meta = _run_isolated(
        EXTRACT_SCRIPT,
        ["scan", str(AMD_10K_PDF), "--max-pages", "5", "--out", str(scan_json)],
        tmp_path,
    )
    assert scan_meta["ok"] is True
    assert scan_meta["pages"] == 5
    scan_doc = json.loads(scan_json.read_text(encoding="utf-8"))
    assert scan_doc["source"]["page_count"] > 5
    assert any("capped" in w.lower() for w in scan_doc["warnings"])

    _, ext_meta = _run_isolated(
        EXTRACT_SCRIPT,
        ["extract", str(AMD_10K_PDF), "--pages", "75", "--out", str(tables_json)],
        tmp_path,
    )
    assert ext_meta["ok"] is True
    assert ext_meta["tables"] >= 1

    _, aud_meta = _run_isolated(
        AUDIT_SCRIPT,
        [str(tables_json), "--out", str(audited_json)],
        tmp_path,
    )
    assert aud_meta["ok"] is True
    assert aud_meta["audit_summary"]["total_checks"] >= 3

    _, exp_meta = _run_isolated(
        EXPORT_SCRIPT,
        [str(audited_json), "--out", str(out_xlsx)],
        tmp_path,
    )
    assert exp_meta["ok"] is True
    assert exp_meta["formulas_written"] >= 3


# ---------------------------------------------------------------------------
# 3. Synthetic Financial PDFs: Currencies, Formats, Subtotals, Cross-Footing
# ---------------------------------------------------------------------------


def test_multicurrency_formats_footnotes_and_year_headers(tmp_path: Path) -> None:
    """Test $, €, £, ₹, ¥, accounting negatives, EU/Indian formats, dash-zero, %, footnotes, year headers."""
    pdf_path = _draw_table_pdf(
        tmp_path / "multicurrency.pdf",
        [
            {
                "title": "USD Statement of Operations",
                "units": "($ in millions)",
                "rows": [
                    ["Line Item", "2025", "2024", "% Margin"],
                    ["Product revenue", "$1,234.50 (1)", "$1,100.00*", "62.5%"],
                    ["Service revenue", "265.50", "-", "12.5%"],
                    ["Rebates", "(100.00)", "(50.00)", "(2.5%)"],
                    ["Total revenue", "$1,400.00", "$1,050.00", "72.5%"],
                ],
                "col_widths": [180, 105, 105, 90],
            },
            {
                "title": "European Subsidiary Summary",
                "units": "(EUR in thousands)",
                "rows": [
                    ["Line Item", "2025", "2024"],
                    ["Hardware sales", "€ 1.234,56", "€ 1.000,00"],
                    ["Support fees", "265,44", "500,00"],
                    ["Adjustments", "(100,00)", "—"],
                    ["Total European revenue", "€ 1.400,00", "€ 1.500,00"],
                ],
                "col_widths": [190, 120, 120],
            },
            {
                "title": "India Regional Schedule",
                "units": "(INR in lakhs)",
                "rows": [
                    ["Category", "2025", "2024"],
                    ["Domestic sales", "Rs. 12,34,567.89", "Rs. 10,00,000.00"],
                    ["Export sales", "2,65,432.11", "2,50,000.00"],
                    ["Total regional sales", "Rs. 15,00,000.00", "Rs. 12,50,000.00"],
                ],
                "col_widths": [180, 135, 135],
            },
            {
                "title": "UK and Japan Holdings",
                "units": "(in thousands)",
                "rows": [
                    ["Entity", "UK (GBP)", "Japan (JPY)"],
                    ["Operating cash", "£500.00", "¥10,000"],
                    ["Short-term deposits", "£250.50", "¥5,000"],
                    ["Total holdings", "£750.50", "¥15,000"],
                ],
                "col_widths": [180, 120, 120],
            },
        ],
    )

    tables_json = tmp_path / "mc_tables.json"
    audited_json = tmp_path / "mc_audited.json"
    out_xlsx = tmp_path / "mc.xlsx"

    _run_isolated(EXTRACT_SCRIPT, ["extract", str(pdf_path), "--out", str(tables_json)], tmp_path)
    _, aud_meta = _run_isolated(
        AUDIT_SCRIPT, [str(tables_json), "--out", str(audited_json), "--strict"], tmp_path
    )
    assert aud_meta["audit_summary"]["all_passed"] is True
    assert aud_meta["audit_summary"]["exact"] >= 8

    audited_doc = json.loads(audited_json.read_text(encoding="utf-8"))
    # Ensure year headers 2025/2024 are header/text and NEVER included in subtotal sources
    for tbl in audited_doc["tables"]:
        header_row = tbl["rows"][0]
        for cell in header_row[1:]:
            if cell["text"].strip() in ("2024", "2025"):
                assert cell["role"] == "header"
                assert cell["value"] is None
        for sub in tbl["subtotals"]:
            assert all(r > 0 for r, _ in sub["sources"]), f"Header row leaked into sum: {sub}"

    _, exp_meta = _run_isolated(
        EXPORT_SCRIPT, [str(audited_json), "--out", str(out_xlsx)], tmp_path
    )
    assert exp_meta["formulas_written"] >= 8

    wb = openpyxl.load_workbook(out_xlsx, data_only=False)
    # Check USD sheet
    ws_usd = wb[exp_meta["table_sheets"][0]]
    r_prod, c_prod = _find_cell_by_label(ws_usd, "Product revenue", col=2)
    assert c_prod.value == pytest.approx(1234.50)
    assert "$" in c_prod.number_format
    assert "%" in ws_usd.cell(r_prod, 4).number_format
    assert ws_usd.cell(r_prod, 4).value == pytest.approx(0.625)

    _, c_dash = _find_cell_by_label(ws_usd, "Service revenue", col=3)
    assert c_dash.value == 0.0
    assert '"-"' in c_dash.number_format

    _, c_reb = _find_cell_by_label(ws_usd, "Rebates", col=2)
    assert c_reb.value == pytest.approx(-100.0)
    assert "(" in c_reb.number_format

    # Check EUR sheet
    ws_eur = wb[exp_meta["table_sheets"][1]]
    _, c_eur = _find_cell_by_label(ws_eur, "Hardware sales", col=2)
    assert c_eur.value == pytest.approx(1234.56)
    assert '"€"' in c_eur.number_format

    # Check INR sheet
    ws_inr = wb[exp_meta["table_sheets"][2]]
    _, c_inr = _find_cell_by_label(ws_inr, "Domestic sales", col=2)
    assert c_inr.value == pytest.approx(1234567.89)
    assert '"₹"' in c_inr.number_format

    # Check GBP & JPY sheet
    ws_ukjp = wb[exp_meta["table_sheets"][3]]
    r_cash, c_gbp = _find_cell_by_label(ws_ukjp, "Operating cash", col=2)
    c_jpy = ws_ukjp.cell(r_cash, 3)
    assert c_gbp.value == pytest.approx(500.0)
    assert '"£"' in c_gbp.number_format
    assert c_jpy.value == pytest.approx(10000.0)
    assert '"¥"' in c_jpy.number_format

    # Also test direct Unicode ₹ and Unicode minus (−) via OCR JSON input
    unicode_json = tmp_path / "unicode_inr.json"
    unicode_json.write_text(
        json.dumps(
            {
                "tables": [
                    {
                        "title": "Direct Rupee Table",
                        "rows": [
                            ["Item", "2025"],
                            ["Gross sales", "₹12,34,567.89"],
                            ["Returns", "−34,567.89"],
                            ["Total sales", "₹12,00,000.00"],
                        ],
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    u_aud = tmp_path / "u_aud.json"
    u_xlsx = tmp_path / "u.xlsx"
    _, u_meta = _run_isolated(
        AUDIT_SCRIPT, [str(unicode_json), "--out", str(u_aud), "--strict"], tmp_path
    )
    assert u_meta["audit_summary"]["exact"] == 1
    _run_isolated(EXPORT_SCRIPT, [str(u_aud), "--out", str(u_xlsx)], tmp_path)
    wb_u = openpyxl.load_workbook(u_xlsx, data_only=False)
    ws_u = wb_u["Direct Rupee Table"]
    r_tot, c_tot = _find_cell_by_label(ws_u, "Total sales", col=2)
    assert c_tot.value == f"=SUM(B{r_tot - 2}:B{r_tot - 1})"
    assert '"₹"' in c_tot.number_format


def test_vertical_subtotals_grand_total_no_double_counting_and_running_subtotal(
    tmp_path: Path,
) -> None:
    """Verify nested vertical subtotals + grand total NEVER double-count, plus running-subtotal pattern."""
    pdf_path = _draw_table_pdf(
        tmp_path / "income_hierarchy.pdf",
        [
            {
                "title": "Consolidated Statements of Income",
                "units": "($ in millions, except per share data)",
                "rows": [
                    ["Line Item", "2025", "2024", "% Change"],
                    ["Revenue", "", "", ""],
                    ["Product sales", "$1,000.00", "$900.00", "11.1%"],
                    ["Service sales", "500.00", "400.00", "25.0%"],
                    ["Total revenue", "$1,500.00", "$1,300.00", "15.4%"],
                    ["Operating expenses", "", "", ""],
                    ["Research and development", "(200.00)", "(180.00)", "11.1%"],
                    ["Sales and marketing", "(300.00)", "(270.00)", "11.1%"],
                    ["Total operating expenses", "(500.00)", "(450.00)", "11.1%"],
                    ["Operating income", "$1,000.00", "$850.00", "17.6%"],
                    ["Earnings per share", "$2.50", "$2.10", "19.0%"],
                ],
                "col_widths": [210, 95, 95, 80],
            },
            {
                "title": "Running Subtotal Income Statement",
                "units": "($ in millions)",
                "rows": [
                    ["Line Item", "FY 2025"],
                    ["Product revenue", "$842.60"],
                    ["Subscription services", "418.90"],
                    ["Total revenue", "1,261.50"],
                    ["Cost of revenue", "(438.20)"],
                    ["Research and development", "(214.50)"],
                    ["Sales and general admin", "(186.30)"],
                    ["Operating income", "422.50"],
                ],
                "col_widths": [240, 120],
            },
        ],
    )

    tables_json = tmp_path / "hier_tables.json"
    audited_json = tmp_path / "hier_audited.json"
    out_xlsx = tmp_path / "hier.xlsx"

    _run_isolated(EXTRACT_SCRIPT, ["extract", str(pdf_path), "--out", str(tables_json)], tmp_path)
    _, aud_meta = _run_isolated(
        AUDIT_SCRIPT, [str(tables_json), "--out", str(audited_json), "--strict"], tmp_path
    )
    assert aud_meta["audit_summary"]["all_passed"] is True
    # Sheet 1: 3 subtotals x 2 years = 6; Sheet 2: 2 subtotals = 2 -> total 8 exact checks
    assert aud_meta["audit_summary"]["exact"] == 8

    _, exp_meta = _run_isolated(
        EXPORT_SCRIPT, [str(audited_json), "--out", str(out_xlsx)], tmp_path
    )
    assert exp_meta["formulas_written"] == 8

    wb = openpyxl.load_workbook(out_xlsx, data_only=False)
    ws1 = wb[exp_meta["table_sheets"][0]]
    r_prod, _ = _find_cell_by_label(ws1, "Product sales")
    r_serv, _ = _find_cell_by_label(ws1, "Service sales")
    r_trev, c_trev = _find_cell_by_label(ws1, "Total revenue")
    r_rd, _ = _find_cell_by_label(ws1, "Research and development")
    r_sm, _ = _find_cell_by_label(ws1, "Sales and marketing")
    r_topex, c_topex = _find_cell_by_label(ws1, "Total operating expenses")
    _, c_opinc = _find_cell_by_label(ws1, "Operating income")
    _, c_eps = _find_cell_by_label(ws1, "Earnings per share")

    assert c_trev.value == f"=SUM(B{r_prod}:B{r_serv})"
    assert c_topex.value == f"=SUM(B{r_rd}:B{r_sm})"
    # CRITICAL: Operating income must sum ONLY the two subtotal cells, NOT detail rows!
    assert c_opinc.value == f"=SUM(B{r_trev},B{r_topex})"
    # EPS must remain a plain value, never a SUM formula, and % Change col must not be summed
    assert c_eps.data_type == "n"
    assert c_eps.value == pytest.approx(2.50)
    assert ws1.cell(r_trev, 4).data_type != "f"

    # Sheet 2: Running subtotal Operating income = SUM(Total revenue : SG&A)
    ws2 = wb[exp_meta["table_sheets"][1]]
    r2_trev, c2_trev = _find_cell_by_label(ws2, "Total revenue")
    r2_sga, _ = _find_cell_by_label(ws2, "Sales and general admin")
    _, c2_opinc = _find_cell_by_label(ws2, "Operating income")
    assert c2_trev.value == f"=SUM(B{r2_trev - 2}:B{r2_trev - 1})"
    assert c2_opinc.value == f"=SUM(B{r2_trev}:B{r2_sga})"


def test_cross_footing_exact_rounding_and_mismatch_plus_force_formulas(tmp_path: Path) -> None:
    """Verify horizontal cross-footing, Σ exact, Σ≈ rounding, Σ! mismatch, --strict, --force-formulas."""
    pdf_path = _draw_table_pdf(
        tmp_path / "quarterly_crossfoot.pdf",
        [
            {
                "title": "Quarterly Segment Revenue",
                "units": "($ in millions)",
                "rows": [
                    ["Segment", "Q1", "Q2", "Q3", "Q4", "Total"],
                    ["North", "100.0", "200.0", "300.0", "400.0", "1,000.0"],  # Exact Σ
                    ["South", "10.1", "10.1", "10.1", "10.1", "40.5"],  # Rounding Σ≈ (+0.1)
                    ["West", "100.0", "200.0", "300.0", "400.0", "1,500.0"],  # Mismatch Σ! (+500.0)
                    ["Total", "210.1", "410.1", "610.1", "810.1", "2,540.5"],  # Exact vertical
                ],
                "col_widths": [110, 72, 72, 72, 72, 82],
            }
        ],
    )

    tables_json = tmp_path / "cf_tables.json"
    audited_json = tmp_path / "cf_audited.json"
    audit_md = tmp_path / "cf_audit.md"
    default_xlsx = tmp_path / "cf_default.xlsx"
    forced_xlsx = tmp_path / "cf_forced.xlsx"

    _run_isolated(EXTRACT_SCRIPT, ["extract", str(pdf_path), "--out", str(tables_json)], tmp_path)

    # --strict must return exit code 2 when Σ! mismatch exists
    proc_strict, aud_meta = _run_isolated(
        AUDIT_SCRIPT,
        [
            str(tables_json),
            "--out",
            str(audited_json),
            "--report",
            str(audit_md),
            "--rounding-tol",
            "2",
            "--strict",
        ],
        tmp_path,
        expect_ok=False,
    )
    assert proc_strict.returncode == 2
    summary = aud_meta["audit_summary"]
    assert summary["all_passed"] is False
    assert summary["exact"] >= 6
    assert summary["rounding"] >= 1
    assert summary["mismatch"] >= 1

    md_text = audit_md.read_text(encoding="utf-8")
    assert "Σ" in md_text and "Σ≈" in md_text and "Σ!" in md_text
    assert "1500.0" in md_text and "1000.0" in md_text

    # Default export: exact & rounding -> live =SUM(...); mismatch -> reported value PRESERVED + flagged!
    _, exp_def = _run_isolated(
        EXPORT_SCRIPT, [str(audited_json), "--out", str(default_xlsx)], tmp_path
    )
    assert exp_def["mismatches_flagged"] >= 1

    wb_def = openpyxl.load_workbook(default_xlsx, data_only=False)
    ws_def = wb_def[exp_def["table_sheets"][0]]
    r_north, c_north_tot = _find_cell_by_label(ws_def, "North", col=6)
    r_south, c_south_tot = _find_cell_by_label(ws_def, "South", col=6)
    _, c_west_tot = _find_cell_by_label(ws_def, "West", col=6)

    assert c_north_tot.data_type == "f"
    assert c_north_tot.value == f"=SUM(B{r_north}:E{r_north})"
    assert c_south_tot.data_type == "f"
    assert c_south_tot.value == f"=SUM(B{r_south}:E{r_south})"
    assert c_south_tot.comment is not None and "Σ≈" in c_south_tot.comment.text

    # Mismatch cell MUST preserve reported 1500.0, NOT silently overwrite with formula!
    assert c_west_tot.data_type == "n"
    assert c_west_tot.value == pytest.approx(1500.0)
    assert c_west_tot.comment is not None
    assert "1000.0" in c_west_tot.comment.text and "1500.0" in c_west_tot.comment.text
    assert c_west_tot.fill.fill_type == "solid"
    assert c_west_tot.fill.fgColor.rgb.endswith("FCE8E6")

    # Audit Summary must prominently list mismatch
    audit_ws = wb_def["Audit Summary"]
    summary_dump = "\n".join(_sheet_text_values(audit_ws))
    assert "MISMATCHES" in summary_dump
    assert "Σ!" in summary_dump

    # --force-formulas: mismatch cell gets live =SUM(...) AND remains flagged!
    _, exp_frc = _run_isolated(
        EXPORT_SCRIPT,
        [str(audited_json), "--out", str(forced_xlsx), "--force-formulas"],
        tmp_path,
    )
    assert exp_frc["mismatches_flagged"] >= 1
    assert exp_frc["formulas_written"] > exp_def["formulas_written"]

    wb_frc = openpyxl.load_workbook(forced_xlsx, data_only=False)
    ws_frc = wb_frc[exp_frc["table_sheets"][0]]
    r_west_f, c_west_f = _find_cell_by_label(ws_frc, "West", col=6)
    assert c_west_f.data_type == "f"
    assert c_west_f.value == f"=SUM(B{r_west_f}:E{r_west_f})"
    assert c_west_f.comment is not None and "--force-formulas" in c_west_f.comment.text


# ---------------------------------------------------------------------------
# 4. Multi-Page Stitching & Rotated/Cropped PDFs
# ---------------------------------------------------------------------------


def test_multipage_continuation_stitching(tmp_path: Path) -> None:
    """Two-page continuation schedule stitched with --stitch sums across pages and preserves page/bbox."""
    pdf_path = _draw_table_pdf(
        tmp_path / "multipage_schedule.pdf",
        [
            {
                "title": "Consolidated Balance Sheet",
                "units": "($ in millions)",
                "rows": [
                    ["Asset Class", "2025", "2024"],
                    ["Cash and equivalents", "$400.00", "$350.00"],
                    ["Accounts receivable", "250.00", "200.00"],
                    ["Inventory", "150.00", "100.00"],
                ],
                "col_widths": [220, 110, 110],
            },
            {
                "title": "Consolidated Balance Sheet (Continued)",
                "units": "($ in millions)",
                "rows": [
                    ["Asset Class", "2025", "2024"],
                    ["Property and equipment", "600.00", "550.00"],
                    ["Goodwill and intangibles", "300.00", "300.00"],
                    ["Total assets", "$1,700.00", "$1,500.00"],
                ],
                "col_widths": [220, 110, 110],
            },
        ],
    )

    tables_json = tmp_path / "mp_tables.json"
    audited_json = tmp_path / "mp_audited.json"
    out_xlsx = tmp_path / "mp.xlsx"

    _, ext_meta = _run_isolated(
        EXTRACT_SCRIPT, ["extract", str(pdf_path), "--out", str(tables_json)], tmp_path
    )
    assert ext_meta["tables"] == 2

    _, aud_meta = _run_isolated(
        AUDIT_SCRIPT,
        [str(tables_json), "--stitch", "--out", str(audited_json), "--strict"],
        tmp_path,
    )
    assert aud_meta["audit_summary"]["tables_audited"] == 1
    assert aud_meta["audit_summary"]["exact"] == 2
    assert aud_meta["audit_summary"]["all_passed"] is True

    audited_doc = json.loads(audited_json.read_text(encoding="utf-8"))
    stitched = audited_doc["tables"][0]
    assert stitched["pages"] == [1, 2]
    # Header row + 5 detail rows + 1 total row = 7 rows (repeated header stripped!)
    assert len(stitched["rows"]) == 7

    _, exp_meta = _run_isolated(
        EXPORT_SCRIPT, [str(audited_json), "--out", str(out_xlsx)], tmp_path
    )
    assert exp_meta["formulas_written"] == 2

    wb = openpyxl.load_workbook(out_xlsx, data_only=False)
    ws = wb[exp_meta["table_sheets"][0]]
    r_cash, _ = _find_cell_by_label(ws, "Cash and equivalents")
    r_gw, _ = _find_cell_by_label(ws, "Goodwill and intangibles")
    r_tot, c_tot_2025 = _find_cell_by_label(ws, "Total assets", col=2)
    assert c_tot_2025.value == f"=SUM(B{r_cash}:B{r_gw})"
    assert ws.cell(r_tot, 3).value == f"=SUM(C{r_cash}:C{r_gw})"

    prov_ws = wb["Provenance"]
    prov_pages = {prov_ws.cell(r, 3).value for r in range(2, prov_ws.max_row + 1)}
    assert {1, 2}.issubset(prov_pages)


def test_rotated_cropped_pdf_extraction(tmp_path: Path) -> None:
    """Verify CropBox offset AND 90-degree landscape-rotated pages extract cleanly with valid bboxes."""
    # 1) Upright table with non-zero CropBox offset
    raw_pdf = _draw_table_pdf(
        tmp_path / "raw_crop.pdf",
        [
            {
                "title": "Cropped Schedule",
                "units": "($ in millions)",
                "rows": [
                    ["Item", "2025", "2024"],
                    ["Alpha", "500.00", "400.00"],
                    ["Beta", "300.00", "250.00"],
                    ["Total", "800.00", "650.00"],
                ],
                "col_widths": [160, 100, 100],
            }
        ],
    )
    crop_pdf = tmp_path / "cropped.pdf"
    page = PdfReader(str(raw_pdf)).pages[0]
    page.cropbox.lower_left = (30, 560)
    page.cropbox.upper_right = (460, 770)
    writer = PdfWriter()
    writer.add_page(page)
    with crop_pdf.open("wb") as fh:
        writer.write(fh)

    crop_tables = tmp_path / "crop_tables.json"
    crop_aud = tmp_path / "crop_aud.json"
    crop_xlsx = tmp_path / "crop.xlsx"
    _, ext_meta = _run_isolated(
        EXTRACT_SCRIPT, ["extract", str(crop_pdf), "--out", str(crop_tables)], tmp_path
    )
    assert ext_meta["tables"] == 1
    tables_doc = json.loads(crop_tables.read_text(encoding="utf-8"))
    for row in tables_doc["tables"][0]["rows"]:
        for cell in row:
            if cell["bbox"] is not None:
                l, t, r, b = cell["bbox"]
                assert 0 <= l < r <= 430.5 and 0 <= t < b <= 210.5

    _, aud_meta = _run_isolated(
        AUDIT_SCRIPT, [str(crop_tables), "--out", str(crop_aud), "--strict"], tmp_path
    )
    assert aud_meta["audit_summary"]["exact"] == 2
    _, exp_meta = _run_isolated(
        EXPORT_SCRIPT, [str(crop_aud), "--out", str(crop_xlsx)], tmp_path
    )
    assert exp_meta["formulas_written"] == 2

    # 2) Landscape 90-degree rotated page: content rotated +90 deg inside portrait MediaBox,
    #    paired with /Rotate 90 so it displays upright horizontally on a landscape page.
    raw_land = tmp_path / "raw_land.pdf"
    c = Canvas(str(raw_land), pagesize=(612, 792), invariant=1)
    c.saveState()
    c.translate(612, 0)
    c.rotate(90)
    c.setFont("Helvetica-Bold", 12)
    c.drawString(60, 560, "Landscape Rotated Exhibit")
    c.setFont("Helvetica-Oblique", 9)
    c.drawString(60, 544, "($ in millions)")
    tbl = Table(
        [
            ["Item", "2025", "2024"],
            ["Division A", "500.00", "400.00"],
            ["Division B", "300.00", "250.00"],
            ["Total", "800.00", "650.00"],
        ],
        colWidths=[160, 100, 100],
        rowHeights=[24] * 4,
    )
    tbl.setStyle(
        TableStyle(
            [
                ("FONT", (0, 0), (-1, -1), "Helvetica", 9.5),
                ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
                ("ALIGN", (0, 0), (0, -1), "LEFT"),
            ]
        )
    )
    tbl.wrapOn(c, 500, 300)
    tbl.drawOn(c, 60, 430)
    c.restoreState()
    c.showPage()
    c.save()

    rot_pdf = tmp_path / "rotated_landscape.pdf"
    rpage = PdfReader(str(raw_land)).pages[0]
    rpage.rotate(90)
    rw = PdfWriter()
    rw.add_page(rpage)
    with rot_pdf.open("wb") as fh:
        rw.write(fh)

    rot_tables = tmp_path / "rot_tables.json"
    rot_aud = tmp_path / "rot_aud.json"
    rot_xlsx = tmp_path / "rot.xlsx"
    _, rot_ext = _run_isolated(
        EXTRACT_SCRIPT, ["extract", str(rot_pdf), "--out", str(rot_tables)], tmp_path
    )
    assert rot_ext["tables"] == 1
    rot_doc = json.loads(rot_tables.read_text(encoding="utf-8"))
    for row in rot_doc["tables"][0]["rows"]:
        for cell in row:
            if cell["bbox"] is not None:
                l, t, r, b = cell["bbox"]
                assert r > l and b > t
    _, rot_aud_meta = _run_isolated(
        AUDIT_SCRIPT, [str(rot_tables), "--out", str(rot_aud), "--strict"], tmp_path
    )
    assert rot_aud_meta["audit_summary"]["exact"] == 2
    _, rot_exp_meta = _run_isolated(
        EXPORT_SCRIPT, [str(rot_aud), "--out", str(rot_xlsx)], tmp_path
    )
    assert rot_exp_meta["formulas_written"] == 2


def test_split_currency_prefix_gluing_in_pdf(tmp_path: Path) -> None:
    """10-K filings often place '$' left-aligned 30+ pt away from right-aligned numbers; verify gluing."""
    pdf_path = tmp_path / "split_currency.pdf"
    c = Canvas(str(pdf_path), pagesize=(612, 792), invariant=1)
    c.setFont("Helvetica-Bold", 11)
    c.drawString(50, 740, "Split Currency Column Statement")
    c.setFont("Helvetica-Bold", 9.5)
    c.drawString(50, 715, "Line Item")
    c.drawRightString(340, 715, "2025")
    c.drawRightString(450, 715, "2024")
    c.setFont("Helvetica", 9.5)
    rows = [
        ("Cash and equivalents", "$", "1,250", "$", "1,100"),
        ("Marketable securities", "", "750", "", "400"),
        ("Total cash and securities", "$", "2,000", "$", "1,500"),
    ]
    y = 690
    for label, s1, v1, s2, v2 in rows:
        c.drawString(50, y, label)
        if s1:
            c.drawString(285, y, s1)
        c.drawRightString(340, y, v1)
        if s2:
            c.drawString(395, y, s2)
        c.drawRightString(450, y, v2)
        y -= 22
    c.showPage()
    c.save()

    tables_json = tmp_path / "split_tables.json"
    audited_json = tmp_path / "split_audited.json"
    out_xlsx = tmp_path / "split.xlsx"

    _, ext = _run_isolated(
        EXTRACT_SCRIPT, ["extract", str(pdf_path), "--out", str(tables_json)], tmp_path
    )
    assert ext["tables"] == 1
    tdoc = json.loads(tables_json.read_text(encoding="utf-8"))
    assert len(tdoc["tables"][0]["rows"][0]) == 3, "Split '$' must be glued, not its own column"
    assert tdoc["tables"][0]["rows"][1][1]["currency"] == "$"

    _, aud = _run_isolated(
        AUDIT_SCRIPT, [str(tables_json), "--out", str(audited_json), "--strict"], tmp_path
    )
    assert aud["audit_summary"]["exact"] == 2

    _, exp = _run_isolated(EXPORT_SCRIPT, [str(audited_json), "--out", str(out_xlsx)], tmp_path)
    assert exp["formulas_written"] == 2
    wb = openpyxl.load_workbook(out_xlsx, data_only=False)
    ws = wb[exp["table_sheets"][0]]
    _, cash_cell = _find_cell_by_label(ws, "Cash and equivalents", col=2)
    assert cash_cell.value == pytest.approx(1250.0)
    assert "$" in cash_cell.number_format


def test_adversarial_number_rejections_and_mixed_currency_guard(tmp_path: Path) -> None:
    """Ambiguous tokens remain literal text and mixed-currency columns are never summed together."""
    adv_json = tmp_path / "adversarial_nums.json"
    adv_json.write_text(
        json.dumps(
            {
                "tables": [
                    {
                        "title": "Ambiguous Tokens",
                        "rows": [
                            ["Code", "Value"],
                            ["Leading zero", "00123"],
                            ["Too many digits", "1234567890123456"],
                            ["Conflicting currency", "$€100"],
                            ["Double currency", "$100 USD"],
                            ["Double sign", "($-100)"],
                            ["Trailing minus", "(1)-"],
                            ["Hex", "0x10"],
                            ["Scientific", "1e6"],
                            ["NaN literal", "NaN"],
                            ["Formula literal", "=1+1"],
                            ["Total", "100"],
                        ],
                    },
                    {
                        "title": "Mixed Currency Column",
                        "rows": [
                            ["Entity", "Amount"],
                            ["US Unit", "$100.00"],
                            ["EU Unit", "€200.00"],
                            ["Total", "$300.00"],
                        ],
                    },
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    aud_json = tmp_path / "adv_aud.json"
    _, meta = _run_isolated(AUDIT_SCRIPT, [str(adv_json), "--out", str(aud_json)], tmp_path)
    assert meta["audit_summary"]["total_checks"] == 0

    doc = json.loads(aud_json.read_text(encoding="utf-8"))
    amb_rows = doc["tables"][0]["rows"]
    for row in amb_rows[1:-1]:
        assert row[1]["kind"] == "text", f"Ambiguous token parsed as number: {row[1]}"
        assert row[1]["value"] is None
    assert doc["tables"][1]["subtotals"] == [], "Mixed USD+EUR column must NOT be summed!"


# ---------------------------------------------------------------------------
# 5. Scanned / Image-Only PDF, Invisible OCR Layer, Simplified JSON & CSV Fallback
# ---------------------------------------------------------------------------


def test_scanned_image_only_invisible_ocr_and_fallback_pipeline(tmp_path: Path) -> None:
    """Verify image-only & render-mode-3 scanned PDFs flag needs_ocr=true, and OCR JSON/CSV flows work."""
    png_bytes = _make_table_png_bytes(
        [
            "Consolidated Income Statement (in millions)",
            "Line Item                 2025        2024",
            "Revenue                 $1,250      $1,100",
            "Cost of revenue          (450)       (400)",
            "Gross profit              $800        $700",
        ]
    )

    # Case A: Pure raster image PDF (0 text tokens)
    scanned_pdf = tmp_path / "scanned_only.pdf"
    c = Canvas(str(scanned_pdf), pagesize=(612, 792))
    c.drawImage(ImageReader(io.BytesIO(png_bytes)), 36, 72, width=540, height=660)
    c.showPage()
    c.save()

    scan_a = tmp_path / "scan_a.json"
    _, meta_a = _run_isolated(
        EXTRACT_SCRIPT, ["scan", str(scanned_pdf), "--out", str(scan_a)], tmp_path
    )
    assert meta_a["ocr_pages"] == [1]
    doc_a = json.loads(scan_a.read_text(encoding="utf-8"))
    assert doc_a["scan_summary"]["pages"][0]["needs_ocr"] is True
    assert doc_a["scan_summary"]["pages"][0]["text_tokens"] == 0

    # Extract on scanned PDF should not crash and must emit warning
    ext_a = tmp_path / "ext_a.json"
    _, ext_meta_a = _run_isolated(
        EXTRACT_SCRIPT, ["extract", str(scanned_pdf), "--out", str(ext_a)], tmp_path
    )
    assert ext_meta_a["tables"] == 0
    assert ext_meta_a["ocr_pages"] == [1]

    # Case B: Raster image + invisible OCR text layer (text render mode 3)
    invis_pdf = tmp_path / "scanned_invisible_ocr.pdf"
    c2 = Canvas(str(invis_pdf), pagesize=(612, 792))
    c2.drawImage(ImageReader(io.BytesIO(png_bytes)), 36, 72, width=540, height=660)
    t_obj = c2.beginText(60, 700)
    t_obj.setTextRenderMode(3)
    t_obj.setFont("Helvetica", 12)
    t_obj.textLine("Revenue 1,250 1,100 Cost (450) (400) Gross profit 800 700")
    c2.drawText(t_obj)
    c2.showPage()
    c2.save()

    scan_b = tmp_path / "scan_b.json"
    _, meta_b = _run_isolated(
        EXTRACT_SCRIPT, ["scan", str(invis_pdf), "--out", str(scan_b)], tmp_path
    )
    assert meta_b["ocr_pages"] == [1]
    doc_b = json.loads(scan_b.read_text(encoding="utf-8"))
    assert doc_b["scan_summary"]["pages"][0]["needs_ocr"] is True
    assert doc_b["scan_summary"]["pages"][0]["text_tokens"] == 0

    # Case C: Simplified OCR JSON fallback -> audit_subtotals -> export_workbook
    ocr_json = tmp_path / "ocr_tables.json"
    ocr_json.write_text(
        json.dumps(
            {
                "source": {"filename": "scanned_only.pdf", "extraction_mode": "vision_ocr"},
                "tables": [
                    {
                        "title": "Consolidated Statements of Income",
                        "units": "in millions",
                        "pages": [1],
                        "rows": [
                            ["Line Item", "2025", "2024"],
                            ["Revenue", "$1,250", "$1,100"],
                            ["Cost of revenue", "(450)", "(400)"],
                            ["Gross profit", "$800", "$700"],
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    ocr_audited = tmp_path / "ocr_audited.json"
    ocr_xlsx = tmp_path / "ocr.xlsx"
    _, ocr_aud_meta = _run_isolated(
        AUDIT_SCRIPT, [str(ocr_json), "--out", str(ocr_audited), "--strict"], tmp_path
    )
    assert ocr_aud_meta["audit_summary"]["exact"] == 2
    assert ocr_aud_meta["audit_summary"]["all_passed"] is True

    _, ocr_exp_meta = _run_isolated(
        EXPORT_SCRIPT, [str(ocr_audited), "--out", str(ocr_xlsx)], tmp_path
    )
    assert ocr_exp_meta["formulas_written"] == 2
    wb_ocr = openpyxl.load_workbook(ocr_xlsx, data_only=False)
    ws_ocr = wb_ocr[ocr_exp_meta["table_sheets"][0]]
    r_gp, c_gp = _find_cell_by_label(ws_ocr, "Gross profit", col=2)
    assert c_gp.value == f"=SUM(B{r_gp - 2}:B{r_gp - 1})"

    # Case D: CSV input fallback -> audit_subtotals -> export_workbook
    csv_path = tmp_path / "schedule.csv"
    csv_path.write_text(
        "Item,2025,2024\nCash,$500,$400\nInvestments,$300,$200\nTotal,$800,$600\n",
        encoding="utf-8",
    )
    csv_audited = tmp_path / "csv_audited.json"
    csv_xlsx = tmp_path / "csv.xlsx"
    _, csv_aud_meta = _run_isolated(
        AUDIT_SCRIPT, [str(csv_path), "--out", str(csv_audited), "--strict"], tmp_path
    )
    assert csv_aud_meta["audit_summary"]["exact"] == 2
    _, csv_exp_meta = _run_isolated(
        EXPORT_SCRIPT, [str(csv_audited), "--out", str(csv_xlsx)], tmp_path
    )
    assert csv_exp_meta["formulas_written"] == 2


# ---------------------------------------------------------------------------
# 6. Hostile / Broken Inputs, Formula Injection, Control Chars, Sheet Titles
# ---------------------------------------------------------------------------


def test_hostile_and_broken_inputs(tmp_path: Path) -> None:
    """Encrypted, corrupted, truncated, empty, missing, bad-pages, and single-column inputs."""
    # Encrypted PDF
    enc_pdf = tmp_path / "encrypted.pdf"
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    writer.encrypt("secret-password")
    with enc_pdf.open("wb") as fh:
        writer.write(fh)
    proc, err = _run_isolated(EXTRACT_SCRIPT, ["scan", str(enc_pdf)], tmp_path, expect_ok=False)
    assert proc.returncode != 0
    assert err["ok"] is False
    assert err["error"] == "encrypted_pdf"

    # Corrupted / truncated PDF
    corrupt_pdf = tmp_path / "corrupt.pdf"
    corrupt_pdf.write_bytes(b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog ")
    proc, err = _run_isolated(EXTRACT_SCRIPT, ["extract", str(corrupt_pdf)], tmp_path, expect_ok=False)
    assert proc.returncode != 0
    assert err["ok"] is False

    # Zero-byte file
    zero_pdf = tmp_path / "zero.pdf"
    zero_pdf.write_bytes(b"")
    proc, err = _run_isolated(EXTRACT_SCRIPT, ["scan", str(zero_pdf)], tmp_path, expect_ok=False)
    assert proc.returncode != 0
    assert err["ok"] is False

    # Non-existent file (extract, audit, export)
    missing = tmp_path / "does_not_exist.pdf"
    for script, args in (
        (EXTRACT_SCRIPT, ["scan", str(missing)]),
        (AUDIT_SCRIPT, [str(missing)]),
        (EXPORT_SCRIPT, [str(missing), "--out", str(tmp_path / "x.xlsx")]),
    ):
        proc, err = _run_isolated(script, args, tmp_path, expect_ok=False)
        assert proc.returncode != 0
        assert err["ok"] is False

    # Empty / blank 1-page PDF -> exit 0, 0 tables
    blank_pdf = tmp_path / "blank.pdf"
    w_blank = PdfWriter()
    w_blank.add_blank_page(width=612, height=792)
    with blank_pdf.open("wb") as fh:
        w_blank.write(fh)
    _, blank_doc = _run_isolated(EXTRACT_SCRIPT, ["extract", str(blank_pdf)], tmp_path)
    assert blank_doc["tables"] == []
    assert blank_doc["source"]["page_count"] == 1

    # Invalid page range
    proc, err = _run_isolated(
        EXTRACT_SCRIPT, ["extract", str(blank_pdf), "--pages", "99"], tmp_path, expect_ok=False
    )
    assert proc.returncode != 0
    assert err["ok"] is False

    # Single-column non-numeric table JSON -> clean audit + export with 0 subtotals
    single_col = tmp_path / "single_col.json"
    single_col.write_text(
        json.dumps(
            {
                "tables": [
                    {
                        "title": "Notes Only",
                        "rows": [["Note"], ["All figures unaudited"], ["See footnote 1"]],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    sc_aud = tmp_path / "sc_aud.json"
    sc_xlsx = tmp_path / "sc.xlsx"
    _, sc_aud_meta = _run_isolated(
        AUDIT_SCRIPT, [str(single_col), "--out", str(sc_aud), "--strict"], tmp_path
    )
    assert sc_aud_meta["audit_summary"]["total_checks"] == 0
    assert sc_aud_meta["audit_summary"]["all_passed"] is True
    _, sc_exp_meta = _run_isolated(EXPORT_SCRIPT, [str(sc_aud), "--out", str(sc_xlsx)], tmp_path)
    assert sc_exp_meta["ok"] is True
    assert sc_exp_meta["formulas_written"] == 0


def test_formula_injection_control_chars_sheet_titles_and_raw_export(tmp_path: Path) -> None:
    """Verify Excel formula injection neutralization, illegal chars, sheet deduping, --no-provenance."""
    injection_payloads = [
        '=HYPERLINK("http://evil.invalid","Click")',
        "+cmd|' /C calc'!A0",
        "-2+3+cmd|' /C calc'!A0",
        "@SUM(1+1)*cmd|' /C calc'!A0",
        "\t=1+1",
        "\r=1+1",
    ]
    long_title = "Consolidated Quarterly Financial Performance Summary 2025 Extra Long"
    hostile_json = tmp_path / "hostile.json"
    hostile_json.write_text(
        json.dumps(
            {
                "source": {"filename": "hostile.pdf", "sha256": "a" * 64, "extraction_mode": "ocr"},
                "tables": [
                    {
                        "title": "Q1/Q2: Revenue [Draft]*?\\",
                        "units": "($ in millions)",
                        "pages": [1],
                        "rows": [
                            ["Line Item", "2025"],
                            [injection_payloads[0], "$500.00"],
                            [injection_payloads[1], "($100.00)"],
                            [injection_payloads[2], "-50.00"],
                            [injection_payloads[3], "$200.00"],
                            [injection_payloads[4], "100.00"],
                            [injection_payloads[5], "50.00"],
                            ["Control\x00\x07\x1fChars", "$100.00"],
                            ["Total", "$800.00"],
                        ],
                    },
                    {
                        "title": "Q1'25 Summary",
                        "pages": [2],
                        "rows": [["Metric", "2025"], ["A", "10"], ["B", "20"], ["Total", "30"]],
                    },
                    {
                        "title": long_title,
                        "pages": [3],
                        "rows": [["Metric", "2025"], ["X", "5"], ["Y", "5"], ["Total", "10"]],
                    },
                    {
                        "title": long_title,
                        "pages": [4],
                        "rows": [["Metric", "2025"], ["P", "7"], ["Q", "3"], ["Total", "10"]],
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    audited_json = tmp_path / "hostile_audited.json"
    out_xlsx = tmp_path / "hostile.xlsx"
    raw_xlsx = tmp_path / "raw_noprov.xlsx"

    _, aud_meta = _run_isolated(
        AUDIT_SCRIPT, [str(hostile_json), "--out", str(audited_json), "--strict"], tmp_path
    )
    assert aud_meta["audit_summary"]["exact"] == 4

    _, exp_meta = _run_isolated(
        EXPORT_SCRIPT, [str(audited_json), "--out", str(out_xlsx)], tmp_path
    )
    assert exp_meta["ok"] is True
    assert exp_meta["formulas_written"] == 4

    wb = openpyxl.load_workbook(out_xlsx, data_only=False)
    table_sheets = exp_meta["table_sheets"]
    assert len(table_sheets) == 4
    assert len(set(table_sheets)) == 4
    for sname in table_sheets:
        assert len(sname) <= 31
        assert not re.search(r"[\[\]:*?/\\]", sname)

    ws0 = wb[table_sheets[0]]
    # Verify every formula-injection label is strictly neutralized as string (NEVER data_type='f'!)
    for offset in range(len(injection_payloads)):
        label_cell = ws0.cell(5 + offset, 1)
        assert label_cell.data_type == "s", f"Injection payload became formula: {label_cell.value!r}"
        assert label_cell.number_format == "@"
        assert isinstance(label_cell.value, str)
        assert label_cell.value.startswith("'"), (
            f"Injection payload not neutralized with leading quote: {label_cell.value!r}"
        )

    # Verify control chars stripped cleanly
    ctrl_cell = ws0.cell(5 + len(injection_payloads), 1)
    assert ctrl_cell.value == "ControlChars"

    # Verify real accounting negatives remained numeric floats (NOT neutralized as strings!)
    assert ws0.cell(6, 2).data_type == "n" and ws0.cell(6, 2).value == pytest.approx(-100.0)
    assert ws0.cell(7, 2).data_type == "n" and ws0.cell(7, 2).value == pytest.approx(-50.0)
    # Verify Total still got live =SUM(...) formula
    tot_cell = ws0.cell(5 + len(injection_payloads) + 1, 2)
    assert tot_cell.data_type == "f"
    assert tot_cell.value == "=SUM(B5:B11)"

    # Verify apostrophe sheet name escaped properly in Audit Summary cross-sheet formula
    audit_ws = wb["Audit Summary"]
    audit_formulas = [
        cell.value
        for row in audit_ws.iter_rows()
        for cell in row
        if cell.data_type == "f" and isinstance(cell.value, str)
    ]
    assert any("''" in f for f in audit_formulas), (
        f"Apostrophe sheet ref not escaped in Audit Summary: {audit_formulas}"
    )

    # Verify raw un-audited JSON + --no-provenance works cleanly
    _, raw_meta = _run_isolated(
        EXPORT_SCRIPT, [str(hostile_json), "--out", str(raw_xlsx), "--no-provenance"], tmp_path
    )
    assert raw_meta["ok"] is True
    wb_raw = openpyxl.load_workbook(raw_xlsx, data_only=False)
    assert "Provenance" not in wb_raw.sheetnames
    assert "Audit Summary" in wb_raw.sheetnames


def test_code_review_regressions_cp1252_tight_currency_and_malformed_json(
    tmp_path: Path,
) -> None:
    """Regression coverage for #25/#29: cp1252 stdout/stdin, tight currencies, malformed JSON."""
    cp1252_env = os.environ.copy()
    cp1252_env["PYTHONPATH"] = ""
    cp1252_env["PYTHONDONTWRITEBYTECODE"] = "1"
    cp1252_env["PYTHONIOENCODING"] = "cp1252"
    cp1252_env["PYTHONUTF8"] = "0"

    # 1) audit_subtotals.py under cp1252 + PYTHONUTF8=0 (with Σ! mismatch, both w/ and w/o --out)
    iso_aud = tmp_path / "iso_cp1252_aud"
    iso_aud.mkdir()
    aud_script = iso_aud / AUDIT_SCRIPT.name
    shutil.copy2(AUDIT_SCRIPT, aud_script)

    mismatch_in = tmp_path / "cp1252_mismatch.json"
    mismatch_in.write_text(
        json.dumps(
            {
                "tables": [
                    {
                        "title": "CP1252 & Defensive Values",
                        "rows": [
                            ["Item", "2025", "Note"],
                            ["A", "100", "CADET"],
                            ["B", "200", "USDfoo"],
                            ["Total", "450", "EURbar"],
                            [
                                {"text": "BadBool", "role": "row_label"},
                                {"text": "", "value": True, "role": "data"},
                                {"text": "", "value": "NaN", "role": "data"},
                            ],
                            [
                                {"text": "BadInf", "role": "row_label"},
                                {"text": "", "value": "Infinity", "role": "data"},
                                {"text": "INRtest", "role": "data"},
                            ],
                        ],
                    }
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    # Without --out (stdout contains full audited JSON including Σ!)
    p_stdout = subprocess.run(
        [sys.executable, "-B", str(aud_script), str(mismatch_in)],
        cwd=str(iso_aud),
        env=cp1252_env,
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert p_stdout.returncode == 0, p_stdout.stderr.decode("utf-8", errors="replace")
    aud_stdout_doc = json.loads(p_stdout.stdout.decode("utf-8"))
    assert aud_stdout_doc["audit_summary"]["mismatch"] == 1
    rows_out = aud_stdout_doc["tables"][0]["rows"]
    for idx, tok in ((1, "CADET"), (2, "USDfoo"), (3, "EURbar"), (5, "INRtest")):
        assert rows_out[idx][2]["text"] == tok
        assert rows_out[idx][2]["kind"] == "text"
        assert rows_out[idx][2]["value"] is None
    assert rows_out[4][1]["value"] is None and rows_out[5][1]["value"] is None

    # With --out and --strict (stdout summary contains Σ! badge, exit code 2)
    aud_out_file = tmp_path / "cp1252_audited.json"
    p_out = subprocess.run(
        [sys.executable, "-B", str(aud_script), str(mismatch_in), "--out", str(aud_out_file), "--strict"],
        cwd=str(iso_aud),
        env=cp1252_env,
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert p_out.returncode == 2, p_out.stderr.decode("utf-8", errors="replace")
    summary_payload = json.loads(p_out.stdout.decode("utf-8"))
    assert summary_payload["audit_summary"]["mismatches"][0]["badge"] == "Σ!"

    # 2) Tight currency prefixes (USD100, EUR1.234,56, Rs500) in extract_tables.py PDF
    tight_pdf = _draw_table_pdf(
        tmp_path / "tight_currency.pdf",
        [
            {
                "title": "Tight Prefix Schedule",
                "rows": [
                    ["Item", "USD Col", "EUR Col", "INR Col"],
                    ["First", "USD100", "EUR1.234,56", "Rs500"],
                    ["Second", "USD250", "EUR765,44", "INR250"],
                    ["Total", "USD350", "EUR2.000,00", "Rs750"],
                ],
                "col_widths": [120, 110, 125, 110],
            }
        ],
    )
    tight_json = tmp_path / "tight_tables.json"
    _, tight_ext = _run_isolated(
        EXTRACT_SCRIPT, ["extract", str(tight_pdf), "--out", str(tight_json)], tmp_path
    )
    assert tight_ext["tables"] == 1
    tight_rows = json.loads(tight_json.read_text(encoding="utf-8"))["tables"][0]["rows"]
    assert tight_rows[1][1]["value"] == 100 and tight_rows[1][1]["currency"] == "USD"
    assert tight_rows[1][2]["value"] == pytest.approx(1234.56) and tight_rows[1][2]["currency"] == "€"
    assert tight_rows[1][3]["value"] == 500 and tight_rows[1][3]["currency"] == "₹"
    assert tight_rows[2][3]["value"] == 250 and tight_rows[2][3]["currency"] == "₹"

    tight_aud = tmp_path / "tight_aud.json"
    _, tight_aud_meta = _run_isolated(
        AUDIT_SCRIPT, [str(tight_json), "--out", str(tight_aud), "--strict"], tmp_path
    )
    assert tight_aud_meta["audit_summary"]["exact"] == 3

    # 3) export_workbook.py: \n=1+1 & \u00a0= injection, alphabetic footnotes, cp1252 UTF-8 stdin,
    #    and malformed bbox/target/sources resilience
    iso_exp = tmp_path / "iso_cp1252_exp"
    iso_exp.mkdir()
    exp_script = iso_exp / EXPORT_SCRIPT.name
    shutil.copy2(EXPORT_SCRIPT, exp_script)

    stdin_payload = {
        "source": {"filename": "stdin_€_₹.pdf", "sha256": "b" * 64, "extraction_mode": "ocr"},
        "tables": [
            {
                "title": "Stdin Hardening €",
                "pages": [1],
                "rows": [
                    [{"text": "Item", "role": "header"}, {"text": "2025", "role": "header"}],
                    [
                        {"text": "\n=1+1", "role": "row_label", "bbox": ["bad", None, 1, 2]},
                        {"text": "1,234 (a)", "role": "data", "page": 1, "bbox": [10, 20, 50, 30]},
                    ],
                    [
                        {"text": "\u00a0=HYPERLINK(\"x\")", "role": "row_label"},
                        {"text": "5,678 [b]", "role": "data", "page": 1},
                    ],
                    [
                        {"text": "Total", "role": "row_label"},
                        {"text": "6,912", "role": "total", "page": 1},
                    ],
                ],
                "subtotals": [
                    {
                        "id": "s1",
                        "direction": "vertical",
                        "kind": "subtotal",
                        "target": [3, 1],
                        "sources": [[1, 1], [2, 1]],
                        "expected": "6912",
                        "reported": "6912",
                        "delta": "0",
                        "status": "exact",
                        "badge": "Σ",
                        "label": "Total (2025)",
                    },
                    {
                        "id": "s_bad_target",
                        "direction": "vertical",
                        "kind": "subtotal",
                        "target": ["x", "y"],
                        "sources": [["bad", 1], [True, 1]],
                        "status": "exact",
                    },
                    {
                        "id": "s_bool_target",
                        "direction": "vertical",
                        "kind": "subtotal",
                        "target": [True, 1],
                        "sources": [[1, 1]],
                        "status": "exact",
                    },
                ],
            }
        ],
    }
    stdin_xlsx = tmp_path / "stdin_hardened.xlsx"
    stdin_bytes = b"\xef\xbb\xbf" + json.dumps(stdin_payload, ensure_ascii=False).encode("utf-8")
    p_exp = subprocess.run(
        [sys.executable, "-B", str(exp_script), "-", "--out", str(stdin_xlsx)],
        input=stdin_bytes,
        cwd=str(iso_exp),
        env=cp1252_env,
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert p_exp.returncode == 0, p_exp.stderr.decode("utf-8", errors="replace")
    exp_res = json.loads(p_exp.stdout.decode("utf-8"))
    assert exp_res["ok"] is True
    assert exp_res["formulas_written"] == 1

    wb_s = openpyxl.load_workbook(stdin_xlsx, data_only=False)
    ws_s = wb_s[exp_res["table_sheets"][0]]
    inj1, inj2 = ws_s.cell(5, 1), ws_s.cell(6, 1)
    for cell in (inj1, inj2):
        assert cell.data_type == "s"
        assert cell.number_format == "@"
        assert isinstance(cell.value, str) and cell.value.startswith("'")
    assert ws_s.cell(5, 2).value == pytest.approx(1234.0)
    assert ws_s.cell(6, 2).value == pytest.approx(5678.0)
    assert ws_s.cell(7, 2).data_type == "f" and ws_s.cell(7, 2).value == "=SUM(B5:B6)"

