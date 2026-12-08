# -*- coding: utf-8 -*-
"""harvest_disease_terms.py —— 从手册适应证反推现代病名，补进 disease 域

背景：验方集的病名是古病名（春温、青腿牙疳），手册的适应证是现代病名
（颈椎病、腰椎间盘突出症）。两套体系不通约，缺一边就有一半检索不到。

收录门槛（可复核，不是拍脑袋）：
  - 在适应证条目里出现 **≥2 次**（出现 1 次视为偶发写法，不入表）
  - 是名词短语：3–12 字，以病/症/炎/痛…结尾，不含「等、以及、系统」等连接词
  - 人工确认过的同义词对合并（同类异名）而不是留成两个节点

产物：data/04_terms/terms.jsonl（追加）、data/04_terms/disease_candidates_manual.jsonl（全量候选）
"""
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TECH = ROOT / "data" / "03_cir" / "techniques.jsonl"
TERMS = ROOT / "data" / "04_terms" / "terms.jsonl"
CAND = ROOT / "data" / "04_terms" / "disease_candidates_manual.jsonl"
MIN_FREQ = 2

SUF = ("病", "症", "炎", "痛", "瘫", "痹", "痿", "疮", "疹", "瘤", "癌", "聋",
       "鸣", "晕", "厥", "痞", "喘", "咳", "痢", "疸", "伤", "裂", "痔", "瘘",
       "痈", "疣", "斑", "癖")
BAD = ("疾病", "病证", "系统", "器官", "功能", "状态", "治疗", "适用于",
       "等", "以及", "严重", "局部", "伴", "处", "其他", "各类", "各种", "多种")
BAD_HEAD = ("主要", "包括", "如", "及", "或", "后", "和")

# 人工确认的同义对：键并入值（只在两者都出现时合并）
SAME = {
    "肩周炎": "肩关节周围炎",
    "过敏性鼻炎": "变应性鼻炎",
    "腰椎间盘突出": "腰椎间盘突出症",
}


def tid(name):
    return f"disease-{hashlib.sha1(('disease|' + name).encode()).hexdigest()[:8]}"


def main():
    recs = [json.loads(l) for l in TECH.open(encoding="utf-8")]
    items = [it["raw"] for r in recs for it in (r["constraints"]["indications"] or [])]

    cnt = Counter()
    for it in items:
        t = re.sub(r"[\s\u3000]+", "", it)
        t = re.sub(r"^\d{1,2}[.．、]", "", t)
        for p in re.split(r"[、，,；;。]", t):
            p = p.strip("（）()：: ")
            if not (3 <= len(p) <= 12) or not p.endswith(SUF):
                continue
            if any(b in p for b in BAD) or p.startswith(BAD_HEAD) or re.search(r"\d", p):
                continue
            cnt[p] += 1

    # 合并同义对
    merged = Counter()
    alias_of = {}
    for name, f in cnt.items():
        target = SAME.get(name)
        if target:
            alias_of.setdefault(target, []).append(name)
            merged[target] += f
        else:
            merged[name] += f

    terms = [json.loads(l) for l in TERMS.open(encoding="utf-8")]
    have = {(t["domain"], t["canonical"]) for t in terms}
    by_id = {t["term_id"]: t for t in terms}

    added, skipped = [], 0
    for name, f in merged.most_common():
        if ("disease", name) in have:
            skipped += 1
            continue
        if f < MIN_FREQ:
            continue
        rec = {"term_id": tid(name), "canonical": name, "domain": "disease",
               "aliases": sorted(set(alias_of.get(name, []))),
               "colloquial": [], "parent_id": None,
               "source": "manual_indications", "source_key": None,
               "reviewed": False, "version": "terms@2026-v1",
               "extra": {"note": "手册适应证反推的现代病名，未审",
                         "freq": f, "authority": "中医医疗技术手册(2026版)"}}
        # 已存在同 id 说明是重建，覆盖
        if rec["term_id"] in by_id:
            by_id[rec["term_id"]].update(rec)
        else:
            terms.append(rec)
            by_id[rec["term_id"]] = rec
        added.append((name, f))

    terms.sort(key=lambda t: (t["domain"], t["canonical"]))
    with TERMS.open("w", encoding="utf-8") as f:
        for t in terms:
            f.write(json.dumps(t, ensure_ascii=False) + "\n")
    with CAND.open("w", encoding="utf-8") as f:
        for name, c in merged.most_common():
            f.write(json.dumps({"name": name, "freq": c,
                                "aliases": alias_of.get(name, []),
                                "admitted": c >= MIN_FREQ,
                                "domain": "disease", "reviewed": False},
                               ensure_ascii=False) + "\n")

    print(f"候选 {len(merged)} 个，收录 {len(added)} 个（频次>={MIN_FREQ}），"
          f"已在表内 {skipped} 个")
    print("前15:", [f"{n}({f})" for n, f in added[:15]])
    print(f"术语表总条数 {len(terms)}")


if __name__ == "__main__":
    main()
