# -*- coding: utf-8 -*-
"""expand_colloquial.py —— 用药名/症状名生成口语变体

为什么用规则而不是穷举：用户说「腰疼」不说「腰痛」，这类「痛/疼」替换
在症状域里是系统性的，手写会漏。规则生成后再人工删，比手写快且不漏。

生成规则（都属形态变化，不改语义）：
  1. 痛 → 疼      （腰痛→腰疼、头痛→头疼）
  2. 去掉「部/部位」后缀（腰部疼痛→腰疼痛 不生成，只对短词生效）
  3. 「不寐」这类文言 → 已在别名里，不在此处理

**不生成的**：语义会变的（如「心绞痛→心绞疼」听着像错别字，但确实是用户说法，
保留也无害；而「痛经→疼经」不成立，用白名单排除）。

产物：就地更新 data/04_terms/terms.jsonl 的 colloquial 字段（幂等）
"""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TERMS = ROOT / "data" / "04_terms" / "terms.jsonl"

# 替换后不成词的，排除
BLOCK = {"痛经", "痛风", "痛痹", "痛证", "痛无定处"}


def main():
    terms = [json.loads(l) for l in TERMS.open(encoding="utf-8")]
    added = 0
    for t in terms:
        if t["domain"] not in ("symptom", "disease"):
            continue
        c = t["canonical"]
        if "痛" not in c or c in BLOCK:
            continue
        v = c.replace("痛", "疼")
        if v != c and v not in t["colloquial"] and v not in t["aliases"]:
            t["colloquial"].append(v)
            added += 1
    with TERMS.open("w", encoding="utf-8") as f:
        for t in sorted(terms, key=lambda x: (x["domain"], x["canonical"])):
            f.write(json.dumps(t, ensure_ascii=False) + "\n")
    print(f"生成口语变体 {added} 条；术语表 {len(terms)} 条")


if __name__ == "__main__":
    main()
