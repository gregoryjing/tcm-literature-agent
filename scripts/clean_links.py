# -*- coding: utf-8 -*-
"""清洗实体链接的假阳性：每个 linked id 的任一说法，必须能在记录自己的文本里找到。

为什么要有这一步：`杵针技术` 的主治是"不寐、心悸、感冒…"，却挂了"腰痛/腰痹"，
原文只有"腰阳关、腰俞"（穴位）——链接把"腰"附近的词错配成了腰痛。
这类假阳性会直接变成检索噪音，且用户看不出来。

用法：
    python scripts/clean_links.py --dry-run
    python scripts/clean_links.py --apply
"""
import argparse
import json
import sys
from pathlib import Path
import shutil
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import search as S  # noqa: E402  复用桥接与同名词表，避免各判各的
TECH = ROOT / "data" / "03_cir" / "techniques_linked.jsonl"
TERMS = ROOT / "data" / "04_terms" / "terms.jsonl"


def load(p):
    return [json.loads(l) for l in p.open(encoding="utf-8") if l.strip()]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    terms = {t["term_id"]: t for t in load(TERMS)}
    rows = load(TECH)
    removed = Counter()
    samples = []

    for r in rows:
        inherited = {}
        b = r.get("body") or {}
        ind = b.get("indications")
        if isinstance(ind, list):
            ind = " ".join(ind)
        text = " ".join([b.get("intro") or "", ind or "",
                         " ".join(b.get("precautions") or []),
                         r.get("evidence", {}).get("original") or ""])
        for field in ("disease", "symptoms", "points"):
            ids = r["clinical"].get(field) or []
            keep = []
            for tid in ids:
                # 桥接组内任一说法出现，就算有据（中风 ↔ 脑卒中 这类）
                group = {tid} | set(S.BRIDGE.get(tid, set())) | set(S.SAME_NAME.get(tid, set()))
                names = []
                for gid in group:
                    tg = terms.get(gid) or {}
                    names += [tg.get("canonical")] + list(tg.get("aliases") or []) \
                             + list(tg.get("colloquial") or [])
                if any(n and n in text for n in names):
                    keep.append(tid)
                else:
                    removed[field] += 1
                    inherited.setdefault(field, []).append(tid)
                    if len(samples) < 12:
                        samples.append((b.get("tech_name"), field,
                                        (terms.get(tid) or {}).get("canonical")))
            r["clinical"][field] = keep
        # 不是删除，是降级：类别继承来的适应证单独存，检索里低权重
        for field, ids in inherited.items():
            if ids:
                r["clinical"][f"inherited_{field}"] = sorted(set(
                    (r["clinical"].get(f"inherited_{field}") or []) + ids))

    print("将移除的假阳性链接:", dict(removed), "合计", sum(removed.values()))
    for s in samples:
        print("   ", s)

    if a.apply:
        bak = TECH.with_suffix(".jsonl.bak")
        shutil.copy2(TECH, bak)
        tmp = TECH.with_suffix(".jsonl.tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        tmp.replace(TECH)
        print(f"已写回 {TECH}（备份 {bak.name}）")


if __name__ == "__main__":
    main()
