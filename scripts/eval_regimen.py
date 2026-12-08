# -*- coding: utf-8 -*-
"""eval_regimen.py —— regimen 检索评测（不进门禁）

正例：期望 record_id 在 top-k；负例：期望零命中。
负例分三类：
  negative_spec  手册规范层内容（不应被 regimen 命中）
  negative_case  医案层内容（不应被 regimen 命中）
  negative_near  闭卷集已有的病问法（层内误配，不是跨层泄漏）

指标：any_hit@k / MRR / neg_pass。只记录基线，不进 gate。
用法：
    python scripts/eval_regimen.py -k 3
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import search_regimen as R  # noqa: E402

SET = ROOT / "eval" / "regimen_queries.jsonl"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("-k", type=int, default=3)
    a = ap.parse_args()

    items = [json.loads(l) for l in SET.open(encoding="utf-8")]
    pos = [x for x in items if x["kind"].startswith("regimen_")]
    neg = [x for x in items if x["kind"].startswith("negative_")]

    print(f"评测集：正例 {len(pos)} / 负例 {len(neg)}，k={a.k}")
    print("\n== 正例 ==")
    hit = 0
    rr = 0.0
    for x in pos:
        hits = R.search(x["query"], a.k)
        ids = [h["record"]["record_id"] for h in hits]
        rank = ids.index(x["expect_record_id"]) + 1 if x["expect_record_id"] in ids else 0
        hit += 1 if rank else 0
        rr += 1.0 / rank if rank else 0.0
        state = "HIT" if rank else "MISS"
        print(f"  {x['id']} {state} rank={rank} expect={x['expect_record_id']} "
              f"top{min(a.k, len(ids))}={','.join(ids) or '-'}")
        print(f"       q={x['query']!r}")

    print("\n== 负例 ==")
    neg_ok = 0
    for x in neg:
        hits = R.search(x["query"], a.k)
        ok = not hits
        neg_ok += 1 if ok else 0
        print(f"  {x['id']} {'PASS' if ok else 'FAIL'} [{x['kind']}] q={x['query']!r}"
              f" hits={','.join(h['record']['record_id'] for h in hits) or '-'}")

    any_hit = hit / len(pos) if pos else 0.0
    mrr = rr / len(pos) if pos else 0.0
    neg_pass = neg_ok / len(neg) if neg else 0.0
    print("\n== 汇总 ==")
    print(f"  any_hit@{a.k} = {any_hit:.3f}   MRR = {mrr:.3f}   "
          f"neg_pass = {neg_ok}/{len(neg)} = {neg_pass:.3f}")
    ok = hit == len(pos) and neg_ok == len(neg)
    print("  结果：全部通过" if ok else "  结果：有未命中或误命中，先诊断再停")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
