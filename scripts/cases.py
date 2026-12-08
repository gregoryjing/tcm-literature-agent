# -*- coding: utf-8 -*-
"""cases.py —— case 类型落地（6.2），但**不进检索**

为什么单独一份文件、不塞进 FILES：
  医案是"经验层"，不是"断言层"。一旦进检索，闭卷基线立刻变动，
  前面的 any_hit/MRR 全要重定——而 case 记录只有 17 条，
  换来的召回提升近乎为零，风险却是全局的。
  所以：单独 cases.jsonl，检索不加载，先用 `--show` 与后续 5.10 归档消费。

结构（与 6.2 一致）：
  case_id     内容派生（doc + 源记录 + 序号），与入库顺序无关
  source      四元组（docx 无页码，用段号）
  entities    病名/症状（继承自源方剂，不另抽）
  body.text   医案原文（逐字，来自 formula.body.case_refs）
  body.treatments[].ref_id  只存引用，不复制方剂内容
  evidence.original  与 body.text 同源，便于闸门 2 回查

用法：
    python scripts/cases.py --build
    python scripts/cases.py --show [N]
"""
import argparse
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FORMULAS = ROOT / "data" / "03_cir" / "formulas_dedup.jsonl"
CASES = ROOT / "data" / "03_cir" / "cases.jsonl"


def case_id(doc_id, record_id, idx):
    h = hashlib.sha1(f"{doc_id}|{record_id}|{idx}".encode("utf-8")).hexdigest()[:8]
    return f"case-{h}"


def build():
    rows = [json.loads(l) for l in FORMULAS.open(encoding="utf-8") if l.strip()]
    out, seen = [], set()
    for r in rows:
        if r.get("variant_of"):
            continue
        refs = (r.get("body") or {}).get("case_refs") or []
        for i, ref in enumerate(refs):
            text = (ref.get("text") or "").strip()
            if not text:
                continue
            cid = case_id(r["source"]["doc_id"], r["record_id"], i)
            if cid in seen:
                continue
            seen.add(cid)
            c = r.get("clinical") or {}
            out.append({
                "case_id": cid,
                "record_type": "case",
                "source": dict(r.get("source") or {}),
                "provenance": {"extractor": "rule", "confidence": 0.9,
                               "human_decision": None},
                "expert": r.get("expert"),
                "entities": {"disease": c.get("disease") or [],
                             "symptoms": c.get("symptoms") or []},
                "body": {
                    "label": ref.get("label") or "典型病例",
                    "text": text,
                    # 只存引用：医案与方剂是"用了哪个方"的关系，不复制方剂内容
                    "treatments": [{"ref_id": r["record_id"], "role": "主方"}],
                    "outcome": None,
                },
                "evidence": {"original": text},
                "missing_reasons": {},
            })
    tmp = CASES.with_suffix(".jsonl.tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        for c in out:
            fh.write(json.dumps(c, ensure_ascii=False) + "\n")
    tmp.replace(CASES)
    print(f"cases.jsonl: {len(out)} 条（来自 {len({c['source']['doc_id'] for c in out})} 份文档）")
    return 0


def load():
    if not CASES.exists():
        return []
    return [json.loads(l) for l in CASES.open(encoding="utf-8") if l.strip()]


_INDEX = None


def index_by_treatment():
    """{record_id: [case, ...]}，进程内缓存一次。

    展示层每条记录都要查，逐次读文件会把 17 行的小文件读成热点。
    """
    global _INDEX
    if _INDEX is None:
        idx = {}
        for c in load():
            for t in c["body"]["treatments"]:
                idx.setdefault(t["ref_id"], []).append(c)
        _INDEX = idx
    return _INDEX


def by_treatment(record_id):
    """给某个方剂找它名下的医案（后续 5.10 归档与展示用）"""
    return index_by_treatment().get(record_id, [])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--build", action="store_true")
    ap.add_argument("--show", nargs="?", const=5, type=int)
    a = ap.parse_args()
    if a.build:
        return build()
    rows = load()
    if not rows:
        print("cases.jsonl 不存在，先跑 --build")
        return 1
    print(f"共 {len(rows)} 条医案；按文档分布：")
    for k, v in Counter(c["source"]["doc_id"] for c in rows).most_common():
        print(f"  {v:3d}  {k}")
    if a.show:
        print()
        for c in rows[:a.show]:
            print(f"[{c['case_id']}] {c['source']['doc_id']} 第{c['source'].get('para')}段 "
                  f"| 主方 {c['body']['treatments'][0]['ref_id']}")
            print("   " + c["body"]["text"][:100].replace("\n", " ") + "…")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
