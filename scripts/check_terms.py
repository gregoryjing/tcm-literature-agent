# -*- coding: utf-8 -*-
"""check_terms.py —— 术语表自检 + 真实场景探针

自检：重复、别名冲突、悬空 parent、可疑条目
探针：用真实口语/标准名/代码打术语表，看归一路径是否断
"""
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TERMS = ROOT / "data" / "04_terms" / "terms.jsonl"


def load():
    return [json.loads(l) for l in TERMS.open(encoding="utf-8")]


def build_index(terms):
    """返回 (canon_index, alias_index, colloquial_index)，键均带 domain"""
    canon, alias, coll = {}, defaultdict(set), defaultdict(set)
    for t in terms:
        d = t["domain"]
        canon[(d, t["canonical"])] = t
        for a in t["aliases"]:
            alias[(d, a)].add(t["term_id"])
        for c in t["colloquial"]:
            coll[(d, c)].add(t["term_id"])
    return canon, alias, coll


def self_check(terms):
    print("=" * 60)
    print("一、自检")
    print("=" * 60)
    problems = []

    # 1 重复 canonical
    dup = [k for k, v in Counter((t["domain"], t["canonical"]) for t in terms).items() if v > 1]
    print(f"1. 同域重复标准名：{len(dup)}  {dup[:5]}")
    if dup:
        problems.append(("dup_canonical", dup))

    # 2 term_id 冲突
    tid = Counter(t["term_id"] for t in terms)
    dupid = [k for k, v in tid.items() if v > 1]
    print(f"2. term_id 冲突：{len(dupid)}  {dupid[:5]}")

    # 3 别名冲突（同一别名指向多个实体，同域）
    canon, alias, coll = build_index(terms)
    amb = {k: v for k, v in alias.items() if len(v) > 1}
    print(f"3. 别名多指向（歧义）：{len(amb)}")
    for k, v in list(amb.items())[:5]:
        names = [t["canonical"] for t in terms if t["term_id"] in v]
        print(f"     「{k[1]}」→ {names}")

    # 4 口语冲突
    ambc = {k: v for k, v in coll.items() if len(v) > 1}
    print(f"4. 口语多指向：{len(ambc)}  {list(ambc)[:3]}")

    # 5 悬空 parent
    ids = {t["term_id"] for t in terms}
    dangling = [t for t in terms if t["parent_id"] and t["parent_id"] not in ids]
    print(f"5. 悬空 parent_id：{len(dangling)}")

    # 6 别名自指 / 空
    selfref = [t for t in terms if t["canonical"] in t["aliases"]]
    empt = [t for t in terms if not t["canonical"].strip()]
    print(f"6. 别名含自身：{len(selfref)}（如 {[t['canonical'] for t in selfref][:3]}）")
    print(f"   空标准名：{len(empt)}")

    # 7 可疑症状（带标点/过长/单字）
    sym = [t for t in terms if t["domain"] == "symptom"]
    weird = [t["canonical"] for t in sym
             if len(t["canonical"]) < 2 or len(t["canonical"]) > 10
             or re.search(r"[，,、；;：:（）()]", t["canonical"])]
    print(f"7. 可疑症状名：{len(weird)}  {weird[:8]}")

    # 8 未审比例
    unrev = sum(1 for t in terms if not t["reviewed"])
    print(f"8. 未审条目：{unrev}/{len(terms)} = {unrev/len(terms)*100:.0f}%")
    return canon, alias, coll


def probe(canon, alias, coll):
    print()
    print("=" * 60)
    print("二、真实场景探针")
    print("=" * 60)

    def resolve(text, domain="symptom"):
        """模拟归一：canonical → 别名 → 口语"""
        if (domain, text) in canon:
            return f"命中标准名「{text}」", canon[(domain, text)]["term_id"]
        if (domain, text) in alias:
            ids = alias[(domain, text)]
            return f"别名命中 {len(ids)} 个", list(ids)[0]
        if (domain, text) in coll:
            ids = coll[(domain, text)]
            return f"口语命中 {len(ids)} 个", list(ids)[0]
        return "❌ 未命中", None

    cases = [
        ("symptom", "心慌"), ("symptom", "心里发慌"), ("symptom", "睡不着"),
        ("symptom", "没力气"), ("symptom", "气短"), ("symptom", "头晕"),
        ("symptom", "口干苦"), ("symptom", "动一下就喘"),
        ("symptom", "怕冷"), ("symptom", "手脚冰凉"),
        ("herb", "生地"), ("herb", "黄芪"), ("herb", "甘草"), ("herb", "丹皮"),
        ("point", "足三里"), ("point", "ST-36"), ("point", "合谷"),
        ("syndrome", "脾气虚证"), ("syndrome", "心气虚弱"),
        ("pulse", "浮脉"), ("tongue", "淡红舌薄白苔"),
    ]
    ok = 0
    for d, q in cases:
        msg, _ = resolve(q, d)
        hit = not msg.startswith("❌")
        mark = "✓" if hit else "✗"
        if hit:
            ok += 1
        print(f"  {mark} [{d:8s}] {q:12s} {msg}")
    print(f"\n  探针命中 {ok}/{len(cases)}")

    # 七、口语表无目标的 72 条是什么
    print()
    print("=" * 60)
    print("三、口语映射无目标的标准词（口语表有、术语表没有）")
    print("=" * 60)
    p = ROOT / "data" / "04_terms" / "colloquial_map.jsonl"
    canon_names = {(t["domain"], t["canonical"]) for t in
                   [json.loads(l) for l in TERMS.open(encoding="utf-8")]}
    alias_names = set()
    for t in [json.loads(l) for l in TERMS.open(encoding="utf-8")]:
        for a in t["aliases"]:
            alias_names.add(("symptom", a))
    missing = []
    for line in p.open(encoding="utf-8"):
        r = json.loads(line)
        std = r["standard"]
        if ("symptom", std) not in canon_names and ("symptom", std) not in alias_names:
            missing.append(std)
    c = Counter(missing)
    print(f"  涉及 {len(c)} 个标准词，共 {len(missing)} 条映射落空")
    print("  Top:", [f"{k}({v})" for k, v in c.most_common(15)])


def main():
    terms = load()
    print(f"术语表 {len(terms)} 条\n")
    canon, alias, coll = self_check(terms)
    probe(canon, alias, coll)


if __name__ == "__main__":
    main()
