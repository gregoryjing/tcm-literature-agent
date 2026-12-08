# -*- coding: utf-8 -*-
"""find_alias_gaps.py —— 从语料反查"用户可能说、但系统认不出"的说法

为什么不用手写：口语映射手写会漏，而且漏的地方恰好是"你没想到的说法"。
这里从**语料里真实出现过的表述**出发，找出未登录的短语，再给它们找最近的
规范词——候选不是结论，必须人工过一遍。

三个约束：
  1. **子串包含 ≠ 同义**（尿频 ⊂ 夜尿频多，但窄化了）。所以只输出候选，
     不自动写入，且要求"候选与规范词的公共子串 ≥ 2 字且不等于任一方"。
  2. 短语必须带"症状字"（痛/胀/闷/晕/汗/乏…），否则会把药名、方名混进来。
  3. 频次 ≥ 2 才报，单次出现多半是排版碎片。

产物：
  data/04_terms/alias_gap_candidates.jsonl   待审候选（含原文出处）
用法：python scripts/find_alias_gaps.py [--top 30]
"""
import argparse
import json
import re
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TERMS = ROOT / "data" / "04_terms" / "terms.jsonl"
FORM = ROOT / "data" / "03_cir" / "formulas_dedup.jsonl"
TECH = ROOT / "data" / "03_cir" / "techniques_linked.jsonl"
OUT = ROOT / "data" / "04_terms" / "alias_gap_candidates.jsonl"

# 症状字：不在这个集合里的短语一律不看（挡掉药名/方名/操作词）
SYM_CHARS = set("痛胀闷晕汗乏累差难干烦渴咳喘痰呕恶泻秘尿频急肿痒麻木颤抽痿痹"
                "寒热燥湿润痞满嘈酸嗳呃噫痿疲软疲")
# 明显不是症状的尾巴
BAD_TAIL = ("者", "法", "方", "汤", "丸", "散", "膏", "术", "剂", "穴", "部",
            "处", "等", "及", "或", "与", "之", "其", "此", "该")


def load_terms():
    terms = [json.loads(l) for l in TERMS.open(encoding="utf-8")]
    surf = set()
    canon_by_dom = {"disease": [], "symptom": []}
    for t in terms:
        if t["domain"] not in ("disease", "symptom", "tongue", "pulse"):
            continue
        for s in [t["canonical"]] + t["aliases"] + t["colloquial"]:
            if s:
                surf.add(s)
        if t["domain"] in canon_by_dom:
            canon_by_dom[t["domain"]].append((t["canonical"], t["term_id"]))
    return surf, canon_by_dom


def collect_texts():
    """只取"临床描述"字段：主治、适应证、举例。不取方名/组成区。"""
    out = []
    for line in FORM.open(encoding="utf-8"):
        r = json.loads(line)
        if r.get("variant_of"):
            continue
        b = r["body"]
        if b.get("indications"):
            out.append((r["record_id"], b["indications"]))
    for line in TECH.open(encoding="utf-8"):
        r = json.loads(line)
        b = r["body"]
        for k in ("indications", "intro"):
            if isinstance(b.get(k), str):
                out.append((r["record_id"], b[k]))
        for ex in b.get("examples") or []:
            out.append((r["record_id"], ex))
    return out


def best_match(phrase, pool):
    """找与 phrase 公共子串最长的规范词（≥2 字），返回 (canon, 公共串)"""
    best, best_sub = None, ""
    for canon, _tid in pool:
        if canon == phrase:
            continue
        # 最长公共子串（短语都短，直接暴力）
        sub = ""
        for i in range(len(phrase)):
            for j in range(i + 2, len(phrase) + 1):
                s = phrase[i:j]
                if s in canon and len(s) > len(sub):
                    sub = s
        if len(sub) > len(best_sub):
            best, best_sub = canon, sub
    return best, best_sub


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", type=int, default=30)
    a = ap.parse_args()

    surf, canon_by_dom = load_terms()
    texts = collect_texts()
    print(f"语料 {len(texts)} 段，术语表表面形式 {len(surf)}")

    cnt = Counter()
    where = {}
    for rid, txt in texts:
        t = re.sub(r"[\s\u3000]+", "", txt)
        t = re.sub(r"^\d{1,2}[.．、]", "", t)
        for p in re.split(r"[、，,；;。：:（）()]", t):
            p = p.strip()
            if not (2 <= len(p) <= 8):
                continue
            if p in surf:                    # 已登录，跳过
                continue
            if p.endswith(BAD_TAIL):
                continue
            if not (set(p) & SYM_CHARS):     # 没有症状字，多半不是症状
                continue
            if re.search(r"\d", p):
                continue
            cnt[p] += 1
            where.setdefault(p, rid)

    pool = canon_by_dom["symptom"] + canon_by_dom["disease"]
    rows = []
    for p, c in cnt.most_common():
        if c < 2:
            continue
        canon, sub = best_match(p, pool)
        if not canon or len(sub) < 2:
            continue
        rows.append({"phrase": p, "freq": c, "nearest": canon,
                     "shared": sub, "evidence": where[p],
                     "same_length": len(sub) == len(p)})

    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    print(f"\n未登录短语（频次≥2）{len(rows)} 条 → {OUT.relative_to(ROOT)}")
    print("按频次：")
    for r in rows[:a.top]:
        flag = "★整词命中" if r["same_length"] else " "
        print(f"  {r['freq']:>3}  {r['phrase']:8s} ≈ {r['nearest']:10s}"
              f" 公共「{r['shared']}」 {flag}")
    full = sum(1 for r in rows if r["same_length"])
    print(f"\n其中「短语整串出现在规范词里」{full} 条（更可能是同义或更具体）")


if __name__ == "__main__":
    main()
