#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["openpyxl>=3.1"]
# ///
"""Standalone audited financial table JSON to Excel (.xlsx) exporter."""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path


def _fail(c: str, m: str) -> None:
  print(json.dumps({"ok": False, "error": c, "message": m})); sys.exit(1)

try:
  from openpyxl import Workbook
  from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE as _ILL
  from openpyxl.comments import Comment
  from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
  from openpyxl.utils import get_column_letter as _col
except ImportError:
  _fail("missing_dependency", "openpyxl>=3.1 required (`uv run` or `pip install openpyxl`).")

_BAD_SH, _INJ = re.compile(r"[\[\]:*?/\\]"), set("=+-@\t\r")
_DASH, _TXT_R = {"-", "\u2013", "\u2014", "\u2212", "--"}, {"header", "column_header", "row_label", "section", "title", "note"}
_FN_RE = re.compile(r"(?:(?<=\S)\s+(?:\((?:\d{1,2}|[A-Za-z])\)|\[(?:\d{1,2}|[A-Za-z])\])|[*†‡§#¹²³⁴⁵⁶⁷⁸⁹⁰]+)+$")
_US_IN = re.compile(r"^[+-]?(?:0|[1-9]\d*|[1-9]\d{0,2}(?:,\d{3})+|[1-9]\d?(?:,\d{2})*,\d{3})(?:\.\d+)?$")
_EU_RE = re.compile(r"^[+-]?(?:0|[1-9]\d*|[1-9]\d{0,2}(?:[.\u00a0 ]\d{3})+)(?:,\d+)?$")
_TOT_RE = re.compile(r"(?i)^(?:sub\s*-?total|total\b|net\s+|gross\s+profit|operating\s+income|balance\s+as\s+of)")
_GRD_RE = re.compile(r"(?i)^(?:grand\s+total|total\s+(?:assets|liabilities|equity|revenues?|expenses?)|net\s+(?:income|loss|earnings))")
_CT, _CA = r"US\$|CA\$|A\$|HK\$|S\$|NZ\$|[$€£₹¥]", r"Rs\.?|USD|EUR|GBP|INR|CAD|AUD|JPY|CHF|CNY"
_PRE_C, _SUF_C = re.compile(rf"^({_CT}|(?:{_CA})(?=[\s(+\-\u2212\d]))[\s\u00a0]*"), re.compile(rf"[\s\u00a0]*({_CT}|(?<=\s)(?:{_CA}))$")
_CUR = {"US$": "$", "$": "$", "USD": "$", "€": "€", "EUR": "€", "£": "£", "GBP": "£", "₹": "₹", "INR": "₹", "Rs.": "₹", "Rs": "₹", "¥": "¥", "JPY": "¥"}
_FCUR, _ACC, _WS, _BLANK = {"$", "€", "£", "₹", "¥"}, "#,##0.00;(#,##0.00)", " \t\u00a0", {"text": ""}

_f = lambda c="1F2933", b=False, sz=10, it=False, ul=None: Font(name="Arial", size=sz, bold=b, italic=it, color=c, underline=ul)
_p, _s, _al = lambda c: PatternFill("solid", fgColor=c), lambda st, c: Side(style=st, color=c), lambda h, w=False: Alignment(horizontal=h, vertical="center", wrap_text=w)
_FT, _FS, _FH, _FD = _f("1B365D", True, 13), _f("5A6B7C", False, 9, True), _f("1B365D", True), _f()
_FB, _FO, _FW, _FL = _f("991B1B", True), _f("166534", True), _f("92400E", True), _f("1D4ED8", ul="single")
_PH, _PS, _PB, _PW, _PO = _p("E8EEF5"), _p("F1F5F9"), _p("FCE8E6"), _p("FEF9E7"), _p("ECFDF5")
_SN, _ST, _SR = _s("thin", "1B365D"), _s("thin", "64748B"), _s("thin", "DC2626")
_BD, _BH, _BS, _BG = Border(bottom=_s("hair", "DCE3E9")), Border(top=_SN, bottom=_SN), Border(top=_ST, bottom=_ST), Border(top=_SN, bottom=_s("double", "1B365D"))
_BB, _AR, _AC, _AL, _ACW = Border(left=_SR, right=_SR, top=_SR, bottom=_SR), _al("right"), _al("center"), _al("left", True), _al("center", True)

def _cl(v): return "" if v is None else _ILL.sub("", str(v))[:32767]
def _sp(n): return "'" + n.replace("'", "''") + "'!"

def _txt(ws, r, c, v, wrap=True, ctr=False):
  s, cl = _cl(v), ws.cell(r, c)
  if s and (s[0] in _INJ or s.lstrip()[:1] in _INJ): cl.value, cl.quotePrefix = "'" + s, True
  else: cl.value = s
  cl.data_type, cl.number_format = "s", "@"
  cl.alignment = (_ACW if ctr else _AL) if wrap else (_AC if ctr else _al("left"))
  return cl

def _num(ws, r, c, v, fmt=_ACC):
  cl = ws.cell(r, c, v); cl.number_format, cl.alignment = fmt, _AR; return cl

def _w(ws, widths):
  for i, w in enumerate(widths, 1): ws.column_dimensions[_col(i)].width = w

def _row(ws, r, vals, ctr=(), nums=(), ints=(), lnk=None, font=_FD, fill=None, h=19):
  for c, v in enumerate(vals, 1):
    is_l = lnk and c == lnk[0]
    if is_l: cl = _txt(ws, r, c, v); cl.hyperlink, cl.font = "#" + lnk[1], _FL
    elif c in ints and isinstance(v, int):
      cl = ws.cell(r, c, v); cl.alignment = _AC if c in ctr else _AR
      if c not in ctr: cl.number_format = "#,##0"
    elif c in nums and v is not None: cl = _num(ws, r, c, v)
    else: cl = _txt(ws, r, c, "—" if (v is None and c in nums) else v, ctr=c in ctr)
    if not is_l: cl.font = font
    if fill: cl.fill = fill
    cl.border = _BD
  ws.row_dimensions[r].height = h

def _hrow(ws, r, cols, ctr=()):
  for i, h in enumerate(cols, 1):
    c = _txt(ws, r, i, h, ctr=i in ctr); c.font, c.fill, c.border = _FH, _PH, _BH
  ws.row_dimensions[r].height = 21

def _safe_sh(title, fb, used):
  base = " ".join(_BAD_SH.sub(" ", _cl(title).strip()).split()).strip("'") or fb
  for i in range(1, 9999):
    suf = "" if i == 1 else f" ({i})"
    opt = (base[: 31 - len(suf)].rstrip().rstrip("'") or fb[: 31 - len(suf)]) + suf
    if opt.lower() not in used: used.add(opt.lower()); return opt
  return fb[:31]

def _runs(vals):
  out, a, b = [], vals[0], vals[0]
  for v in vals[1:]:
    if v == b + 1: b = v
    else: out.append((a, b)); a = b = v
  return out + [(a, b)]

def _to_dec(v):
  try: return None if (v is None or isinstance(v, bool)) else Decimal(str(v))
  except (InvalidOperation, ValueError): return None

def _to_f(v):
  return float(d) if ((d := _to_dec(v)) is not None and d.is_finite() and math.isfinite(float(d))) else None


def _resolve(cell, is_h):
  g = cell.get; lo = lambda k: (g(k) or "").lower()
  raw = _cl(g("text")).strip(_WS)
  if is_h or lo("role") in _TXT_R or (kin := lo("kind")) in ("text", "blank"): return None, "@"
  if lo("format_hint") == "dash_zero" or raw in _DASH: return 0.0, '#,##0;(#,##0);"-"'
  pd = pc = None; pct = par = sep = False; pdec = 0
  if raw:
    s, sg = _FN_RE.sub("", raw).rstrip(), ""
    for _ in (0, 1):
      if not par and not sg and s[:1] == "(" and s[-1:] == ")": s, par = s[1:-1].strip(_WS), True; s = "" if s[:1] in "+-\u2212" else s
      if not par and not sg and s[:1] in "+-\u2212": sg, s = ("-" if s[0] == "\u2212" else s[0]), s[1:].lstrip(_WS)
      if not pct and s.endswith("%"): pct, s = True, s[:-1].rstrip(_WS)
      if not pct and not pc and (m := _PRE_C.match(s)): pc, s = _CUR.get(m.group(1), m.group(1)), s[m.end():]
    if s and not (par and s[:1] in "+-\u2212"):
      if not pct and not pc and (m := _SUF_C.search(s)): pc, s = _CUR.get(m.group(1), m.group(1)), s[:m.start()]
      body = sg + s
      if _US_IN.fullmatch(body): sep, pdec, pd = "," in s, len(s.split(".")[1]) if "." in s else 0, Decimal(body.replace(",", ""))
      elif _EU_RE.fullmatch(body): sep, pdec, pd = any(x in s for x in ". \u00a0"), len(s.split(",")[1]) if "," in s else 0, Decimal(re.sub(r"[. \u00a0]", "", body).replace(",", "."))
      if pd is not None: pd, pc = (pd.copy_negate() if par else pd) / (100 if pct else 1), (None if pct else pc)
  rv = g("value"); dec = pd if (rv is None or isinstance(rv, bool)) else _to_dec(rv)
  if dec is None or not dec.is_finite() or len(dec.as_tuple().digits) > 15 or (dec.is_zero() and (dec.is_signed() or (pd is not None and pd.is_zero() and pd.is_signed()))): return None, "@"
  is_pct = pct or kin == "percent"
  if is_pct and ((pd and abs(dec - pd * 100) < Decimal("1e-9")) or (pd is None and abs(dec) > 1 and "%" in raw)): dec /= 100
  num = float(dec)
  if not math.isfinite(num) or Decimal(str(num)) != dec: return None, "@"
  d, sv = g("decimals"), (str(rv).rstrip("0") if (rv is not None and pd is None) else "")
  decs = d if (isinstance(d, int) and d >= 0) else (pdec or (len(sv.split(".")[1]) if "." in sv else 0))
  fr = "." + "0" * min(6, decs) if decs > 0 else ""
  if is_pct: return num, f"0{fr}%;(0{fr}%)" if par else f"0{fr}%"
  cr = (g("currency") or pc or "").strip(); nc = _CUR.get(cr) or _CUR.get(cr.upper()) or (cr or None)
  b = ("#,##0" if (sep or abs(num) >= 1000 or nc in _FCUR) else "0") + fr
  if nc in _FCUR: b = ("$" if nc == "$" else f'"{nc}"') + b; return num, f"{b};({b})"
  return num, f"{b};({b})" if par else b

def _pair(t):
  if isinstance(t, (list, tuple)) and len(t) >= 2 and not isinstance(t[0], bool) and not isinstance(t[1], bool):
    try: return int(t[0]), int(t[1])
    except (ValueError, TypeError): pass
  return None

def _fmt_bb(bb):
  if isinstance(bb, (list, tuple)) and len(bb) == 4:
    try:
      vs = [float(v) for v in bb]
      if all(math.isfinite(v) for v in vs): return "[" + ", ".join(f"{v:.1f}" for v in vs) + "]"
    except (ValueError, TypeError): pass
  return ""

def _sum_f(srcs, off, nr, nc, tgt=None, sp=""):
  pts, seen = [], set()
  for it in srcs or []:
    p, sv = (_pair(it), it[2] if len(it) > 2 else 1) if isinstance(it, (list, tuple)) else ((_pair((it.get("row"), it.get("col"))), it.get("sign", 1)) if isinstance(it, dict) else (None, 1))
    if not p: continue
    try: sg = -1 if int(sv) < 0 else 1
    except (ValueError, TypeError): continue
    r, c = p
    if 0 <= r < nr and 0 <= c < nc:
      if tgt == p: return None
      if p not in seen: seen.add(p); pts.append((r, c, sg))
  if not pts: return None
  ref = lambda r, c: f"{sp}{_col(c + 1)}{r + 1 + off}"
  if all(sg == 1 for _, _, sg in pts):
    cs, rs = {c for _, c, _ in pts}, {r for r, _, _ in pts}
    if len(cs) == 1: c = next(iter(cs)); return "=SUM(" + ",".join(f"{ref(a, c)}:{_col(c+1)}{b+1+off}" if a < b else ref(a, c) for a, b in _runs(sorted(rs))) + ")"
    if len(rs) == 1: r = next(iter(rs)); return "=SUM(" + ",".join(f"{ref(r, a)}:{_col(b+1)}{r+1+off}" if a < b else ref(r, a) for a, b in _runs(sorted(cs))) + ")"
    return "=SUM(" + ",".join(ref(r, c) for r, c, _ in pts) + ")"
  return "=" + "".join(("" if (i == 0 and sg == 1) else ("+" if sg == 1 else "-")) + ref(r, c) for i, (r, c, sg) in enumerate(pts))

def _write_table(ws, tbl, sn, idx, force, do_prov, prov, ledger, warns):
  tg = tbl.get; raw_rows = tg("rows") or []
  nr, nc, off = len(raw_rows), max((len(r) for r in raw_rows if isinstance(r, list)), default=0), 3
  title, units = _cl(tg("title")) or f"Table {idx}", _cl(tg("units"))
  pn = sorted({int(p) for p in (tg("pages") or []) if isinstance(p, int) or (isinstance(p, str) and p.isdigit())})
  pg_s = "p." + ", ".join(f"{a}-{b}" if a < b else str(a) for a, b in _runs(pn)) if pn else ""
  _txt(ws, 1, 1, title, False).font = _FT; _txt(ws, 2, 1, " | ".join(x for x in (units, pg_s) if x) or f"Table {idx}", False).font = _FS
  ws.row_dimensions[1].height, ws.row_dimensions[2].height, ws.row_dimensions[3].height = 22, 16, 8
  subs = tg("subtotals") if isinstance(tg("subtotals"), list) else []
  grows, srows, hdrs = set(), set(), set()
  for s in subs:
    if isinstance(s, dict) and (t := _pair(s.get("target"))):
      if s.get("kind") == "grand_total": grows.add(t[0])
      elif s.get("direction", "vertical") == "vertical": srows.add(t[0])
  wds, ncnt, ecnt, sp = [0.0] * nc, [0] * nc, [0] * nc, _sp(sn)
  rsty = {"h": (_FH, _PH, _BH, 22), "g": (_FH, _PH, _BG, 21), "s": (_FH, _PS, _BS, 21), "x": (_FH, _PS, _BD, 19), "d": (_FD, None, _BD, 19)}
  for r, raw_r in enumerate(raw_rows):
    row = [c if isinstance(c, dict) else (_BLANK if c is None else {"text": str(c), "value": c if (isinstance(c, (int, float)) and not isinstance(c, bool)) else None}) for c in (raw_r if isinstance(raw_r, list) else [raw_r])]
    roles = {(c.get("role") or "").lower() for c in row}
    lbl, hv = _cl(row[0].get("text")).strip() if row else "", any(c.get("value") is not None for c in row[1:])
    is_h = bool(roles & {"header", "column_header"}) or (r == 0 and not hdrs and nr > 1 and any(_cl(c.get("text")) for c in row) and not any(c.get("value") is not None for c in row))
    if is_h: hdrs.add(r)
    rk = "h" if is_h else ("g" if (r in grows or "grand_total" in roles or (_GRD_RE.match(lbl) and r in srows)) else ("s" if (r in srows or roles & {"subtotal", "total"} or (_TOT_RE.match(lbl) and hv)) else ("x" if ("section" in roles and not hv) else "d")))
    er = r + 1 + off; ft, fl, bd, ws.row_dimensions[er].height = rsty[rk]
    for c in range(nc):
      cell = row[c] if c < len(row) else _BLANK
      cg, ec = cell.get, c + 1; rt = _cl(cg("text"))
      num, nf = _resolve(cell, is_h)
      tc = _num(ws, er, ec, num, nf) if num is not None else _txt(ws, er, ec, rt, ctr=is_h and c > 0)
      ncnt[c] += num is not None
      if rt: ecnt[c] += 1; wds[c] = max(wds[c], min(22, len(rt)) if is_h else len(rt))
      tc.font, tc.border = ft, bd
      if fl: tc.fill = fl
      if do_prov and (rt or cg("bbox") or cg("page") is not None):
        pg = cg("page")
        prov.append((f"{sp}{_col(ec)}{er}", sn, "" if pg is None else pg, _fmt_bb(cg("bbox")), _cl(cg("role")), rt, num))
  fc = mc = 0; fset, mset = set(), set()
  for st in sorted((s for s in subs if isinstance(s, dict)), key=lambda s: (s.get("status") != "mismatch", s.get("direction", "vertical") != "vertical")):
    g = st.get
    if not (t := _pair(g("target"))): warns.append(f"{sn}: invalid subtotal target"); continue
    tr, tci = t
    if not (0 <= tr < nr and 0 <= tci < nc): warns.append(f"{sn}: target [{tr},{tci}] out of bounds"); continue
    er, ec, srcs, stat = tr + 1 + off, tci + 1, g("sources") or [], (g("status") or "").lower()
    wc, fm, xfm = ws.cell(er, ec), _sum_f(srcs, off, nr, nc, t), _sum_f(srcs, off, nr, nc, t, sp)
    bdg = _cl(g("badge") or {"exact": "Σ", "rounding": "Σ≈", "mismatch": "Σ!"}.get(stat, "Σ?"))
    msg = f"Expected {_cl(g('expected'))} vs Reported {_cl(g('reported'))} (delta {_cl(g('delta'))})"
    if fm and ((stat in ("exact", "rounding") and t not in mset) or (stat == "mismatch" and force)) and t not in fset:
      wc.value, wc.alignment = fm, _AR
      if wc.number_format == "@": wc.number_format = _ACC
      fset.add(t); fc += 1
    if stat == "rounding" and t not in mset: wc.fill, wc.comment = _PW, Comment(_cl(f"Rounding (Σ≈): {msg}"), "Audit")
    elif stat == "mismatch":
      mc += 1; mset.add(t); wc.fill, wc.font, wc.border = _PB, _FB, _BB
      wc.comment = Comment(_cl((wc.comment.text + "\n" if wc.comment else "") + f"Mismatch ({'Σ!, --force-formulas' if (force and fm) else 'Σ!'}): {msg}"), "Audit")
    ledger.append((sn, _cl(g("label")), _cl(g("kind") or "subtotal"), f"{sp}{_col(ec)}{er}", fm or "", xfm, _to_f(g("reported")), _to_f(g("expected")), _to_f(g("delta")), bdg, stat or "unknown"))
  _w(ws, [max(lo, min(hi, wds[c] + 4)) for c in range(nc) for lo, hi in [((12, 24) if (c and ecnt[c] and ncnt[c] * 2 >= ecnt[c]) else ((20, 52) if not c else (14, 36)))]])
  if nr and nc: ws.freeze_panes = f"{'B' if nc >= 2 else 'A'}{min(nr + off + 1, (max(hdrs) + 2 + off) if hdrs else (off + 2))}"
  ps = ws.page_setup; ws.sheet_view.showGridLines, ps.orientation, ws.sheet_properties.pageSetUpPr.fitToPage, ps.fitToWidth, ps.fitToHeight = False, "landscape", True, 1, 0
  return fc, mc

def _write_summary(ws, src, ts, led, fc, force, warns):
  ex, rn, ms = (sum(1 for r in led if r[10] == st) for st in ("exact", "rounding", "mismatch"))
  _txt(ws, 1, 1, "Audit Summary", False).font = _FT
  ov, of, op = ("UNAUDITED", _FS, _PS) if not led else ((f"MISMATCHES ({ms})", _FB, _PB) if ms else ((f"PASS ({rn} rounding)", _FW, _PW) if rn else ("ALL PASSED", _FO, _PO)))
  g = src.get
  kv = [("Source", g("filename") or g("path") or "Unknown"), ("SHA-256", g("sha256") or "N/A"), ("Mode", g("extraction_mode") or "unknown"), ("Tables", ", ".join(ts) or "None"), ("Formulas", f"{fc}{' (forced)' if force else ''}"), ("Exact (Σ)", ex), ("Rounding (Σ≈)", rn), ("Mismatch (Σ!)", ms), ("Status", ov)]
  for r, (k, v) in enumerate(kv, 3):
    _row(ws, r, (k, v), ints=(2,)); ws.cell(r, 1).font, ws.cell(r, 1).fill = _FH, _PS
    if k == "Status": ws.cell(r, 2).font, ws.cell(r, 2).fill = of, op
    elif k == "Mismatch (Σ!)" and ms: ws.cell(r, 2).font, ws.cell(r, 2).fill = _FB, _PB
  row = 4 + len(kv)
  _hrow(ws, row, ["Sheet", "Label", "Kind", "Target", "Formula", "Reported", "Expected", "Delta", "Badge", "Status"], (3, 9, 10)); row += 1
  if not led: _txt(ws, row, 1, "No subtotal checks.").font = _FS
  for sn, lbl, knd, ref, fm, xfm, rep, exp, dlt, bdg, stat in led:
    ev = xfm or exp; dv = f"=F{row}-G{row}" if (rep is not None and ev is not None) else dlt
    m, r_ = stat == "mismatch", stat == "rounding"
    _row(ws, row, (sn, lbl, knd, ref, fm or "—", rep, ev, dv, bdg, stat), ctr=(3, 9, 10), nums=(6, 7, 8), lnk=(4, ref), font=_FB if m else (_FW if r_ else _FD), fill=_PB if m else (_PW if r_ else None)); row += 1
  for w in warns: row += 1; _txt(ws, row, 1, f"Warning: {w}").font = _FW
  _w(ws, (24, 30, 12, 26, 22, 16, 16, 14, 8, 12)); ws.sheet_view.showGridLines = False
  return {"exact": ex, "rounding": rn, "mismatch": ms}

def _write_prov(ws, rows):
  _hrow(ws, 1, ["Cell Ref", "Sheet", "Page", "BBox [L, T, R, B]", "Role", "Raw Text", "Value"], (3,))
  for r, rec in enumerate(rows, 2): _row(ws, r, rec, ctr=(3,), nums=(7,) if rec[6] is not None else (), ints=(3,), lnk=(1, rec[0]), h=18)
  _w(ws, (28, 24, 8, 26, 14, 38, 16)); ws.freeze_panes, ws.auto_filter.ref, ws.sheet_view.showGridLines = "A2", f"A1:G{max(1, len(rows) + 1)}", False

def export_workbook(payload, out_path: Path, *, force_formulas=False, include_provenance=True) -> dict:
  p = payload
  if isinstance(p, list): src, tbls, warns = {}, (p if (p and isinstance(p[0], dict) and "rows" in p[0]) else [{"title": "Table 1", "rows": p}]), []
  elif isinstance(p, dict):
    src = p.get("source") if isinstance(p.get("source"), dict) else {}
    tbls = p.get("tables") if p.get("tables") is not None else ([p] if isinstance(p.get("rows"), list) else None)
    if not isinstance(tbls, list): _fail("invalid_input", "JSON needs 'tables' array.")
    warns = [str(w) for w in (p.get("warnings") or [])]
  else: _fail("invalid_input", "JSON must be object or array.")
  wb = Workbook(); aws = wb.active; aws.title = "Audit Summary"
  used = {"audit summary"} | ({"provenance"} if include_provenance else set())
  ts, led, prov, ft, mt = [], [], [], 0, 0
  if not tbls: warns.append("No tables in input JSON.")
  for i, tbl in enumerate(tbls, 1):
    if isinstance(tbl, dict):
      sn = _safe_sh(tbl.get("title"), f"Table {i}", used)
      fc, mc = _write_table(wb.create_sheet(sn), tbl, sn, i, force_formulas, include_provenance, prov, led, warns)
      ft += fc; mt += mc; ts.append(sn)
  checks = _write_summary(aws, src, ts, led, ft, force_formulas, warns)
  if include_provenance: _write_prov(wb.create_sheet("Provenance"), prov)
  out_path.parent.mkdir(parents=True, exist_ok=True); wb.save(out_path)
  return {"ok": True, "output_path": str(out_path), "sheets": wb.sheetnames, "table_sheets": ts, "formulas_written": ft, "mismatches_flagged": mt, "checks": checks, "warnings": warns}

def main(argv=None) -> int:
  ap = argparse.ArgumentParser(); add = ap.add_argument
  add("input"); add("--out", "-o"); add("--force-formulas", action="store_true"); add("--no-provenance", action="store_true")
  a = ap.parse_args(argv)
  try:
    if a.input == "-":
      if not a.out: _fail("missing_out", "--out required with stdin.")
      raw, out = sys.stdin.buffer.read().decode("utf-8-sig"), Path(a.out)
    else:
      p = Path(a.input)
      if not p.is_file(): _fail("file_not_found", f"Not found: {p}")
      raw, out = p.read_text(encoding="utf-8-sig"), Path(a.out or p.with_suffix(".xlsx"))
    res = export_workbook(json.loads(raw), out, force_formulas=a.force_formulas, include_provenance=not a.no_provenance)
  except (json.JSONDecodeError, OSError, UnicodeDecodeError) as e: _fail("error", str(e))
  print(json.dumps(res)); return 0

if __name__ == "__main__": sys.exit(main())
