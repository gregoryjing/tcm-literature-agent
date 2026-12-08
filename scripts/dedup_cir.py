# -*- coding: utf-8 -*-
"""dedup_cir.py —— 记录级去重 + 标注可检索维度

去重键：方名归一 + 药味集合指纹（忽略剂量/顺序/炮制前缀）
保留：字段最全的那条；其余标 variant_of，不删除（可追溯）

同时给每条记录打 searchable_by：该记录支持哪些检索维度
用法：python scripts/dedup_cir.py [--in path] [--out path]
"""
import argparse
import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PREP = ("炒", "炙", "生", "煅", "醋", "酒", "盐", "蜜", "制", "焦", "熟", "法", "清", "鲜")


def norm_name(n):
    n = re.sub(r"^(加味|加减|新制|自制)", "", (n or "").strip())
    return n


def herb_base(h):
    h = (h or "").strip()
    for p in PREP:
        if h.startswith(p) and len(h) > len(p) + 1:
            return h[len(p):]
    return h


def fingerprint(r):
    herbs = sorted({herb_base(c.get("herb_raw")) for c in r["body"]["composition"]
                    if c.get("herb_raw")})
    key = norm_name(r["body"]["formula_name"]) + "|" + ",".join(herbs)
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]


def richness(r):
    b = r["body"]
    return sum([
        bool(r["clinical"]["symptoms"]),
        bool(r["clinical"].get("disease_term")),
        bool(b.get("indications")),
        bool(b.get("usage")),
        bool(b.get("modification")),
        bool(r["expert"]),
        len(b.get("composition") or []) > 3,
    ])


def searchable_by(r):
    """该记录支持哪些检索维度"""
    dims = []
    b = r["body"]
    if r["clinical"]["symptoms"]:
        dims.append("symptom")
    if r["clinical"].get("disease_term"):
        dims.append("disease")
    if b.get("formula_name"):
        dims.append("formula")
    if any(c.get("herb_id") for c in b.get("composition") or []):
        dims.append("herb")
    if r["expert"]:
        dims.append("expert")
    return dims


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--in", dest="inp",
                    default=str(ROOT / "data" / "03_cir" / "formulas_linked.jsonl"))
    ap.add_argument("--out", dest="out",
                    default=str(ROOT / "data" / "03_cir" / "formulas_dedup.jsonl"))
    a = ap.parse_args()

    recs = [json.loads(l) for l in open(a.inp, encoding="utf-8")]
    groups = defaultdict(list)
    for r in recs:
        groups[fingerprint(r)].append(r)

    kept, dropped = [], []
    for fp, items in groups.items():
        items.sort(key=lambda r: (-richness(r), r["source"]["doc_id"]))
        keep = items[0]
        keep["dedup"] = {"fingerprint": fp, "variants": [
            {"doc_id": o["source"]["doc_id"], "record_id": o["record_id"]}
            for o in items[1:]
        ]}
        kept.append(keep)
        dropped.extend(items[1:])

    for r in kept:
        r["searchable_by"] = searchable_by(r)

    out_path = Path(a.out)
    with out_path.open("w", encoding="utf-8") as f:
        for r in kept:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
        for r in dropped:
            r["variant_of"] = "见 dedup.variants"
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    print(f"输入 {len(recs)} 条 → 主记录 {len(kept)}，变体 {len(dropped)}")
    print(f"  去重率 {len(dropped)/len(recs)*100:.1f}%")
    from collections import Counter
    dims = Counter()
    for r in kept:
        dims[tuple(sorted(r["searchable_by"]))] += 1
    print("  可检索维度组合：")
    for k, v in dims.most_common(8):
        print(f"    {'+'.join(k) or '(无)':40s} {v}")
    print(f"\n输出 -> {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
