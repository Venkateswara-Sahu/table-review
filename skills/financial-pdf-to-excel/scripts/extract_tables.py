#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["pypdfium2>=4.30", "pypdf>=5.0"]
# ///
"""Standalone born-digital financial PDF table scanner & extractor (Schema v1.0)."""
import argparse
import hashlib
import json
import math
import re
import sys
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from statistics import median

for _s in (sys.stdout, sys.stderr):
  if hasattr(_s, "reconfigure"): _s.reconfigure(encoding="utf-8", errors="replace")
try:
  import pypdfium2 as pdfium
  import pypdfium2.raw as raw_pdf
except ImportError:
  pdfium = raw_pdf = None
try:
  from pypdf import PdfReader
except ImportError:
  PdfReader = None

_C, _I, _WS, _DASH = re.compile, re.IGNORECASE, " \t\u00a0", frozenset({"-", "–", "—", "−", "--"})
_ISO = "USD|EUR|GBP|INR|JPY|CAD|AUD|CHF|CNY"
_CUR = {k: k for k in ("$ € £ ₹ ¥ CA$ A$ HK$ S$ NZ$ " + _ISO.replace("|", " ")).split()} | {"US$": "$", "EUR": "€", "GBP": "£", "INR": "₹", "Rs.": "₹", "Rs": "₹", "JPY": "¥"}
_CPAT = "|".join(re.escape(k) for k in sorted(_CUR, key=len, reverse=True))
_PRE_C = _C(rf"^({_CPAT})(?:(?<=[^A-Za-z])|(?=[\s(+\-−0-9]))[{_WS}]*")
_SUF_C = _C(rf"(?:[{_WS}]+({_ISO}|Rs\.?)|[{_WS}]*((?:US|CA|A|HK|S|NZ)?\$|[€£₹¥]))\Z")
_US, _IN, _EU = "en_us_number", "indian_number", "eu_number"
_NP = r"[+-]?(?:0|[1-9]\d*|"
_NMAP = {
  _US: (_C(_NP + r"[1-9]\d{0,2}(?:,\d{3})+)(?:\.\d+)?\Z"), "."),
  _IN: (_C(_NP + r"[1-9]\d?(?:,\d{2})*,\d{3})(?:\.\d+)?\Z"), "."),
  _EU: (_C(_NP + r"[1-9]\d{0,2}(?:[.\u00a0 ]\d{3})+)(?:,\d+)?\Z"), ","),
}
_FN = _C(r"(?<=[0-9)%])(?:\s*(?:\([A-Za-z0-9]{1,3}\)|\[[A-Za-z0-9]{1,3}\]|[*†‡§¹²³⁴⁵⁶⁷⁸⁹⁰]+))+\Z")
_YR, _NUM0 = _C(r"^(?:19|20)\d{2}$"), _C(r"^[\(\-\−+]?\d|^[\-–—−]{1,2}$")
_PG, _DT = _C(r"^\s*(?:page\s+)?\d+(?:\s+of\s+\d+)?\s*$", _I), _C(r"\b[A-Z][a-z]{2,8}\s+\d{1,2},?\s+\d{4}\b")
_NTOK, _D3 = _C(r"(?:[$€£₹¥]\s*)?\(?[-−+]?\d[\d,.]*(?:\.\d+)?%?\)?(?!\w)"), _C(r"\.\d{3}(?!\d)")
_SC, _CI = r"(?:thousands|millions|billions|trillions|crores|lakhs)", rf"(?:[$€£₹¥]|{_ISO})"
_UNIT = _C(rf"(?:{_CI}\s+{_SC}|(?:{_CI}\s*)?(?:amounts?\s+)?in\s+(?:{_SC}|whole\s+\w+|actuals))(?:,\s*except[^)\n;]{{0,60}})?|\(([^()\n]{{0,30}}\b{_SC}\b[^()\n]{{0,60}})\)", _I)
_SUB = _C(r"^(?:sub-?total|gross (?:profit|margin)|operating (?:income|loss|profit)|(?:income|profit) before|ebitda|total current)\b", _I)
_TOT = _C(r"^(?:total|net (?:income|loss|revenue|sales|cash|operating|profit|assets|liabilities|earnings)|(?:balance|cash and cash equivalents) (?:at|as of) end)\b", _I)
_SKIPT = _C(r"^(?:\(?unaudited\)?|(?:three|six|nine|twelve) months|(?:fiscal )?years? ended|as of |for the )", _I)
_FIN = _C(r"\b(?:balance sheets?|statements? of (?:operations|income|earnings|loss|comprehensive|profit)|cash flows?|(?:stockholders'|shareholders'|changes in) (?:equity|deficit))\b", _I)
_SIG = _C(rf"\b(?:(?:in )?{_SC}|(?:sub)?total|(?:19|20)\d{{2}}|FY\s*\d{{2,4}}|Q[1-4]|{_ISO})\b|[$€£₹¥]", _I)

_VROLES = ("data", "subtotal", "total")
def _err(c, m):
  print(json.dumps({"schema_version": "1.0", "ok": False, "error": c, "message": m, "warnings": [m], "tables": []}, ensure_ascii=False))
  return 1
def _sha256(p):
  h = hashlib.sha256()
  with p.open("rb") as f:
    while b := f.read(65536): h.update(b)
  return h.hexdigest()
def _cv(v=None, k="text", c=None, h=None, d=None): return {"value": v, "kind": k, "currency": c, "format_hint": h, "decimals": d}
def _scur(s, suf=False):
  m = _SUF_C.search(s) if suf else _PRE_C.match(s)
  return (s, None) if not m else ((s[:m.start()].rstrip(_WS), _CUR[m.group(1) or m.group(2)]) if suf else (s[m.end():], _CUR[m.group(1)]))
def _sign_cur(s):
  if not s: return None
  if s[0] == "(" and s[-1] == ")":
    s, c = _scur(s[1:-1].strip(_WS))
    if c is None: s, c = _scur(s, True)
    return (s, True, c) if s and s[0] not in "+-" else None
  ld, s = (s[0], s[1:].lstrip(_WS)) if s[0] in "+-" else ("", s)
  s, c = _scur(s) if s else ("", None)
  if not s: return None
  if not ld and s[0] == "(" and s[-1] == ")":
    s = s[1:-1].strip(_WS)
    return (s, True, c) if s and s[0] not in "+-" else None
  if s[0] in "+-":
    if ld: return None
    ld, s = s[0], s[1:].lstrip(_WS)
  if c is None: s, c = _scur(s, True)
  return (ld + s, False, c) if s else None
def _jnum(v): return 0 if v == 0 else (n if math.isfinite(n := int(v) if v == int(v) else float(v)) else None)
def _ndec(b, neg, m):
  pat, ds = _NMAP[m]
  if not pat.fullmatch(b): return None
  raw = re.sub(r"[. \u00a0]", "", b).replace(",", ".") if ds == "," else b.replace(",", "")
  v = Decimal(raw).copy_negate() if neg else Decimal(raw)
  return None if len(v.as_tuple().digits) > 15 or (n := _jnum(v)) is None else (v, n, len(b.split(ds, 1)[1]) if ds in b else 0)
def parse_cell(text, role, eu=False):
  raw = text.strip(_WS)
  if not raw: return _cv(k="blank")
  if role not in _VROLES: return _cv()
  cl = _FN.sub("", raw).strip(_WS)
  if cl in _DASH: return _cv(0, "number", None, "dash_zero", 0)
  cl = cl.replace("−", "-")
  pn = cl[0] == "(" and cl[-1] == ")"
  cd = cl[1:-1].strip(_WS) if pn else cl
  if cd.endswith("%") and not (pn and cd[:1] in "+-"):
    for m in ((_EU, _US) if eu else (_US, _EU)):
      if (r := _ndec(cd[:-1].rstrip(_WS), pn, m)) and (n := _jnum(r[0] / Decimal(100))) is not None: return _cv(n, "percent", None, "percent", r[2])
  if ext := _sign_cur(cl):
    for m in ((_EU, _US, _IN) if eu else (_US, _IN, _EU)):
      if r := _ndec(ext[0], ext[1], m): return _cv(r[1], "number", ext[2], m, r[2])
  return _cv()
def _is_amt(t):
  s = _FN.sub("", t.strip(_WS)).strip()
  return bool(s) and not _YR.fullmatch(s) and (p := parse_cell(t, "data"))["kind"] in ("number", "percent") and p["format_hint"] != "dash_zero"
def _vis(tp, i):
  try: o = raw_pdf.FPDFText_GetTextObject(tp, i); return bool(o) and raw_pdf.FPDFTextObj_GetTextRenderMode(o) not in (3, 7)
  except (AttributeError, TypeError, ValueError, OSError): return True
def _ubox(bs, w, h):
  a, b, c, d = zip(*bs); return (max(0.0, min(a)), max(0.0, min(b)), min(w, max(c)), min(h, max(d)))
def _rb(b): return [round(v, 2) for v in b]

def _outline(p):
  if not PdfReader: return []
  try:
    rd, out = PdfReader(p), []
    def walk(es, d):
      for e in es or ():
        if len(out) > 499: return
        if isinstance(e, list):
          if d < 11: walk(e, d + 1)
          continue
        ti = getattr(e, "title", None) or (e.get("/Title") if isinstance(e, dict) else None)
        try: pg = ix + 1 if isinstance(ix := rd.get_destination_page_number(e), int) and ix >= 0 else None
        except Exception: pg = None  # noqa: BLE001
        out.append({"title": " ".join(str(ti or "").split())[:200] or "Untitled", "page": pg, "depth": d})
    walk(rd.outline, 0); return out
  except Exception: return []  # noqa: BLE001
def _heading(lines, short=False):
  best = first = None
  for raw in lines[:12]:
    cl = " ".join(raw.split()); ts = cl.split(); n = len(cl)
    if not (4 if short else 6) <= n <= 150 or _PG.match(cl) or cl.endswith(":") or "\ufffd" in cl or not ts: continue
    if (len(ts) > 3 and sum(len(t) == 1 for t in ts) * 2 > len(ts)) or sum(map(str.isalpha, cl)) < max(3, n * 0.42): continue
    if ((ws := re.findall(r"[A-Za-z]{3,}", cl)) and not any(re.search(r"[aeiouy]", w, _I) for w in ws)) or sum(c in "+^~`|\\<>{}[]@#$%*=" for c in cl) > max(2, n * 0.08): continue
    if _FIN.search(cl): return cl
    first = first or cl
    if not best and any(w in cl.lower() for w in ("table", "schedule", "statement", "assets", "revenue", "financial")): best = cl
  return best or first
def _inspect_page(sh, pno, col):
  w, h = sh.get_size(); cl, cb, cr, ct = sh.get_bbox(); uw, uh, rot = cr - cl, ct - cb, sh.get_rotation()
  toks, rch, vwn, inw, cs, bs = [], 0, 0, False, [], []
  with closing(sh.get_textpage()) as tp:
    txt, n = tp.get_text_bounded() or "", tp.count_chars()
    for i in range(n + 1):
      ch = tp.get_text_range(i, 1) if i < n else ""
      if i == n or not _vis(tp, i) or not ch or ch.isspace():
        inw = False
        if col and cs:
          if (bx := _ubox(bs, w, h))[0] < bx[2] and bx[1] < bx[3]: toks.append(("".join(cs), bx))
          cs, bs = [], []
        continue
      if not inw: vwn += 1; inw = True
      lb, bb, rb, tb = tp.get_charbox(i); rch += int(tb - bb >= 3 and cb + uh * 0.05 < bb < ct)
      if col:
        l, r, b, t = lb - cl, rb - cl, bb - cb, tb - cb; cs.append(ch)
        bs.append(((l, uh - t, r, uh - b), (b, l, t, r), (uw - r, b, uw - l, t), (uh - t, uw - r, uh - b, uw - l))[rot // 90 % 4])
  ia = ic = 0
  for o in sh.get_objects(filter=[raw_pdf.FPDF_PAGEOBJ_IMAGE]):
    il, ib, ir, it = o.get_bounds()
    if (vw := min(ir, cr) - max(il, cl)) > 0 and (vh := min(it, ct) - max(ib, cb)) > 0: ic += 1; ia += vw * vh
  area = max(1.0, w * h); ocr = (ia >= area * 0.15 and rch < 20) or (ic > 0 and rch == 0)
  lines = [] if ocr else [s for ln in txt.splitlines() if (s := ln.strip())]
  ns = [len(f) for ln in lines if not _PG.match(ln) and len(f := _NTOK.findall(_DT.sub(" ", ln))) > 1]
  qual = not ocr and ((len(ns) > 2 and sum(ns) > 5) or (len(ns) > 1 and sum(ns) > 3 and (bool(_FIN.search(txt)) or len(_SIG.findall(txt)) > 1)))
  return {"page": pno, "text_tokens": len(toks) if col else vwn, "candidate_tables": int(qual), "needs_ocr": ocr, "width": round(w, 2), "height": round(h, 2), "heading": _heading(lines) if lines else None}, toks, (rch > 19 and ia >= area * 0.15), w, h
def _group_phrases(toks, w, h):
  if not toks: return [], 10.0, 5.0
  cws = [(b[2] - b[0]) / len(t) for t, b in toks if len(t) > 1 and b[2] > b[0]]
  hs = [b[3] - b[1] for _, b in toks if b[3] > b[1]]
  cw, lh = max(2.5, min(10.0, median(cws))) if cws else 5.0, max(6.0, min(24.0, median(hs))) if hs else 10.0
  lns, tol = [], max(3.0, lh * 0.55)
  for tk in sorted(toks, key=lambda x: ((x[1][1] + x[1][3]) / 2, x[1][0])):
    my = (tk[1][1] + tk[1][3]) / 2
    if lns and abs(lns[-1][0] - my) <= tol: ln = lns[-1]; ln[0] = (ln[0] * len(ln[1]) + my) / (len(ln[1]) + 1); ln[1].append(tk)
    else: lns.append([my, [tk]])
  wg, cg, rows = min(max(cw * 1.45, lh * 0.72, 5.0), 14.0), max(lh * 4.5, 48.0), []
  for _, lts in sorted(lns):
    phs = []
    for tk in sorted(lts, key=lambda x: x[1][0]):
      if not phs: phs.append([tk[0], [tk]]); continue
      tx, pts = phs[-1]; g = tk[1][0] - pts[-1][1][2]; ts = tx.strip()
      if -cw * 1.5 <= g <= wg: phs[-1][0] = tx + ("" if g <= max(0.8, cw * 0.18) else " ") + tk[0]; pts.append(tk)
      elif ts in _CUR and not ts.isupper() and _NUM0.match(tk[0].strip()) and 0 <= g <= cg: phs[-1][0] = ts + tk[0]; pts.append(tk)
      else: phs.append([tk[0], [tk]])
    its = [(s, _ubox([t[1] for t in pts], w, h), pts) for tx, pts in phs if (s := tx.strip())]
    if its and not (len(its) == 1 and _PG.match(its[0][0])): rows.append((its, _ubox([p[1] for p in its], w, h)))
  return rows, lh, cw
def _segment(rows, lh):
  gl, sl, blks, i, n = max(36.0, lh * 3.5), max(24.0, lh * 2.5), [], 0, len(rows)
  while i < n:
    if len(rows[i][0]) < 2: i += 1; continue
    blk, j = [rows[i]], i + 1
    while j < n:
      its, bx = rows[j]; pb = blk[-1][1]
      if bx[1] - pb[3] > gl or (min(pb[2], bx[2]) - max(pb[0], bx[0]) < -40 and len(its) > 1): break
      if len(its) > 1: blk.append(rows[j]); j += 1; continue
      k = j
      while k < n and k - j < 2 and len(rows[k][0]) == 1:
        r0 = rows[k]
        if r0[1][1] - (pb[3] if k == j else rows[k - 1][1][3]) > sl or abs(r0[0][0][1][0] - blk[0][1][0]) > 28 or len(r0[0][0][0]) > 95: break
        k += 1
      if j < k < n and len(rows[k][0]) > 1 and rows[k][1][1] - rows[k - 1][1][3] <= sl: blk.extend(rows[j:k]); j = k; continue
      break
    if len(blk) > 1 and sum(len(r[0]) > 1 for r in blk) > 1: blks.append(blk); i = j
    else: i += 1
  return blks
def _bands(blk, cw):
  bw, pad, mrs = max(1.0, max(r[1][2] for r in blk) - min(r[1][0] for r in blk)), max(1.0, min(4.0, cw * 0.35)), [r for r in blk if len(r[0]) > 1]
  if len(mrs) < 2: return []
  fn = next((i for i, r in enumerate(mrs) if any(_is_amt(p[0]) for p in r[0])), None)
  cs = fn if fn is not None and len(mrs) - fn > 1 else int(len(mrs) > 2)
  def mrg(rs):
    o = []
    for l, r in sorted((b[0], b[2]) for row in rs for _, b, _ in row[0] if b[2] - b[0] <= bw * 0.7):
      if o and l - pad <= o[-1][1] + pad: o[-1][1] = max(o[-1][1], r)
      else: o.append([l, r])
    return [tuple(x) for x in o]
  bs = mrg(mrs[cs:])
  if len(bs) < 2: bs = mrg(mrs)
  for r in mrs[:cs]:
    for _, (pl, _, pr, _), _ in r[0]:
      ovs = [i for i, (xl, xr) in enumerate(bs) if min(pr + pad, xr) - max(pl - pad, xl) > 0]
      if len(ovs) == 1: bs[ovs[0]] = (min(bs[ovs[0]][0], pl), max(bs[ovs[0]][1], pr))
      elif not ovs: bs.append((pl, pr)); bs.sort()
  return bs
def _units(t):
  return " ".join((m.group(1) or m.group(0)).split()).strip("() ;") if (m := _UNIT.search(t)) else None
def _meta(tbl, prows, others, pg_hd, is0):
  tl, tt, tr, tb = tbl["bbox"]; abv, blw = [], []
  for its, (rl, rt, rr, rb) in prows:
    if min(rr, tr) <= max(rl, tl) or any(min(rr, o[2]) > max(rl, o[0]) and min(rb, o[3]) > max(rt, o[1]) for o in others): continue
    if 0 < len(tx := " ".join(p[0] for p in its).strip()) <= 300:
      if tt - 95 <= rb <= tt + 2: abv.append(tx)
      elif tb - 1 <= rt <= tb + 42: blw.append(tx)
  abv6 = abv[-6:][::-1]
  u = next((v for ln in (*abv6, *(c["text"] for r in tbl["rows"][:2] for c in r if c["role"] == "header"), *blw[:3]) if (v := _units(ln))), None)
  cands = [ln for ln in abv6 if not _SKIPT.match(ln) and (not (lu := _units(ln)) or len(ln) > len(lu) + 18)]
  tbl["title"], tbl["units"] = _heading(cands, True) or (pg_hd if is0 else None), u
def _build(blk, bs, pno, w, h, tid):
  nc, nr = len(bs), len(blk)
  if nr < 2 or not 2 <= nc <= 60 or nr > 500 or nr * nc > 10000: return None
  tbox, tw, slots, spans = _ubox([r[1] for r in blk], w, h), max(1.0, bs[-1][1] - bs[0][0]), {}, set()
  for r, (its, rb) in enumerate(blk):
    if len(its) == 1 and (rb[2] - rb[0] > tw * 0.55 or its[0][0].endswith(":")): slots[(r, 0)] = [its[0]]; spans.add(r); continue
    for ph in sorted(its, key=lambda p: p[1][0]):
      pl, pr = ph[1][0], ph[1][2]
      m = [i for i, (bl, br) in enumerate(bs) if min(pr, br) - max(pl, bl) > 0.5]
      slots.setdefault((r, m[0] if m else min(range(nc), key=lambda i: abs((bs[i][0] + bs[i][1]) / 2 - (pl + pr) / 2))), []).append(ph)
  txts = [[" ".join(p[0] for p in slots.get((r, c), ())).strip() for c in range(nc)] for r in range(nr)]
  he = mhdr = 0
  for r in range(min(4, nr - 1)):
    row = txts[r]
    if any(_is_amt(t) for t in row) or (mhdr and sum(map(bool, row)) == 1 and row[0]): break
    if any(row): he, mhdr = r + 1, mhdr or sum(map(bool, row)) > 1
  dp = [[parse_cell(txts[r][c], "data") for c in range(nc)] for r in range(nr)]
  c0 = [dp[r][0]["kind"] == "text" for r in range(he, nr) if txts[r][0]]
  c0_lbl, br = bool(c0) and sum(c0) >= len(c0) * 0.6, range(he, nr)
  eu_c = {c for c in range(nc) if any(dp[r][c]["format_hint"] == _EU and "," in txts[r][c] for r in br) and not any(dp[r][c]["format_hint"] == _US and "." in txts[r][c] and not _D3.search(txts[r][c]) for r in br)}
  grid, n_num, n_pop = [], 0, 0
  for r in range(nr):
    ih, l0 = r < he, txts[r][0]; isec = not ih and (r in spans or (bool(l0) and not any(txts[r][1:])))
    rk = "data" if ih or isec or not l0 else ("subtotal" if _SUB.match(l0) else "total" if _TOT.match(l0) else "data")
    rcs = []
    for c in range(nc):
      tx, g = txts[r][c], slots.get((r, c))
      role = "header" if ih else "section" if isec and c == 0 else "row_label" if c == 0 and c0_lbl else rk
      pv = (parse_cell(tx, role, True) if c in eu_c else dp[r][c]) if role in _VROLES else _cv(k="blank" if not tx else "text")
      n_num += int(not ih and pv["kind"] in ("number", "percent"))
      rcs.append({"text": tx, "role": role, **pv, "page": pno, "bbox": _rb(_ubox([t[1] for p in g for t in p[2]], w, h)) if g else None})
    n_pop += int(not ih and sum(map(bool, txts[r])) > 1); grid.append(rcs)
  return {"table_id": tid, "title": None, "units": None, "pages": [pno], "bbox": _rb(tbox), "rows": grid} if nr > he and n_num and n_pop else None
def _pages(spec, n):
  if spec.strip().lower() == "all": return list(range(1, n + 1))
  ps = set()
  for pt in (p.strip() for p in spec.split(",") if p.strip()):
    a, b = (int(x) for x in pt.split("-", 1)) if "-" in pt else (int(pt), int(pt))
    if not 1 <= a <= b <= n: raise ValueError(f"Page '{pt}' out of bounds (1..{n})")
    ps.update(range(a, b + 1))
  if not ps: raise ValueError("No valid pages")
  return sorted(ps)
def run(mode, pdf, pages="all", max_pages=500, out=None):
  if not pdfium: return _err("missing_dependency", "pypdfium2 required (`uv run` or `pip install pypdfium2`).")
  if not pdf.is_file(): return _err("file_not_found", f"PDF not found: {pdf}")
  if not pdf.stat().st_size: return _err("corrupt_pdf", f"Empty PDF: {pdf}")
  try: doc = pdfium.PdfDocument(str(pdf))
  except (pdfium.PdfiumError, OSError, ValueError) as e: return _err("encrypted_pdf", "Encrypted PDF not supported") if "password" in str(e).lower() or getattr(e, "err_code", None) == 4 else _err("corrupt_pdf", f"Invalid PDF: {e}")
  warns, tables, spages = [], [], []
  try:
    with doc:
      pc, lim = len(doc), max(1, max_pages)
      if not pc: warns.append("PDF has 0 pages"); target = []
      else:
        try: target = list(range(1, pc + 1)) if mode == "scan" else _pages(pages, pc)
        except ValueError as e: return _err("invalid_pages", str(e))
        if len(target) > lim: warns.append(f"Capped to {lim}/{len(target)} pages"); target = target[:lim]
      tid = 0
      for pno in target:
        with closing(doc[pno - 1]) as sh: meta, toks, mixed, pw, ph = _inspect_page(sh, pno, mode == "extract")
        if meta["needs_ocr"]: warns.append(f"Page {pno}: scanned/image-only (needs_ocr=true)")
        elif mode == "extract":
          prows, lh, cw = _group_phrases(toks, pw, ph); ptbls = []
          for blk in _segment(prows, lh):
            if (bs := _bands(blk, cw)) and (t := _build(blk, bs, pno, pw, ph, f"t{tid + 1}")): tid += 1; ptbls.append(t)
          for i, t in enumerate(ptbls): _meta(t, prows, [o["bbox"] for o in ptbls if o is not t], meta.get("heading"), i == 0)
          meta["candidate_tables"] = len(ptbls)
          if mixed: warns.append(f"Page {pno}: mixed text and images")
          tables.extend(ptbls)
        spages.append(meta)
  except (pdfium.PdfiumError, OSError, ValueError, TypeError, IndexError, RuntimeError) as e: return _err("extraction_failed", f"PDF error: {e}")
  res = {"schema_version": "1.0", "source": {"filename": pdf.name, "path": str(pdf.resolve()), "sha256": _sha256(pdf), "page_count": pc, "extraction_mode": "native_fast"}, "scan_summary": {"outline": _outline(pdf), "pages": spages}, "warnings": warns, "tables": tables}
  enc = json.dumps(res, ensure_ascii=False, indent=2)
  if not out: print(enc); return 0
  out.parent.mkdir(parents=True, exist_ok=True); out.write_text(enc + "\n", encoding="utf-8")
  print(json.dumps({"ok": True, "mode": mode, "output": str(out), "pages": len(spages), "tables": len(tables), "ocr_pages": [p["page"] for p in spages if p["needs_ocr"]], "warnings": warns}, ensure_ascii=False))
  return 0
def main(argv=None):
  ap = argparse.ArgumentParser(description="Financial PDF table extractor.")
  sub = ap.add_subparsers(dest="cmd", required=True)
  for nm in ("scan", "extract"):
    sp = sub.add_parser(nm); sp.add_argument("pdf_path", type=Path)
    if nm == "extract": sp.add_argument("--pages", default="all")
    sp.add_argument("--max-pages", type=int, default=500); sp.add_argument("--out", type=Path, default=None)
  a = ap.parse_args(argv)
  return run(a.cmd, a.pdf_path, getattr(a, "pages", "all"), a.max_pages, a.out)
if __name__ == "__main__": raise SystemExit(main())
