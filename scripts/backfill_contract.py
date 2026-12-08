# -*- coding: utf-8 -*-
"""backfill_contract.py —— 补齐 CIR 契约字段（幂等，可重复跑）

补三样，都不改原文、不新造事实：
  1. missing_reasons：按字段逐个写缺失原因（原文有没有这个标记，是判据）
  2. constraints.indications：把 body.indications（原文主治整句）落成 unparsed 条目
     —— 「原文引用是一等公民」的落地；不解析成表达式，闸门只展示不阻断
  3. terms.plain：给术语加 plain 结构（short 留空，colloquial 从顶层搬入）
     —— 不编造释义；输出端旁注直接用 colloquial

**不搬 extra.未解析片段**：那是组成解析的残渣（"1"、"煎汁"、"蜜丸"），
不是约束。塞进 constraints 会让闸门拿垃圾做判断。

用法：python scripts/backfill_contract.py [--dry-run]
"""
import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FORMULAS = ROOT / "data" / "03_cir" / "formulas_dedup.jsonl"
TERMS = ROOT / "data" / "04_terms" / "terms.jsonl"

# 字段 → 原文里对应的标记词。有标记却没抽出来 = parser_miss；没标记 = not_in_source
FIELD_MARKERS = {
    "composition": ("组成",),
    "indications": ("主治",),
    "usage": ("用法", "服法", "饮法"),
    "modification": ("加减",),
    "case_refs": ("典型病例", "复诊", "三诊"),
}


def has_marker(original, words):
    return any(w in original for w in words)


def compute_missing(rec):
    """按当前数据重算缺失原因（不依赖上一次结果，保证幂等）"""
    o = rec.get("evidence", {}).get("original") or ""
    body = rec.get("body") or {}
    out = {}
    for field, words in FIELD_MARKERS.items():
        val = body.get(field)
        if val:
            continue
        out[field] = "parser_miss" if has_marker(o, words) else "not_in_source"
    # 组成缺失另给细因：编号式（1。2。）会让截断规则把整段截没
    if out.get("composition") == "parser_miss" and len(re.findall(r"\d{1,2}\s*。", o)) >= 2:
        out["composition"] = "parser_miss_numbered"
    sd = (rec.get("extra") or {}).get("source_defect")
    if sd:
        out["source_text"] = "source_defect"
    return out


def patch_formulas(dry):
    rows = [json.loads(l) for l in FORMULAS.open(encoding="utf-8") if l.strip()]
    n_ind = n_miss = n_defect = 0
    for r in rows:
        mr = compute_missing(r)
        if mr:
            n_miss += 1
        r["missing_reasons"] = mr

        ind = (r.get("body") or {}).get("indications")
        cons = r.setdefault("constraints", {})
        if ind and not cons.get("indications"):
            cons["indications"] = [{"raw": ind, "parse_status": "unparsed"}]
            n_ind += 1

        # 源文坏字：只标注，不替换（guessing 会破坏"原文不改"）
        o = (r.get("evidence") or {}).get("original") or ""
        if re.search(r"[\ufffd]|(?<![A-Za-z])\?(?![A-Za-z])|酉每", o):
            r.setdefault("extra", {})["source_defect"] = ["源文自带坏字（酉每/? ），未改写"]
            n_defect += 1

    if not dry:
        tmp = FORMULAS.with_suffix(".jsonl.tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        tmp.replace(FORMULAS)
    print(f"formulas: {len(rows)} 条｜写 missing_reasons {n_miss} 条｜"
          f"补 unparsed 主治 {n_ind} 条｜标源文坏字 {n_defect} 条")
    return n_miss, n_ind, n_defect


def patch_terms(dry):
    rows = [json.loads(l) for l in TERMS.open(encoding="utf-8") if l.strip()]
    n_plain = n_has_col = 0
    for t in rows:
        col = [c for c in (t.get("colloquial") or []) if c]
        if "plain" not in t:
            t["plain"] = {"short": "", "colloquial": col, "reviewed": False,
                          "source": "colloquial_only" if col else "pending"}
            n_plain += 1
        else:
            if col and not (t["plain"].get("colloquial")):
                t["plain"]["colloquial"] = col
        if col:
            n_has_col += 1
    if not dry:
        tmp = TERMS.with_suffix(".jsonl.tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            for t in rows:
                fh.write(json.dumps(t, ensure_ascii=False) + "\n")
        tmp.replace(TERMS)
    print(f"terms: {len(rows)} 条｜新增 plain {n_plain} 条｜带口语说法 {n_has_col} 条"
          f"（short 留空，不编造释义）")
    return n_plain, n_has_col


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    patch_formulas(a.dry_run)
    patch_terms(a.dry_run)
    if a.dry_run:
        print("\n[dry-run] 未写盘")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
