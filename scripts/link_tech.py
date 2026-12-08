# -*- coding: utf-8 -*-
"""link_tech.py —— 手册技术记录的实体链接

输入：data/03_cir/techniques.jsonl + data/04_terms/terms.jsonl
输出：data/03_cir/techniques_linked.jsonl
      data/03_cir/relations_tech.jsonl
      data/04_terms/disease_candidates_manual.jsonl（未登录病名候选，供人工裁决）

链接三件事：
1. 适应证 → disease / symptom 实体（长词优先，避免「腰痛」被拆成「腰」+「痛」）
2. 禁忌/注意 → 穴位实体（「合谷、三阴交不宜针刺」）+ 禁忌主体（孕妇/小儿/皮肤破损）
3. 操作步骤 → 穴位实体（USES_POINT），供「某个穴能治什么」反查

**不做的事**：不给技术编适应证。原文没写就是不写，宁可空着。
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CIR = ROOT / "data" / "03_cir" / "techniques.jsonl"
TERMS = ROOT / "data" / "04_terms" / "terms.jsonl"
OUT = ROOT / "data" / "03_cir" / "techniques_linked.jsonl"
REL = ROOT / "data" / "03_cir" / "relations_tech.jsonl"
CAND = ROOT / "data" / "04_terms" / "disease_candidates_manual.jsonl"

# 禁忌主体：这些是「谁不能用」，不是病名。医疗安全闸门要用，单独一类。
SUBJECTS = {
    "孕妇": ["孕妇", "妊娠", "怀孕", "妊娠期"],
    "小儿": ["小儿", "婴幼儿", "婴儿", "儿童"],
    "年老体弱者": ["年老体弱", "体质虚弱", "年老", "体虚"],
    "皮肤破损": ["皮肤破损", "皮肤溃疡", "皮肤感染", "皮肤有感染", "破溃", "皮损"],
    "出血倾向": ["出血倾向", "凝血功能", "出血性疾病", "血友病"],
    "精神异常": ["精神异常", "不能配合", "不配合", "意识障碍", "躁动"],
    "肿瘤局部": ["恶性肿瘤", "癌性", "肿瘤"],
    "发热": ["发热", "高热", "急性感染"],
    "醉酒": ["醉酒", "酒后", "过饥", "过饱", "疲劳"],
}


def load_terms():
    terms = [json.loads(l) for l in TERMS.open(encoding="utf-8")]
    surface = {}          # surface -> (term_id, canonical, domain)
    for t in terms:
        d = t["domain"]
        if d not in ("disease", "symptom", "point", "syndrome", "tongue", "pulse"):
            continue
        for s in [t["canonical"]] + t.get("aliases", []) + t.get("colloquial", []):
            s = (s or "").strip()
            if len(s) < 2:
                continue
            # 同形不同域时，病名优先（「腰痛」既是病也是症，按病处理）
            old = surface.get(s)
            if old is None or (d == "disease" and old[2] != "disease"):
                surface[s] = (t["term_id"], t["canonical"], d)
    order = sorted(surface, key=len, reverse=True)
    return terms, surface, order


def link_text(text, surface, order, domains=("disease", "symptom")):
    """长词优先扫描，命中的片段从缓冲里抹掉，避免重复与子串误配"""
    if not text:
        return []
    buf = re.sub(r"[\s\u3000]+", "", text)
    hits = []
    for s in order:
        if not s or s not in buf:
            continue
        tid, canon, dom = surface[s]
        if dom not in domains:
            continue
        hits.append((tid, canon, dom, s))
        buf = buf.replace(s, "\u0000")
    return hits


def link_points(text, surface, order):
    """穴位只在明确语境下认：带「穴」字，或出现在穴位列表里（顿号/逗号并列）"""
    if not text:
        return []
    hits = []
    for s in order:
        tid, canon, dom = surface.get(s, (None, None, None))
        if dom != "point":
            continue
        if re.search(rf"{re.escape(s)}穴", text):
            hits.append((tid, canon, s + "穴"))
    # 并列列表里的裸穴名：「合谷、三阴交、至阴等腧穴」
    # 注意：「等」也会被贪婪吃进来，切完要剥掉尾巴（至阴等腧 → 至阴）
    for m in re.finditer(r"([\u4e00-\u9fff、，,和及]{4,40}?)(?:等)?(?:腧穴|穴位|穴)", text):
        seg = m.group(1)
        for part in re.split(r"[、，,和及]", seg):
            k = re.sub(r"^.*的", "", part.strip())
            k = re.sub(r"等.*$", "", k).strip()
            if len(k) < 2:
                continue
            tid, canon, dom = surface.get(k, (None, None, None))
            if dom == "point":
                hits.append((tid, canon, k))
    seen, out = set(), []
    for h in hits:
        if h[0] in seen:
            continue
        seen.add(h[0])
        out.append(h)
    return out


def link_subjects(text):
    out = []
    for label, kws in SUBJECTS.items():
        if any(k in text for k in kws):
            out.append(label)
    return out


def main():
    terms, surface, order = load_terms()
    recs = [json.loads(l) for l in CIR.open(encoding="utf-8")]

    rels = []
    unlinked = {}
    stat = {"indications_items": 0, "linked_items": 0, "records_with_disease": 0,
            "records_with_symptom": 0, "point_hits": 0, "subject_hits": 0}

    for r in recs:
        b = r["body"]
        tech = b["tech_name"]
        rid = r["record_id"]

        diseases, symptoms = [], []
        ind_items = r["constraints"]["indications"] or []
        for it in ind_items:
            raw = it["raw"]
            stat["indications_items"] += 1
            hits = link_text(raw, surface, order)
            linked = False
            for tid, canon, dom, surface_form in hits:
                if dom == "disease":
                    if tid not in diseases:
                        diseases.append(tid)
                    rels.append({"from": rid, "relation": "INDICATED_FOR", "to": tid,
                                 "to_domain": "disease", "surface": surface_form,
                                 "evidence": raw[:80]})
                else:
                    if tid not in symptoms:
                        symptoms.append(tid)
                    rels.append({"from": rid, "relation": "INDICATED_FOR", "to": tid,
                                 "to_domain": "symptom", "surface": surface_form,
                                 "evidence": raw[:80]})
                linked = True
            if linked:
                stat["linked_items"] += 1
            else:
                # 未登录：记候选，不猜
                key = raw[:16]
                unlinked[key] = unlinked.get(key, 0) + 1

        # 临床应用举例：医案里点名的病名/症状也要链。
        # 早期只链适应证，导致「心绞痛」「原发性痛经」这类只出现在举例里的病名
        # 永远检索不到（术语表补了词也白补）。
        for ex in b.get("examples") or []:
            for tid, canon, dom, surface_form in link_text(ex, surface, order):
                target = diseases if dom == "disease" else symptoms
                if tid in target:
                    continue
                target.append(tid)
                rels.append({"from": rid, "relation": "INDICATED_FOR", "to": tid,
                             "to_domain": dom, "surface": surface_form,
                             "evidence": ex[:80], "from_section": "examples"})

        # 禁忌 / 注意：穴位 + 禁忌主体
        points_bad, subjects = [], []
        for field in ("contraindications", "cautions"):
            for c in r["constraints"].get(field, []):
                raw = c["raw"]
                for tid, canon, sf in link_points(raw, surface, order):
                    if tid not in points_bad:
                        points_bad.append(tid)
                        rels.append({"from": rid, "relation": "CONTRAINDICATED_FOR",
                                     "to": tid, "to_domain": "point",
                                     "surface": sf, "evidence": raw[:80]})
                    stat["point_hits"] += 1
                for subj in link_subjects(raw):
                    if subj not in subjects:
                        subjects.append(subj)
                        stat["subject_hits"] += 1
                    c.setdefault("subjects", [])
                    if subj not in c["subjects"]:
                        c["subjects"].append(subj)

        # 步骤里的穴位：反向查「这个穴能做什么技术」
        used_points = []
        for s in b["steps"]:
            txt = f"{s.get('action','')}{s.get('detail','')}"
            for tid, canon, sf in link_points(txt, surface, order):
                if tid not in used_points:
                    used_points.append(tid)
                    rels.append({"from": rid, "relation": "USES_POINT", "to": tid,
                                 "to_domain": "point", "surface": sf, "evidence": ""})

        r["clinical"]["disease"] = diseases
        r["clinical"]["symptoms"] = symptoms
        r["clinical"]["points"] = used_points
        r["clinical"]["contra_points"] = points_bad
        r["clinical"]["contra_subjects"] = subjects
        r["clinical"]["searchable_by"] = [
            k for k, v in (("disease", diseases), ("symptom", symptoms),
                           ("point", used_points), ("category", [b["category"]]))
            if v
        ]

        if diseases:
            stat["records_with_disease"] += 1
        if symptoms:
            stat["records_with_symptom"] += 1

    with OUT.open("w", encoding="utf-8") as f:
        for r in recs:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    with REL.open("w", encoding="utf-8") as f:
        for x in rels:
            f.write(json.dumps(x, ensure_ascii=False) + "\n")
    with CAND.open("w", encoding="utf-8") as f:
        for k, v in sorted(unlinked.items(), key=lambda x: -x[1]):
            f.write(json.dumps({"raw_prefix": k, "freq": v, "domain": "disease",
                                "source": "manual_indications", "reviewed": False},
                               ensure_ascii=False) + "\n")

    n = len(recs)
    print(f"技术 {n} 项，关系边 {len(rels)} 条")
    print(f"  有适应证条目   {stat['indications_items']}")
    print(f"  条目链接成功   {stat['linked_items']} "
          f"({stat['linked_items']/max(1,stat['indications_items'])*100:.1f}%)")
    print(f"  有 disease     {stat['records_with_disease']}/{n}")
    print(f"  有 symptom     {stat['records_with_symptom']}/{n}")
    print(f"  穴位命中(禁忌) {stat['point_hits']}，禁忌主体命中 {stat['subject_hits']}")
    print(f"  未登录片段     {len(unlinked)}（已写候选表，不自动入表）")
    from collections import Counter
    c = Counter(x["relation"] for x in rels)
    print("  关系分布:", dict(c))
    print("\n未登录高频 top12:")
    for k, v in sorted(unlinked.items(), key=lambda x: -x[1])[:12]:
        print(f"    {v:>3}  {k}")


if __name__ == "__main__":
    main()
