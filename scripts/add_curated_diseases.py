# -*- coding: utf-8 -*-
"""add_curated_diseases.py —— 人工确认过的现代病名（幂等）

背景：`harvest_disease_terms.py` 只从**适应证**里反推，语料里出现在
「临床应用举例」「主治」里的病名会漏（如心绞痛、原发性痛经）。

这里只收**人工逐条确认过**的，不自动扩展——自动扩展在这批数据上噪声率
超过一半（见 `alias_gap_candidates.jsonl`：19 条「像病名」的候选里只有 8 条
真是病名，其余是「心烦胁痛」「或全头痛」这类描述碎片）。

规则：
  - 若表中已存在更短的规范名（如「痛经」「遗尿」），新词挂 `parent_id`
  - **不设 alias**：原发性痛经 ≠ 痛经，是子类，用父子关系表达
  - reviewed=false：待中医专业人士确认

用法：python scripts/add_curated_diseases.py
"""
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TERMS = ROOT / "data" / "04_terms" / "terms.jsonl"

CURATED = [
    # (规范名, 依据/出处, 备注)
    ("心绞痛", "中医医疗技术手册适应证与举例", "冠心病心绞痛，外治与方药均常见"),
    ("原发性痛经", "中医医疗技术手册适应证", "痛经的子类，与继发性痛经区分"),
    ("慢性疲劳综合征", "中医医疗技术手册适应证", "常与「虚劳」「郁证」交叉"),
    ("糖尿病足", "中医医疗技术手册适应证", "消渴变证，外科/外治常见"),
    ("急慢性支气管炎", "中医医疗技术手册适应证", "咳嗽/喘证范畴"),
    ("喘息性支气管炎", "中医医疗技术手册适应证", "哮病范畴"),
    ("小儿肠麻痹", "中医医疗技术手册适应证", "儿科急症"),
    ("小儿遗尿", "中医医疗技术手册适应证", "遗尿的儿科限定说法"),
]


def tid(name):
    return "disease-" + hashlib.sha1(("disease|" + name).encode()).hexdigest()[:8]


def main():
    terms = [json.loads(l) for l in TERMS.open(encoding="utf-8")]
    have = {(t["domain"], t["canonical"]): t for t in terms}
    by_id = {t["term_id"]: t for t in terms}
    added, skipped = [], []

    for name, basis, note in CURATED:
        # 找更短的父概念：去掉前缀后仍是已知病名
        # 注意 range 上界是 len-1：name[cut:] 用 0 基切片，
        # 写 len-2 会漏掉「原发性痛经 → 痛经」这种最贴切的一刀
        parent = None
        for cut in range(2, len(name) - 1):
            tail = name[cut:]
            if ("disease", tail) in have:
                parent = have[("disease", tail)]["term_id"]
                break
        if ("disease", name) in have:
            # 已存在也要修 parent，否则重跑不会补
            t = have[("disease", name)]
            if parent and t.get("parent_id") != parent:
                t["parent_id"] = parent
            skipped.append(name)
            continue
        rec = {"term_id": tid(name), "canonical": name, "domain": "disease",
               "aliases": [], "colloquial": [], "parent_id": parent,
               "source": "curated_manual", "source_key": None,
               "reviewed": False, "version": "terms@2026-v1",
               "extra": {"basis": basis, "note": note,
                         "why_manual": "适应证反推漏收，已人工确认"}}
        if rec["term_id"] in by_id:
            by_id[rec["term_id"]].update(rec)
        else:
            terms.append(rec)
            by_id[rec["term_id"]] = rec
        added.append((name, parent))

    with TERMS.open("w", encoding="utf-8") as f:
        for t in sorted(terms, key=lambda x: (x["domain"], x["canonical"])):
            f.write(json.dumps(t, ensure_ascii=False) + "\n")

    print(f"新增 {len(added)} 条，已在表内 {len(skipped)} 条；术语表 {len(terms)} 条")
    for name, parent in added:
        p = by_id[parent]["canonical"] if parent else "—"
        print(f"  {name:14s} 父概念={p}")


if __name__ == "__main__":
    main()
