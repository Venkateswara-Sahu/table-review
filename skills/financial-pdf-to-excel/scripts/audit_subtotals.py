#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Financial table subtotal auditor."""
import argparse
import csv
import hashlib
import json
import re
import sys
from decimal import Decimal as D
from decimal import InvalidOperation, localcontext
from pathlib import Path

BADGES = {"exact": "Σ", "rounding": "Σ≈", "mismatch": "Σ!", "missing_reported": "Σ?"}
DASH, WS, R, I, N5 = set("-–—−") | {"--"}, " \t\u00a0", re.compile, re.IGNORECASE, (None,) * 5
GT, SUB, CF, PCT, DZ, NUM = "grand_total", "subtotal", "cross_foot", "percent", "dash_zero", "number"
_P = r"[+-]?(?:0|[1-9]\d*"
_NUM = {"us": R(_P + r"|[1-9]\d{0,2}(?:,\d{3})+)(?:\.\d+)?\Z"), "eu": R(_P + r"|[1-9]\d{0,2}(?:[.\u00a0 ]\d{3})+)(?:,\d+)?\Z"), "in": R(_P + r"|[1-9]\d?(?:,\d{2})*,\d{3})(?:\.\d+)?\Z")}
_EU_TR = str.maketrans(",", ".", ". \u00a0")
_EU_SIG, _US_SIG = R(r"(?:\d[.\u00a0 ]\d{3},\d{1,4}|\d+,\d{1,2})\s*(?:%|\)|€|EUR)?\Z"), R(r"\d+\.\d{1,2}\s*(?:%|\)|[$€£₹¥])?\Z")
_YEAR = R(r"^(?:19|20)\d{2}$")
_PERIOD = R(r"^(?:(?:19|20)\d{2}[AE]?|FY\s*'?\d{2,4}[AE]?|Q[1-4]\s*'?\d{0,4}|[1-4]Q\d{2,4}|H[12]\s*'?\d{0,4}|YTD|LTM|TTM)$", I)
_FN = R(r"(?<=[\d)%])\s*(\((?:[1-9]\d?|[a-zA-Z])\)|\[(?:[1-9]\d?|[a-zA-Z])\]|[*†‡§¹²³⁴⁵⁶⁷⁸⁹⁰]+)\s*$")
_CONT = R(r"\s*\(?\bcont(?:inued|\.?|'?d)?\)?\.?\s*$", I)
_ISO, _SYM = r"(?:USD|EUR|GBP|INR|CAD|AUD|JPY|CHF|CNY|HKD|SGD|NZD)", r"(?:US\$|CA\$|HK\$|NZ\$|A\$|S\$|[$€£₹¥])"
_CPRE = R(rf"^({_SYM}|(?:Rs\.?|{_ISO})(?=[\s(+\-−\d]))[{WS}]*")
_CSUF = R(rf"[{WS}]*({_SYM}|(?<=\s)(?:Rs\.?|{_ISO}))$")
_P2D = lambda s: dict(p.split(":") for p in s.split())
_CNORM = _P2D("US$:$ EUR:€ GBP:£ INR:₹ Rs.:₹ Rs:₹ JPY:¥")
_FAM = _P2D("$:USD CA$:CAD A$:AUD HK$:HKD S$:SGD NZ$:NZD €:EUR £:GBP ₹:INR ¥:JPY")
_TOT_ROW = R(r"^(?:(?:grand |sub-?)?total|sum|net (?:income|loss|revenues?|sales|cash|operating|profit|assets|liabilities|earnings|proceeds|change|increase|decrease)|gross (?:profit|margin)|operating (?:income|loss|profit)|(?:income|loss|profit|earnings) before|(?:adjusted )?ebitda?|balance (?:at|as of) end|cash and cash equivalents at end|ending balance)\b", I)
_GRAND = R(r"\b(?:grand total|total assets|total liabilities and .*equity|net (?:income|loss|earnings))\b", I)
_EXC = r"per[ -]share|ratio|bps|basis points?"
_EX_ROW = R(rf"\b(?:{_EXC}|weighted[- ]average|shares? outstanding|basic|diluted|eps|margin %)\b", I)
_EX_COL = R(rf"\b(?:{_EXC}|change|yoy|qoq|shares|margin|notes?|ref)\b|%\s*(?:change|diff|var)", I)
_TOT_COL, _Q_COL, _FY_COL = R(r"\b(?:total|consolidated|combined|full year|ytd)\b", I), R(r"\b(?:Q[1-4]|[1-4]Q)\b", I), R(r"^\s*FY\b", I)
_YLBLS = {"", "item", "line item", "year", "years", "period", "fiscal year", "in millions", "in thousands"}
_RMAP = {"column_header": "header", "row_header": "row_label", "label": "row_label", "section_header": "section"}
_TXTR = {"header", "row_label", "section"}
_VROLES, _SKIPR = _TXTR | {"data", SUB, "total"}, _TXTR | set(_RMAP)


def _scurr(s, pre):
  m = (_CPRE if pre else _CSUF).search(s)
  r = (s[m.end():] if pre else s[:m.start()]) if m else ""
  return (r, _CNORM.get(m.group(1), m.group(1))) if r else (s, None)

def _sign_curr(s):
  if not (s := s.strip(WS)): return None
  unp = lambda t: x if len(t) > 1 and t[0] == "(" and t[-1] == ")" and (x := t[1:-1].strip(WS)) and x[0] not in "+-" else ""
  if x0 := unp(s):
    x, c = _scurr(x0, True)
    if c is None: x, c = _scurr(x, False)
    return (x, True, c, True) if x and x[0] not in "+-" else None
  sg, s = (s[0], s[1:].lstrip(WS)) if s[0] in "+-" else ("", s)
  s, c = _scurr(s, True)
  if not s: return None
  if s[0] in "+-":
    if sg: return None
    sg, s = s[0], s[1:].lstrip(WS)
  if c is None: s, c = _scurr(s, False)
  if not sg and (x := unp(s)): return x, True, c, True
  return (sg + s, False, c, False) if s else None

def _pdec(b, neg, m):
  if not _NUM[m].fullmatch(b): return None
  raw = b.translate(_EU_TR) if m == "eu" else b.replace(",", "")
  try: v = D(raw)
  except InvalidOperation: return None
  v = v.copy_negate() if neg else v
  t = v.as_tuple()
  return None if len(t.digits) > 15 or t.exponent < -12 or v.adjusted() > 14 else (v, max(0, -t.exponent))

def parse_financial(text, role="data", *, prefer_eu=False):
  if text is None or not (raw := str(text).strip(WS)): return "blank", *N5
  if role in _SKIPR or len(raw) > 128: return "text", *N5
  m = _FN.search(raw)
  cl, fn = (raw[:m.start()].rstrip(WS), m.group(1)) if m else (raw, None)
  if cl in DASH: return DZ, D(0), None, DZ, 0, fn
  cl = cl.replace("−", "-")
  pneg, st = cl[0] == "(" and cl[-1] == ")", -1 if prefer_eu else 1
  pc = cl[1:-1].strip(WS) if pneg else cl
  if pc.endswith("%") and not (pneg and pc[0] in "+-"):
    for mode in ("us", "eu")[::st]:
      if res := _pdec(pc[:-1].rstrip(WS), pneg, mode): return PCT, res[0].scaleb(-2), None, PCT, res[1], fn
  if not (ext := _sign_curr(cl)): return "text", *N5
  body, neg, cur, acct = ext
  eu_ok = prefer_eu or "," in body or cur == "€"
  for mode in ("us", "in", "eu")[::st]:
    if (mode != "eu" or eu_ok) and (res := _pdec(body, neg, mode)):
      return NUM, res[0], cur, ("accounting" if acct else "currency" if cur else {"eu": "eu", "in": "indian"}.get(mode, NUM)), res[1], fn
  return "text", *N5

def _cell(t, r, d=None, k="blank", cur=None, h=None, ds=None, pg=None, bb=None, fn=None):
  v = None if d is None else (0 if d == 0 else int(d) if d == d.to_integral_value() else float(d))
  c = {"text": t, "role": r, "value": v, "kind": k, "currency": cur, "format_hint": h, "decimals": ds, "page": pg, "bbox": bb}
  if fn: c["footnote"] = fn
  if d is not None: c["_dec"] = d
  return c

def normalize_table(rt, idx):
  g = rt.get
  rows = list(g("rows") or [])
  if isinstance(h := g("headers"), list) and h: rows = ([h] if not isinstance(h[0], list) else h) + rows
  out = {"title": None, "units": None, "bbox": None, **rt, "table_id": str(g("table_id") or f"t{idx+1}"), "pages": list(g("pages") or []), "rows": [], "subtotals": []}
  out.pop("headers", None)
  if not rows: return out
  nc = max((len(r) for r in rows if isinstance(r, list)), default=1)
  pad = [((r if isinstance(r, list) else [r]) + [""] * nc)[:nc] for r in rows]
  ct = lambda x: next((str(x[k]) for k in ("text", "raw_text", "value") if x.get(k) is not None), "") if isinstance(x, dict) else ("" if x is None else str(x))
  mr = lambda r: _RMAP.get(r, r)
  peu = sum(bool(_EU_SIG.search(t)) - bool(_US_SIG.search(t)) for r in pad for c in r if (t := ct(c).strip())) > 0
  s0 = int(nc > 1)
  hr = {i for i, r in enumerate(pad) if (ds := [c for c in r if isinstance(c, dict)]) and sum(mr(c.get("role")) == "header" for c in ds) * 2 >= len(ds)}
  if not hr and len(pad) > 1:
    for i in range(min(3, len(pad) - 1)):
      nl = [ct(pad[i][j]).strip() for j in range(s0, nc)]
      if any(nl) and all(not t or _PERIOD.fullmatch(t) or parse_financial(t)[0] not in (NUM, PCT, DZ) for t in nl): hr.add(i)
      else: break
  pgs = {p for p in out["pages"] if isinstance(p, int)}
  for ri, row in enumerate(pad):
    nr = []
    for ci, cell in enumerate(row):
      o = cell if isinstance(cell, dict) else {}; og = o.get
      t, r0 = ct(cell), mr(og("role"))
      role = "header" if ri in hr else (r0 if r0 in _VROLES else ("row_label" if ci < s0 else "data"))
      k, d, cur, h, ds_, fn = parse_financial(t, role, prefer_eu=peu)
      if k == "blank" and (v0 := og("value")) is not None and not isinstance(v0, bool) and role != "header":
        try:
          if (dv := D(str(v0))).is_finite(): d, t, k, h, ds_ = dv, format(dv, "f"), NUM, NUM, max(0, -_mexp([dv]))
        except InvalidOperation: pass
      if isinstance(pg := og("page"), int): pgs.add(pg)
      nr.append(_cell(t, role, d, k, cur or og("currency"), h or og("format_hint"), og("decimals") if ds_ is None else ds_, pg, og("bbox"), fn))
    if ri not in hr and (vt := [t for c in nr[s0:] if (t := c["text"].strip())]) and all(_YEAR.fullmatch(t) for t in vt) and (nr[0]["text"].strip().lower() if s0 else "") in _YLBLS:
      nr = [_cell(t := c["text"], "header", k="text" if t.strip() else "blank", pg=c["page"], bb=c["bbox"]) for c in nr]
    out["rows"].append(nr)
  if pgs: out["pages"] = sorted(pgs)
  return out

def stitch_tables(tbls):
  if len(tbls) < 2: return tbls
  nt = lambda s: " ".join(s.casefold().split())
  bt = lambda t: nt(_CONT.sub("", t["title"] or ""))
  cl = lambda t: len(t["rows"][0]) if t["rows"] else 0
  f1 = lambda g, k: next((t[k] for t in g if t[k]), None)
  sg = [[[nt(c["text"]) for c in r] for r in t["rows"][:3] if r and all(c["role"] == "header" for c in r)] for t in tbls]
  def mh(rs, fh):
    for r in range(n := min(len(fh), max(0, len(rs) - 1))):
      ps = [(fh[r][i], nt(rs[r][i]["text"])) for i in range(min(len(fh[r]), len(rs[r]))) if fh[r][i] or rs[r][i]["text"].strip()]
      if not ps or sum(x == y for x, y in ps) / len(ps) < 0.75: return r
    return n
  gs = [[0]]
  for i in range(1, len(tbls)):
    a, b = tbls[gs[-1][-1]], tbls[i]
    ac, bc, ap, bp, at, b_t = cl(a), cl(b), a["pages"], b["pages"], bt(a), bt(b)
    if min(ac, bc) > 1 and abs(ac - bc) < 2 and (not ap or not bp or bp[0] - ap[-1] in (0, 1)) and (not at or not b_t or at == b_t) and (mh(b["rows"], sg[gs[-1][0]]) or (b["title"] and _CONT.search(b["title"])) or (not sg[i] and ac == bc)): gs[-1].append(i)
    else: gs.append([i])
  out = []
  for gi in gs:
    if len(gi) == 1: out.append(tbls[gi[0]]); continue
    g, fh = [tbls[k] for k in gi], sg[gi[0]]
    mc, rout = max(len(r) for t in g for r in t["rows"]), []
    for pi, p in enumerate(g):
      fb = (p["pages"] or [None])[0]
      for r in p["rows"][mh(p["rows"], fh) if pi else 0:]:
        rout.append(r + [_cell("", "data", pg=next((c["page"] for c in r if c["page"] is not None), fb)) for _ in range(mc - len(r))])
    out.append({**g[0], "title": (_CONT.sub("", t0).strip() or t0) if (t0 := f1(g, "title")) else None, "units": f1(g, "units"), "pages": sorted({x for t in g for x in t["pages"] if isinstance(x, int)}), "rows": rout, "stitched_from": [t["table_id"] for t in g], "subtotals": []})
  return out

def _fmt(v, me):
  if me < 0:
    try: return format(v.quantize(D(10) ** me), "f")
    except InvalidOperation: pass
  return format(v, "f")

def _dsum(vs):
  with localcontext() as c: c.prec = 64; return sum(vs, D(0))

_mexp = lambda vs: min((e for v in vs if isinstance(e := v.as_tuple().exponent, int)), default=0)

def _pick(hyps, rep, tol, grand=False):
  ev = []
  for t, k, ci in hyps:
    vs = [x[2] for x in t]
    sv = _dsum(vs); dv = rep - sv; me = _mexp([*vs, rep])
    st = "exact" if dv == 0 else ("rounding" if tol > 0 and abs(dv) <= tol * (D(10) ** me) else "mismatch")
    ev.append((t, k, ci, sv, dv, st, me))
    if st != "mismatch": return ev[-1]
  return min((r for r in ev if grand and r[1] == GT), key=lambda r: abs(r[4]), default=ev[0])

def audit_table(tbl, tol=2):
  R_ = tbl.get("rows") or []
  nr, nc = len(R_), len(R_[0]) if R_ else 0
  if nr < 2 or nc < 2: tbl["subtotals"] = []; return []
  hr = [r for r, rw in enumerate(R_) if rw and all(c["role"] == "header" for c in rw)]
  hrs = set(hr)
  br = [r for r in range(nr) if r not in hrs]
  lc = [c for c in range(nc) if any(R_[r][c]["role"] == "row_label" for r in br) and not any("_dec" in R_[r][c] for r in br)] or [0]
  vc0 = [c for c in range(nc) if c not in lc]
  rl = [" ".join(t for c in lc if (t := R_[r][c]["text"].strip())) for r in range(nr)]
  ch = [" ".join(t for r in hr if (t := R_[r][c]["text"].strip())) for c in range(nc)]
  cd = lambda c, p: c.get("_dec") if c["kind"] in ((PCT, DZ) if p else (NUM, DZ)) else None
  co = lambda cs, p: [(r, c, v, R_[r][c]) for r, c in cs if (v := cd(R_[r][c], p)) is not None]
  ok = lambda ts, tc: len(ts) > 1 and len({_FAM.get(c, c) for c in [*(x[3]["currency"] for x in ts), tc["currency"]] if c}) <= 1

  acols, pc = [], set()
  for c in vc0:
    if (b := [R_[r][c] for r in br if R_[r][c]["kind"] != "blank"]) and not _EX_COL.search(ch[c]):
      acols.append(c)
      if sum(x["kind"] == PCT for x in b) * 2 > len(b): pc.add(c)

  sr, cr = set(), []
  for r in br:
    lb, rw = rl[r], R_[r]
    ht, mt = any(rw[c]["role"] in (SUB, "total") for c in vc0), bool(lb and _TOT_ROW.search(lb))
    if any(c["role"] == "section" for c in rw) or (lb and not any("_dec" in rw[c] for c in vc0) and not (mt or ht)): sr.add(r)
    if (mt or ht) and not _EX_ROW.search(lb): cr.append((r, lb or f"Row {r+1}"))

  nd, subs, acts, cons, seen = hrs | sr | {r for r, _ in cr}, [], {}, {}, set()
  fm = lambda v, m: None if v is None else _fmt(v, m)
  emit = lambda d, k, tgt, ts, ev, rv, dv, st, me, lb: subs.append({"id": f"s{len(subs)+1}", "direction": d, "kind": k, "target": tgt, "sources": [[r, c] for r, c, *_ in ts], "expected": fm(ev, me), "reported": fm(rv, me), "delta": fm(dv, me), "status": st, "badge": BADGES[st], "label": lb})

  for tr, lb in cr:
    ig = bool(_GRAND.search(lb))
    for col in acols:
      tc = R_[tr][col]; wp = col in pc or tc["kind"] == PCT
      if wp and tc["kind"] not in (PCT, DZ, "blank"): continue
      rep, dc = cd(tc, wp), []
      for r in range(tr - 1, -1, -1):
        if r in nd: break
        dc.append((r, col))
      dr, act, flb = co(reversed(dc), wp), acts.get(col, []), f"{lb} ({ch[col]})" if ch[col] else lb
      cc = cons.setdefault(col, set())
      unc = co([(r, col) for r in range(tr) if r not in nd and r not in cc], wp)
      if rep is None:
        cm = next((x for x in (dr, act, [] if col in seen else unc) if len(x) > 1), [])
        if tc["kind"] == "blank" and ok(cm, tc):
          vs = [x[2] for x in cm]
          emit("vertical", SUB if cm is dr else GT, [tr, col], cm, _dsum(vs), None, None, "missing_reported", _mexp(vs), flb)
        continue
      hs = []
      ah = lambda ts, k, ci, hs=hs, tc=tc: ok(ts, tc) and hs.append((ts, k, ci))
      ah(dr, SUB, [])
      if act and dr: ah([act[-1], *dr], GT if ig else SUB, [len(act) - 1])
      for si in (0, *range(len(act) - 2, 0, -1)): ah(act[si:], GT, list(range(si, len(act))))
      if act and unc:
        tp = sorted(act + unc)
        for si in range(len(act) - 1, -1, -1): ah([x for x in tp if x[0] >= act[si][0]], GT, list(range(si, len(act))))
      if col not in seen and len(unc) > len(dr): ah(unc, GT, [])
      if not hs: continue
      ts, knd, ci, ev, dv, st, me = _pick(hs, rep, tol, ig)
      knd = GT if ig and (ci or knd == GT) else knd
      emit("vertical", knd, [tr, col], ts, ev, rep, dv, st, me, flb)
      if tc["role"] in ("data", SUB): tc["role"] = "total" if knd == GT else SUB
      seen.add(col); cc.update(r for r, *_ in ts)
      acts[col] = [x for i, x in enumerate(act) if i not in ci] + [(tr, col, rep, tc)]

  htc, vc, qs = [], [], 0
  for c in acols:
    if c in pc: continue
    if _Q_COL.search(ch[c]): qs += 1; vc.append(c)
    elif _TOT_COL.search(ch[c]) or (qs > 1 and _FY_COL.search(ch[c])): htc.append(c)
    else: vc.append(c)
  for r in br:
    if not htc or r in sr or _EX_ROW.search(rl[r]): continue
    pht, lhc = [], -1
    for tci in htc:
      tc = R_[r][tci]; wp = tc["kind"] == PCT
      if (rep := cd(tc, wp)) is not None:
        hh = [(ts, CF, []) for ts in (co([(r, c) for c in vc if lhc < c < tci], wp), pht) if ok(ts, tc)]
        if not pht and not hh and ok(al := co([(r, c) for c in vc if c < tci], wp), tc): hh = [(al, CF, [])]
        if hh:
          ht, _, _, ev, dv, st, me = _pick(hh, rep, tol)
          emit("horizontal", CF, [r, tci], ht, ev, rep, dv, st, me, f"{rl[r] or f'Row {r+1}'} ({ch[tci] or 'Total'})")
          pht.append((r, tci, rep, tc))
      lhc = tci
  tbl["subtotals"] = subs
  return subs

def load_input(p: Path):
  txt = (raw := p.read_bytes()).decode("utf-8-sig")
  w = lambda m, ts, ex=None: {"schema_version": "1.0", "source": {"filename": p.name, "path": str(p), "sha256": hashlib.sha256(raw).hexdigest(), "page_count": None, "extraction_mode": m}, "warnings": [], **(ex or {}), "tables": ts}
  t1 = lambda rs: [{"table_id": "t1", "title": p.stem, "rows": rs}]
  if p.suffix.lower() == ".csv": return w("csv", t1([r for r in csv.reader(txt.splitlines()) if any(c.strip() for c in r)]))
  d = json.loads(txt)
  if isinstance(d, dict):
    if isinstance(d.get("tables"), list): return w("json", d["tables"], d)
    if isinstance(d.get("rows"), list): return w("simplified_json", [d])
  if isinstance(d, list): return w("simplified_json", d if d and all(isinstance(x, dict) and "rows" in x for x in d) else t1(d))
  raise ValueError("Unsupported JSON")

def render_markdown(doc):
  s, sep, h0, mr = doc["audit_summary"], "|---|---|---|---|---:|---:|---:|", "|Table|ID|Check|", lambda cs: "|" + "|".join(str(x) for x in cs) + "|"
  out = ["# Audit Report", "", f"- **Source:** `{(doc.get('source') or {}).get('filename', '?')}` | **Tables:** {s['tables_audited']} | **Status:** {'PASS' if s['all_passed'] else 'FAIL'}", f"- **Checks:** {s['total_checks']} ({s['exact']} Σ, {s['rounding']} Σ≈, {s['mismatch']} Σ!, {s['missing_reported']} Σ?)", ""]
  if s["mismatches"]:
    out += ["## Mismatches (Σ!)", "", h0 + "Dir|Expected|Reported|Delta|", sep, *[mr([m["table_title"] or m["table_id"], *(m[k] for k in ("subtotal_id", "label", "direction", "expected", "reported", "delta"))]) for m in s["mismatches"]], ""]
  rows = [mr([t["title"] or t["table_id"], x["id"], x["label"], x["kind"], x["expected"], x["reported"] or "—", x["delta"] or "—", f"{x['badge']} {x['status']}"]) for t in doc["tables"] for x in t["subtotals"]]
  return "\n".join(out + ["## Checks", "", h0 + "Kind|Expected|Reported|Delta|Status|", sep + "---|", *(rows or ["|—|—|None|—|—|—|—|—|"])]) + "\n"

def audit_document(doc, *, stitch=False, rounding_tol=2):
  tbls = [normalize_table(t, i) for i, t in enumerate(doc.get("tables") or [])]
  if stitch and len(tbls) > 1: tbls = stitch_tables(tbls)
  cnt, mism = {k: 0 for k in BADGES}, []
  for t in tbls:
    for s in audit_table(t, tol=rounding_tol):
      cnt[s["status"]] += 1
      if s["status"] == "mismatch": mism.append({"table_id": t["table_id"], "table_title": t["title"], "subtotal_id": s["id"], **{k: s[k] for k in ("label", "direction", "target", "expected", "reported", "delta", "badge")}})
    for r in t["rows"]:
      for c in r: c.pop("_dec", None)
  doc["tables"], doc["audit_summary"] = tbls, {"tables_audited": len(tbls), "total_checks": sum(cnt.values()), **cnt, "all_passed": not cnt["mismatch"], "mismatches": mism}
  return doc

def main(argv=None):
  for s in (sys.stdout, sys.stderr):
    if hasattr(s, "reconfigure"): s.reconfigure(encoding="utf-8", errors="replace")
  ap = argparse.ArgumentParser(); aa = ap.add_argument
  for f in ("input", "--out", "--report"): aa(f)
  for f in ("--stitch", "--strict"): aa(f, action="store_true")
  aa("--rounding-tol", type=int, default=2)
  a, jd = ap.parse_args(argv), lambda x, i=None: json.dumps(x, ensure_ascii=False, indent=i)
  fail = lambda m: (sys.stderr.write(jd({"ok": False, "error": "audit_error", "message": m}) + "\n"), 1)[1]
  if a.rounding_tol < 0: return fail("--rounding-tol must be >= 0")
  if not (p := Path(a.input)).is_file(): return fail(f"Not found: {p}")
  try: res = audit_document(load_input(p), stitch=a.stitch, rounding_tol=a.rounding_tol)
  except (OSError, UnicodeError, ValueError, TypeError, KeyError, csv.Error) as e: return fail(f"{type(e).__name__}: {e}")
  put = lambda fp, s: ((q := Path(fp)).parent.mkdir(parents=True, exist_ok=True), q.write_text(s, encoding="utf-8"))
  if a.report: put(a.report, render_markdown(res))
  if a.out:
    put(a.out, jd(res, 2))
    print(jd({"ok": True, "output_path": a.out, "audit_summary": res["audit_summary"], **({"report_path": a.report} if a.report else {})}))
  else: print(jd(res, 2))
  return 2 if a.strict and not res["audit_summary"]["all_passed"] else 0

if __name__ == "__main__": raise SystemExit(main())
