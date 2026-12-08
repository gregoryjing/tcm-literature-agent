# -*- coding: utf-8 -*-
"""clean_terms.py —— 术语表卫生（幂等，须在链接之前跑）

当前只做一件事：合并**异序复合词**。

    「口干口苦」和「口苦口干」都进了术语表 → 查询「口干口苦」命中一个，
    「口苦口干」命中另一个 → 同一句话换个词序给出不同结果。
    这违反了「顺序无关」这条承诺，根因不在检索而在词表本身。

判据（避免误合并）：
  - 两半都是已存在的术语（口干 + 口苦），且只是顺序互换
  - 两词域相同
  - 保留在语料中出现次数多的那个，另一个降为 alias

**不是**简单地按字符排序合并：`心悸气短` 和 `气短心悸` 合并后必须保留
真实存在的那一种写法作为正名，不能凭空造一个新词。
"""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TERMS = ROOT / "data" / "04_terms" / "terms.jsonl"
CIR_DIR = ROOT / "data" / "03_cir"
CORPUS_FILES = ["formulas.jsonl", "techniques.jsonl"]


def load_corpus():
    texts = []
    for name in CORPUS_FILES:
        p = CIR_DIR / name
        if not p.exists():
            continue
        for line in p.open(encoding="utf-8"):
            r = json.loads(line)
            src = r.get("evidence", {}).get("original") or ""
            texts.append(src)
            b = r.get("body", {})
            for k in ("indications", "intro"):
                if isinstance(b.get(k), str):
                    texts.append(b[k])
    return re.sub(r"\s+", "", " ".join(texts))


def main():
    terms = [json.loads(l) for l in TERMS.open(encoding="utf-8")]
    corpus = load_corpus()
    by_name = {t["canonical"]: t for t in terms}
    by_id = {t["term_id"]: t for t in terms}

    merged = []
    for t in terms:
        c = t["canonical"]
        if not (4 <= len(c) <= 8) or len(c) % 2:
            continue
        for i in range(2, len(c) - 1):
            a, b = c[:i], c[i:]
            rev = b + a
            if rev == c or rev not in by_name:
                continue
            if a not in by_name or b not in by_name:
                continue
            other = by_name[rev]
            if other["domain"] != t["domain"]:
                continue
            # 选哪一个当正名：先看整词词频，平手看**前半词**词频
            # （中医表述习惯把主症放前面：「心悸气短」而不是「气短心悸」）
            fa, fb = corpus.count(c), corpus.count(rev)
            ka = (fa, corpus.count(a), c) >= (fb, corpus.count(b), rev)
            keep, drop = (t, other) if ka else (other, t)
            if drop["canonical"] in keep["aliases"]:
                continue
            keep["aliases"].append(drop["canonical"])
            for al in drop["aliases"]:
                if al != keep["canonical"] and al not in keep["aliases"]:
                    keep["aliases"].append(al)
            merged.append((drop["canonical"], keep["canonical"], fa, fb))
            break

    if merged:
        drop_ids = {by_name[d]["term_id"] for d, _, _, _ in merged}
        terms = [t for t in terms if t["term_id"] not in drop_ids]

    with TERMS.open("w", encoding="utf-8") as f:
        for t in sorted(terms, key=lambda x: (x["domain"], x["canonical"])):
            f.write(json.dumps(t, ensure_ascii=False) + "\n")

    print(f"合并异序复合词 {len(merged)} 对，术语表 {len(terms)} 条")
    for d, k, fa, fb in merged:
        print(f"  {d}({fb}次) → {k} 的别名（{fa}次）")


if __name__ == "__main__":
    main()
