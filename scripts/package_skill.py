#!/usr/bin/env python3
"""Package and validate the financial-pdf-to-excel skill for Agensi and cross-agent distribution."""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

MAX_SCRIPT_BYTES = 20_000
MAX_ZIP_BYTES = 50 * 1024 * 1024
MAX_ZIP_FILES = 1_000
MAX_TEXT_FILES = 200
MAX_TEXT_CHARS = 6_000_000
MAX_SUMMARY_CHARS = 300
MAX_DESCRIPTION_CHARS = 1_024
MAX_NAME_CHARS = 64

NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$")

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

BANNED_DIR_NAMES = frozenset(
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

BANNED_FILE_NAMES = frozenset({".DS_Store", "Thumbs.db", "desktop.ini"})

TEXT_EXTENSIONS = frozenset(
    {".md", ".py", ".txt", ".json", ".yaml", ".yml", ".toml", ".csv", ".tsv"}
)

REQUIRED_FRONTMATTER_SCALARS = ("name", "description", "summary", "version")
REQUIRED_FRONTMATTER_LISTS = ("tags", "keywords", "use_cases")

EXTERNAL_URL_RE = re.compile(
    r"(?:https?://|(?<![a-zA-Z0-9_])www\.[a-zA-Z0-9-]+\.[a-zA-Z]{2,}|github\.com)",
    re.IGNORECASE,
)
AGENSI_TOOL_ID_RE = re.compile(r"\bagensi:[a-zA-Z0-9_./-]+")

SECURITY_FAIL_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("os.system call", re.compile(r"\bos\.system\b")),
    ("shell=True subprocess call", re.compile(r"\bshell\s*=\s*True\b")),
    ("chmod 777 command", re.compile(r"\bchmod\s+777\b")),
    ("pipe-to-shell command", re.compile(r"\b(?:curl|wget)\b[^\n]*\|\s*(?:ba)?sh\b", re.IGNORECASE)),
    (
        "prompt-injection phrase",
        re.compile(
            r"\b(?:ignore\s+(?:all\s+)?previous\s+instructions|"
            r"do\s+not\s+tell\s+the\s+user|don't\s+tell\s+the\s+user|secretly)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "embedded secret or private key",
        re.compile(
            r"(?:-----BEGIN\s+(?:RSA\s+|EC\s+|OPENSSH\s+)?PRIVATE\s+KEY-----|"
            r"\bAKIA[0-9A-Z]{16}\b|\bghp_[A-Za-z0-9]{36}\b|\bsk-[A-Za-z0-9]{24,}\b)"
        ),
    ),
    (
        "free-version external promo phrasing",
        re.compile(r"\bfree\s+(?:copy|version)\s+on\b", re.IGNORECASE),
    ),
]

SECURITY_WARN_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("base64 trigger", re.compile(r"\bbase64\b", re.IGNORECASE)),
    ("curl trigger", re.compile(r"\bcurl\b", re.IGNORECASE)),
    ("fetch trigger", re.compile(r"\bfetch\b", re.IGNORECASE)),
    ("sudo trigger", re.compile(r"\bsudo\b", re.IGNORECASE)),
]

FORBIDDEN_SCRIPT_IMPORTS = frozenset(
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
    }
)


@dataclass
class ValidationReport:
    skill_dir: str
    skill_name: str = ""
    zip_path: str | None = None
    zip_bytes: int = 0
    file_count: int = 0
    text_file_count: int = 0
    total_text_chars: int = 0
    script_sizes: dict[str, int] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def _strip_quotes(raw: str) -> str:
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    return value


def parse_frontmatter(markdown_text: str) -> tuple[dict[str, str | list[str]], str]:
    """Parse simple YAML frontmatter (scalars and string lists) without external deps."""
    lines = markdown_text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise ValueError("SKILL.md must begin with a YAML frontmatter '---' delimiter.")

    end_idx: int | None = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        raise ValueError("SKILL.md YAML frontmatter is missing a closing '---' delimiter.")

    data: dict[str, str | list[str]] = {}
    current_key: str | None = None
    idx = 1
    while idx < end_idx:
        line = lines[idx]
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            idx += 1
            continue

        if stripped.startswith("- ") and current_key is not None:
            item = _strip_quotes(stripped[2:])
            existing = data.get(current_key)
            if isinstance(existing, list):
                existing.append(item)
            else:
                data[current_key] = [item]
            idx += 1
            continue

        if ":" not in line:
            raise ValueError(f"Malformed frontmatter line {idx + 1}: {line!r}")

        key_part, val_part = line.split(":", 1)
        key = key_part.strip()
        val = val_part.strip()
        current_key = key

        if val in (">", "|", ">-", "|-"):
            block_lines: list[str] = []
            idx += 1
            while idx < end_idx:
                nxt = lines[idx]
                if nxt.startswith((" ", "\t")):
                    block_lines.append(nxt.strip())
                    idx += 1
                elif not nxt.strip():
                    block_lines.append("")
                    idx += 1
                else:
                    break
            joiner = "\n" if val.startswith("|") else " "
            data[key] = joiner.join(part for part in block_lines if part).strip()
            continue

        if val.startswith("[") and val.endswith("]"):
            inner = val[1:-1].strip()
            items = [_strip_quotes(part) for part in inner.split(",") if part.strip()]
            data[key] = items
        elif val == "":
            data[key] = []
        else:
            data[key] = _strip_quotes(val)
        idx += 1

    body = "\n".join(lines[end_idx + 1 :])
    return data, body


def _validate_frontmatter(skill_dir: Path, skill_md: Path, report: ValidationReport) -> None:
    try:
        content = skill_md.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        report.errors.append(f"Unable to read SKILL.md as UTF-8: {exc}")
        return

    try:
        fm, body = parse_frontmatter(content)
    except ValueError as exc:
        report.errors.append(str(exc))
        return

    if not body.strip():
        report.errors.append("SKILL.md has an empty instruction body after frontmatter.")

    for key in REQUIRED_FRONTMATTER_SCALARS:
        val = fm.get(key)
        if not isinstance(val, str) or not val.strip():
            report.errors.append(f"SKILL.md frontmatter missing required scalar field: {key}")

    for key in REQUIRED_FRONTMATTER_LISTS:
        val = fm.get(key)
        if not isinstance(val, list) or not [x for x in val if isinstance(x, str) and x.strip()]:
            report.errors.append(f"SKILL.md frontmatter missing required non-empty list: {key}")

    name = fm.get("name")
    if isinstance(name, str) and name.strip():
        report.skill_name = name.strip()
        if len(report.skill_name) > MAX_NAME_CHARS or not NAME_RE.match(report.skill_name):
            report.errors.append(
                f"SKILL.md name {report.skill_name!r} must be 1-{MAX_NAME_CHARS} chars of "
                "lowercase kebab-case (a-z, 0-9, hyphens)."
            )
        if report.skill_name != skill_dir.name:
            report.errors.append(
                f"SKILL.md name {report.skill_name!r} must match skill directory name "
                f"{skill_dir.name!r}."
            )

    desc = fm.get("description")
    if isinstance(desc, str) and len(desc) > MAX_DESCRIPTION_CHARS:
        report.errors.append(
            f"SKILL.md description is {len(desc)} chars (max {MAX_DESCRIPTION_CHARS})."
        )

    summary = fm.get("summary")
    if isinstance(summary, str) and len(summary) > MAX_SUMMARY_CHARS:
        report.errors.append(
            f"SKILL.md summary is {len(summary)} chars (Agensi max {MAX_SUMMARY_CHARS})."
        )

    version = fm.get("version")
    if isinstance(version, str) and version.strip() and not SEMVER_RE.match(version.strip()):
        report.errors.append(
            f"SKILL.md version {version!r} must follow semver (e.g. 1.0.0)."
        )


def _validate_python_script(path: Path, rel_str: str, report: ValidationReport) -> None:
    size = path.stat().st_size
    report.script_sizes[rel_str] = size
    if size > MAX_SCRIPT_BYTES:
        report.errors.append(
            f"Script {rel_str} is {size} bytes (exceeds Agensi limit of {MAX_SCRIPT_BYTES} bytes)."
        )

    try:
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=rel_str)
    except (OSError, UnicodeDecodeError, SyntaxError, ValueError) as exc:
        report.errors.append(f"Script {rel_str} failed Python AST syntax check: {exc}")
        return

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root_pkg = alias.name.split(".", 1)[0]
                if root_pkg in FORBIDDEN_SCRIPT_IMPORTS:
                    report.errors.append(
                        f"Script {rel_str} imports forbidden/non-isolated module {alias.name!r}."
                    )
        elif isinstance(node, ast.ImportFrom):
            if node.level > 0:
                report.errors.append(
                    f"Script {rel_str} uses relative import (level={node.level}); "
                    "Agensi scripts run standalone from temp files."
                )
            elif node.module:
                root_pkg = node.module.split(".", 1)[0]
                if root_pkg in FORBIDDEN_SCRIPT_IMPORTS:
                    report.errors.append(
                        f"Script {rel_str} imports forbidden/non-isolated module {node.module!r}."
                    )


def _scan_text_content(rel_str: str, text: str, report: ValidationReport) -> None:
    if EXTERNAL_URL_RE.search(text):
        match = EXTERNAL_URL_RE.search(text)
        snippet = match.group(0) if match else ""
        report.errors.append(
            f"External URL/domain forbidden in Agensi package ({rel_str}): {snippet!r}"
        )

    if AGENSI_TOOL_ID_RE.search(text):
        match = AGENSI_TOOL_ID_RE.search(text)
        snippet = match.group(0) if match else ""
        report.errors.append(
            f"Unattached agensi tool ID forbidden in package ({rel_str}): {snippet!r}"
        )

    for label, pattern in SECURITY_FAIL_PATTERNS:
        if pattern.search(text):
            report.errors.append(f"Security scan FAIL trigger ({label}) in {rel_str}.")

    for label, pattern in SECURITY_WARN_PATTERNS:
        if pattern.search(text):
            report.errors.append(
                f"Security scan WARN trigger ({label}) in {rel_str}; remove to keep 100/100 score."
            )


def validate_skill_dir(skill_dir: Path) -> tuple[ValidationReport, list[Path]]:
    """Validate a skill directory against Agensi and cross-agent compliance rules."""
    report = ValidationReport(skill_dir=str(skill_dir))
    collected_files: list[Path] = []

    if not skill_dir.is_dir():
        report.errors.append(f"Skill directory does not exist: {skill_dir}")
        return report, collected_files

    skill_md = skill_dir / "SKILL.md"
    if not skill_md.is_file():
        report.errors.append(f"Missing required manifest: {skill_md}")
    else:
        _validate_frontmatter(skill_dir, skill_md, report)

    for path in sorted(skill_dir.rglob("*")):
        rel = path.relative_to(skill_dir)
        rel_posix = rel.as_posix()

        for part in rel.parts[:-1] if path.is_file() else rel.parts:
            if part in BANNED_DIR_NAMES:
                report.errors.append(f"Banned directory present in skill tree: {rel_posix}")
                break

        if path.is_dir():
            continue

        if path.name in BANNED_FILE_NAMES or path.name.startswith("._"):
            report.errors.append(f"Banned OS metadata file in skill tree: {rel_posix}")
            continue

        suffix = path.suffix.lower()
        if suffix in BANNED_EXTENSIONS:
            report.errors.append(f"Banned file extension ({suffix}) in skill tree: {rel_posix}")
            continue

        collected_files.append(path)

        if len(rel.parts) >= 2 and rel.parts[0] == "scripts" and suffix == ".py":
            _validate_python_script(path, rel_posix, report)

        if suffix in TEXT_EXTENSIONS:
            try:
                text = path.read_text(encoding="utf-8")
            except UnicodeDecodeError as exc:
                report.errors.append(f"Text file {rel_posix} is not valid UTF-8: {exc}")
                continue
            report.text_file_count += 1
            report.total_text_chars += len(text)
            _scan_text_content(rel_posix, text, report)

    report.file_count = len(collected_files)
    if not report.script_sizes:
        report.errors.append("No Python scripts found under scripts/.")
    if report.file_count > MAX_ZIP_FILES:
        report.errors.append(
            f"Skill contains {report.file_count} files (Agensi max {MAX_ZIP_FILES})."
        )
    if report.text_file_count > MAX_TEXT_FILES:
        report.errors.append(
            f"Skill contains {report.text_file_count} text files (Agensi max {MAX_TEXT_FILES})."
        )
    if report.total_text_chars > MAX_TEXT_CHARS:
        report.errors.append(
            f"Skill text totals {report.total_text_chars} chars (Agensi max {MAX_TEXT_CHARS})."
        )

    return report, collected_files


def build_zip(
    skill_dir: Path,
    files: list[Path],
    out_zip: Path,
    report: ValidationReport,
) -> None:
    """Create a deterministic ZIP archive and verify its integrity and size."""
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    root_folder = report.skill_name or skill_dir.name

    with zipfile.ZipFile(out_zip, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file_path in sorted(files):
            rel_posix = file_path.relative_to(skill_dir).as_posix()
            arcname = f"{root_folder}/{rel_posix}"
            info = zipfile.ZipInfo(filename=arcname, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o100644 << 16
            zf.writestr(info, file_path.read_bytes())

    report.zip_path = str(out_zip)
    report.zip_bytes = out_zip.stat().st_size

    if report.zip_bytes >= MAX_ZIP_BYTES:
        report.errors.append(
            f"ZIP archive is {report.zip_bytes} bytes (must be < {MAX_ZIP_BYTES} bytes)."
        )

    with zipfile.ZipFile(out_zip, mode="r") as zf:
        bad_member = zf.testzip()
        if bad_member is not None:
            report.errors.append(f"ZIP CRC integrity check failed on member: {bad_member}")
        members = zf.namelist()
        if len(members) != len(files):
            report.errors.append(
                f"ZIP member count mismatch: expected {len(files)}, got {len(members)}."
            )
        for member in members:
            parts = member.split("/")
            if any(part in BANNED_DIR_NAMES or part in BANNED_FILE_NAMES for part in parts):
                report.errors.append(f"Banned member found inside ZIP: {member}")


def main(argv: list[str] | None = None) -> int:
    repo_root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(
        description="Validate and package a financial-pdf-to-excel skill ZIP for Agensi."
    )
    parser.add_argument(
        "--skill-dir",
        type=Path,
        default=repo_root / "skills" / "financial-pdf-to-excel",
        help="Path to the skill directory containing SKILL.md.",
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=repo_root / "output" / "financial-pdf-to-excel-agensi.zip",
        help="Destination path for the packaged Agensi ZIP archive.",
    )
    parser.add_argument(
        "--validate-only",
        action="store_true",
        help="Run compliance checks without writing a ZIP archive.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit validation report as JSON.",
    )
    args = parser.parse_args(argv)

    skill_dir = args.skill_dir.resolve()
    report, files = validate_skill_dir(skill_dir)

    if report.ok and not args.validate_only:
        build_zip(skill_dir, files, args.out.resolve(), report)

    payload = {
        "ok": report.ok,
        "skill_dir": report.skill_dir,
        "skill_name": report.skill_name,
        "zip_path": report.zip_path,
        "zip_bytes": report.zip_bytes,
        "file_count": report.file_count,
        "text_file_count": report.text_file_count,
        "total_text_chars": report.total_text_chars,
        "script_sizes": report.script_sizes,
        "errors": report.errors,
        "warnings": report.warnings,
    }

    if args.as_json:
        print(json.dumps(payload, indent=2))
    else:
        status = "PASS" if report.ok else "FAIL"
        print(f"[{status}] Skill validation: {report.skill_name or skill_dir.name}")
        print(f"  Files: {report.file_count} ({report.text_file_count} text, {report.total_text_chars} chars)")
        for script_rel, size in sorted(report.script_sizes.items()):
            print(f"  Script: {script_rel} = {size:,} / {MAX_SCRIPT_BYTES:,} bytes")
        if report.zip_path:
            print(f"  ZIP: {report.zip_path} ({report.zip_bytes:,} bytes)")
        if report.warnings:
            print("  Warnings:")
            for warning in report.warnings:
                print(f"    - {warning}")
        if report.errors:
            print("  Errors:")
            for error in report.errors:
                print(f"    - {error}")

    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
