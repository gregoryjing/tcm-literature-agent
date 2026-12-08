# -*- coding: utf-8 -*-
"""add_regimen_point_terms.py —— 补 4 个穴位术语 + 6 个形近错字别名

收录口径：
  - 4 个缺条：四神聪 / 太阳 / 周荣 / 阿是穴；
    source 标病证教材《心系肝胆病证与心脑血管疾病》，不冒充手册/本草典来源；
  - 6 个形近错字走别名映射：阴郗→阴郄、郗门→郄门、老宫→劳宫、
    足三理→足三里、檀中→膻中、偏离→偏历（推断级：同音疑误 + 配伍自洽，
    非确证；展示层标「原文如此，疑为偏历（LI-6，同音疑误）」）；
  - regimens.jsonl 原值不动，只改术语表的可检索面。

注意：本脚本在 build_terms.py 之后对 terms.jsonl 做增量补充。重跑
build_terms.py 后需再执行本脚本（--write），否则这 4 条与 6 个别名会丢。

用法：
    python scripts/add_regimen_point_terms.py            # 只看将要改什么
    python scripts/add_regimen_point_terms.py --write    # 落盘
"""
import argparse
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TERMS = ROOT / "data" / "04_terms" / "terms.jsonl"
DOC = "心系肝胆病证与心脑血管疾病"

NEW = ("四神聪", "太阳", "周荣", "阿是穴")
ALIASES = {
    "阴郄": ["阴郗"],
    "郄门": ["郗门"],
    "劳宫": ["老宫"],
    "足三里": ["足三理"],
    "膻中": ["檀中"],
    # 推断级：同音疑误 + 配伍自洽（迎香 LI20 / 合谷 LI4 / 偏历 LI6 同属手阳明；
    # 偏历为络穴，与太渊 LU9 同用）。未确证，展示层必须标「疑为」。
    "偏历": ["偏离"],
}


def tid(domain, canonical):
    h = hashlib.sha1(f"{domain}|{canonical}".encode("utf-8")).hexdigest()[:8]
    return f"{domain}-{h}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--write", action="store_true")
    a = ap.parse_args()

    lines = TERMS.read_text(encoding="utf-8").splitlines()
    rows = [json.loads(l) for l in lines if l.strip()]
    by_canon = {}
    for i, r in enumerate(rows):
        if r.get("domain") == "point":
            by_canon[r["canonical"]] = i

    added, merged = [], []
    for name in NEW:
        if name in by_canon:
            continue
        rows.append({
            "term_id": tid("point", name),
            "canonical": name,
            "domain": "point",
            "aliases": [],
            "colloquial": [],
            "parent_id": None,
            "source": DOC,
            "source_key": None,
            "reviewed": False,
            "version": "terms@2026-v1",
            "extra": {"note": "仅从病证教材录入，未补经脉/定位"},
            "plain": {"short": "", "colloquial": [], "reviewed": False,
                      "source": "pending"},
        })
        added.append(name)

    for canonical, aliases in ALIASES.items():
        if canonical not in by_canon:
            raise SystemExit(f"找不到正字：{canonical}")
        r = rows[by_canon[canonical]]
        old = set(r.get("aliases") or [])
        new = old | set(aliases)
        if new != old:
            r["aliases"] = sorted(new)
            merged.append(f"{canonical}←{'/'.join(aliases)}")

    print(f"术语总数：{len(rows)}（原 {len(lines)}）")
    print(f"新增：{added or '无'}")
    print(f"别名：{merged or '无'}")
    print("偏离：按推断映射为偏历（LI-6）；置信=推断，展示层标「原文如此，疑为偏历」")
    if not a.write:
        print("\n[dry-run] 未写盘；确认后加 --write")
        return 0

    with TERMS.open("w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(f"\n已写盘：{TERMS}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
