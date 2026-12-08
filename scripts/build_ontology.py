# -*- coding: utf-8 -*-
"""build_ontology.py —— 从手册/术语/关系生成可版本化的本体注册表

手册是“拆解输入数据的规范”：它给出技术类目、操作字段与实体关系；
术语表给出实体域；relations_tech 给出关系类型。本脚本把它们收成
config/ontology.json，供上传抽取做最低限度校验（不是完整 LLM 本体）。

用法：python scripts/build_ontology.py
"""
import json
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TERMS = ROOT / "data" / "04_terms" / "terms.jsonl"
TECH = ROOT / "data" / "03_cir" / "techniques_linked.jsonl"
REL = ROOT / "data" / "03_cir" / "relations_tech.jsonl"
OUT = ROOT / "config" / "ontology.json"

REQUIRED = {
    "formula": ["body.formula_name", "evidence.original"],
    "technique": ["body.tech_name", "evidence.original"],
    "regimen": ["disease", "syndrome", "points"],
    "qa": ["body.question", "body.answer", "evidence.original"],
}


def _jsonl(p):
    if not p.exists():
        return []
    return [json.loads(line) for line in p.open(encoding="utf-8") if line.strip()]


def build():
    terms = _jsonl(TERMS)
    domains = Counter(t.get("domain") for t in terms if t.get("domain"))
    examples = {}
    for t in terms:
        d = t.get("domain")
        if d and len(examples.setdefault(d, [])) < 5:
            examples[d].append(t.get("canonical"))
    techs = _jsonl(TECH)
    cats = Counter((t.get("body") or {}).get("category") for t in techs
                   if (t.get("body") or {}).get("category"))
    rels = Counter(r.get("relation") or r.get("type") for r in _jsonl(REL))
    data = {
        "ontology_version": "ontology@2026-v1",
        "sources": {
            "spec": "中医医疗技术手册2026（规范层：技术类目/操作字段）",
            "terms": "data/04_terms/terms.jsonl（实体域）",
            "relations": "data/03_cir/relations_tech.jsonl（关系类型）",
        },
        "entities": {
            "domains": {k: {"count": v, "examples": examples.get(k, [])}
                        for k, v in sorted(domains.items())},
            "technique_categories": [{"name": k, "count": v}
                                     for k, v in cats.most_common()],
        },
        "relations": [{"type": k, "count": v}
                      for k, v in rels.most_common() if k],
        "record_types": {k: {"required": v} for k, v in REQUIRED.items()},
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(data, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    print(f"ontology -> {OUT}；实体域 {len(domains)}，关系 {len(rels)}，"
          f"技术类目 {len(cats)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(build())
