# -*- coding: utf-8 -*-
"""build_eval_set.py —— 从 CIR 反向生成闭卷评测集（v2：存概念，不存答案）

**为什么改成存概念**：
第一版把"正确答案集合"（may）在生成时固化下来。结果数据一涨（把「临床应用
举例」也纳入链接），新链上的记录不在旧 may 里，答对了反而被判错——门槛报了
9 项退步，其实检索是变好的。

现在只存**问句 + 它对应的概念 term_id**，答案集合在评测时按当前数据现算。
数据增长不会让用例失效；数据退化由 `data_metrics` 单独兜。

**闭卷的含义不变**：问句由记录生成，答案是"能不能把含该概念的记录检回来"。
它证明"检索没坏"，不证明"答得对"。

用法：python scripts/build_eval_set.py     → eval/closed_book.jsonl
"""
import json
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

TECH = ROOT / "data" / "03_cir" / "techniques_linked.jsonl"
FORM = ROOT / "data" / "03_cir" / "formulas_dedup.jsonl"
TERMS = ROOT / "data" / "04_terms" / "terms.jsonl"
OUT = ROOT / "eval" / "closed_book.jsonl"

SEED = 42
N_NAME, N_NAME_MULTI, N_SYMPTOM = 70, 10, 40
N_DISEASE, N_POINT, N_NEG, N_COLLOQ = 50, 20, 20, 15

DISEASE_TPL = ["{d}能做什么技术", "{d}怎么治", "{d}适合哪些外治法", "得了{d}做什么治疗"]
POINT_TPL = ["{p}能做什么", "{p}主治什么", "扎{p}治什么病"]
SYM_TPL = ["{s}用什么方", "{s}吃什么药好", "老是{s}怎么办"]
NAME_TPL = ["{n}治什么", "{n}的组成是什么", "{n}是什么方"]

NEG_TOPICS = ["阑尾炎", "胆结石", "急性胰腺炎", "胃穿孔", "心梗急救",
              "骨折内固定", "血液透析", "化疗方案", "疫苗接種", "近视手术",
              "拔牙", "剖宫产", "器官移植", "放疗剂量", "输血反应",
              "胰岛素用量", "抗生素选择", "血压计使用", "体温计消毒", "核酸检测"]


def _index(records, field):
    out = {}
    for r in records:
        for tid in r["clinical"].get(field) or []:
            out.setdefault(tid, []).append(r["record_id"])
    return out


def main():
    rnd = random.Random(SEED)
    form = [json.loads(l) for l in FORM.open(encoding="utf-8")]
    form = [r for r in form if not r.get("variant_of")]
    tech = [json.loads(l) for l in TECH.open(encoding="utf-8")]
    terms = [json.loads(l) for l in TERMS.open(encoding="utf-8")]
    by_id = {t["term_id"]: t for t in terms}

    items = []

    def add(**kw):
        kw["id"] = f"E{len(items)+1:03d}"
        items.append(kw)

    # ① 按方名问：只取唯一名，must 才有意义
    by_name = {}
    for r in form:
        n = (r["body"].get("formula_name") or "").strip()
        if n and len(n) <= 12:
            by_name.setdefault(n, []).append(r["record_id"])
    uniq = sorted(n for n, rids in by_name.items() if len(rids) == 1)
    for n in rnd.sample(uniq, min(N_NAME, len(uniq))):
        add(kind="formula_name", query=rnd.choice(NAME_TPL).format(n=n),
            must=[by_name[n][0]])

    # ①b 同名异方：任何版本都对
    multi = sorted(n for n, rids in by_name.items() if len(rids) > 1)
    rnd.shuffle(multi)
    for n in multi[:N_NAME_MULTI]:
        add(kind="formula_name_multi", query=rnd.choice(NAME_TPL).format(n=n),
            name=n)

    # ② 按症状问方：存概念
    withsym = [r for r in form if r["clinical"].get("symptoms")]
    for r in rnd.sample(withsym, min(N_SYMPTOM, len(withsym))):
        surfaces = r["clinical"].get("symptom_surfaces") or []
        if not surfaces:
            continue
        add(kind="formula_symptom",
            query=rnd.choice(SYM_TPL).format(s=surfaces[0]),
            concepts=r["clinical"]["symptoms"][:3], seed=r["record_id"])

    # ③ 按病名问技术
    pairs = sorted(((d, sorted(rids)) for d, rids in _index(tech, "disease").items()))
    rnd.shuffle(pairs)
    for d, rids in pairs[:N_DISEASE]:
        add(kind="tech_disease",
            query=rnd.choice(DISEASE_TPL).format(d=by_id[d]["canonical"]),
            concepts=[d], seed=rids[0])

    # ④ 按穴位问技术
    pairs = sorted(((p, sorted(rids)) for p, rids in _index(tech, "points").items()))
    rnd.shuffle(pairs)
    for p, rids in pairs[:N_POINT]:
        add(kind="tech_point",
            query=rnd.choice(POINT_TPL).format(p=by_id[p]["canonical"]),
            concepts=[p], seed=rids[0])

    # ⑤ 口语变体：用患者说法问同一个概念
    tech_dis = _index(tech, "disease")
    form_sym = _index(form, "symptoms")
    coll = sorted((t["term_id"] for t in terms
                   if t["domain"] in ("disease", "symptom")
                   and (t.get("colloquial") or t.get("aliases"))))
    rnd.shuffle(coll)
    added = 0
    for tid in coll:
        if added >= N_COLLOQ:
            break
        t = by_id[tid]
        v = (t["colloquial"] or t["aliases"])[0]
        if not v or v == t["canonical"] or len(v) < 2:
            continue
        if tid in tech_dis:
            kind = "tech_disease_colloquial"
        elif tid in form_sym:
            kind = "formula_symptom_colloquial"
        else:
            continue
        add(kind=kind, query=v, concepts=[tid], seed=None)
        added += 1

    # ⑥ 负例：问库里没有的
    for q in NEG_TOPICS[:N_NEG]:
        add(kind="negative", query=q, expect_empty=True)

    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("w", encoding="utf-8") as f:
        for it in items:
            f.write(json.dumps(it, ensure_ascii=False) + "\n")

    from collections import Counter
    print(f"生成 {len(items)} 条 → {OUT.relative_to(ROOT)}")
    for k, v in Counter(i["kind"] for i in items).most_common():
        print(f"  {k:26s} {v}")


if __name__ == "__main__":
    main()
