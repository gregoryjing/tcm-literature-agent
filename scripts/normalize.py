# -*- coding: utf-8 -*-
"""normalize.py —— 查询归一化（可复用模块 + 自测 CLI）

规则（按顺序）：
  1) 长词优先匹配，命中后遮蔽
  2) 多指向：一个口语说法可指向多个标准词（如「怕冷」→ 恶寒 / 畏寒肢冷），全部输出
  3) 复合展开：命中的 surface 若可拆成两个已知 surface，同时输出整体与拆分
     —— 解决「失眠多梦」与「失眠」「多梦」互斥、「气短乏力」被整体吃掉的问题
  4) 输出 term_id 集合（并集），检索时命中任一即算

用法：python scripts/normalize.py "心慌气短" "失眠多梦"
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TERMS = ROOT / "data" / "04_terms" / "terms.jsonl"
DEFAULT_DOMAINS = ("disease", "symptom", "tongue", "pulse", "syndrome")
# 穴位不默认纳入：太阳/头维/中脘这类词在口语里会误触发（"太阳晒得慌"），
# 穴位查询由独立的 point 通道处理。


def build(domains=DEFAULT_DOMAINS, terms_path=TERMS):
    terms = [json.loads(l) for l in terms_path.open(encoding="utf-8")]
    surface, by_id = {}, {}
    for t in terms:
        if t["domain"] not in domains:
            continue
        by_id[t["term_id"]] = t
        for s in [t["canonical"]] + t["aliases"] + t["colloquial"]:
            s = (s or "").strip()
            if len(s) < 2:
                continue
            bucket = surface.setdefault(s, [])
            if t["term_id"] not in bucket:
                bucket.append(t["term_id"])
    order = sorted(surface, key=len, reverse=True)
    return surface, order, by_id


def split_pair(s, surface):
    """把 s 拆成两个已知 surface；拆不出返回 None"""
    for i in range(2, len(s) - 1):
        a, b = s[:i], s[i:]
        if len(a) >= 2 and len(b) >= 2 and a in surface and b in surface:
            return a, b
    return None


def normalize(text, surface=None, order=None, by_id=None, expand=True):
    if surface is None:
        surface, order, by_id = build()
    buf = text or ""
    out, trace = [], []
    for s in order:
        if s and s in buf:
            for tid in surface[s]:
                out.append(tid)
                trace.append(("整体", s, tid))
            if expand:
                pair = split_pair(s, surface)
                if pair:
                    for part in pair:
                        for pt in surface[part]:
                            out.append(pt)
                            trace.append(("拆分", part, pt))
            buf = buf.replace(s, "\u0000" * len(s))
    return list(dict.fromkeys(out)), trace


def main():
    surface, order, by_id = build()
    qs = sys.argv[1:] or ["心慌气短", "失眠多梦", "怕冷", "气短乏力"]
    for q in qs:
        ids, trace = normalize(q, surface, order, by_id)
        names = [by_id[i]["canonical"] for i in ids]
        print(f"\n「{q}」")
        for kind, s, tid in trace:
            print(f"   {kind}  {s:8s} -> {by_id[tid]['canonical']}")
        print(f"   结果 {len(ids)} 个: {names}")


if __name__ == "__main__":
    main()
