# -*- coding: utf-8 -*-
"""build_terms.py —— 建术语表（terms.jsonl）

来源三处，按可信度分层：
  1. 本草典 v1（data/05_external/）  → reviewed=true
  2. 历史症状词表（可选）             → reviewed=false，需清洗
  3. 口语映射（data/04_terms/）       → colloquial 层

term_id 内容派生（domain + 标准名），与入库顺序无关，可增量重建。
用法：python scripts/build_terms.py [--out path]
"""
import argparse
import hashlib
import json
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXT = ROOT / "data" / "05_external"
# 历史症状词表所在目录（symptom_atoms.jsonl 等）。默认目录不在仓库内，
# 需要时用 ZHENGLIU_LEGACY_OUT 指向；缺失时明确告警，不静默少建一批术语。
LEGACY = Path(os.environ.get("ZHENGLIU_LEGACY_OUT",
                             ROOT / "_legacy_terms_out"))
VERSION = "terms@2026-v1"

# 本草典文件名 → 我们的域
SRC_MAP = {
    "symptom_synonyms": "symptom",
    "acupoints": "point",
    "herbs": "herb",
    "patterns": "syndrome",
    "formulas": "formula",
    "tongue_states": "tongue",
    "pulses": "pulse",
    "meridians": "meridian",
    "conditions": "disease",
}

PREFIX_RX = re.compile(r"^(兼症|主症|症见|伴|伴有|时有|偶有|有时|自觉|无明显|无)\s*[:：]?\s*")
SPLIT_RX = re.compile(r"[，,、；;]")


def tid(domain, canonical):
    h = hashlib.sha1(f"{domain}|{canonical}".encode("utf-8")).hexdigest()[:8]
    return f"{domain}-{h}"


def clean_legacy(text):
    """清洗历史症状词：去前缀、拆复合、去修饰。返回列表。"""
    t = text.strip()
    t = PREFIX_RX.sub("", t)
    parts = [p.strip() for p in SPLIT_RX.split(t)]
    out = []
    for p in parts:
        p = PREFIX_RX.sub("", p)
        p = re.sub(r"^(很|较|稍|明显|略微)", "", p)
        if 2 <= len(p) <= 8 and not re.search(r"[：:（）()]", p):
            out.append(p)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    out_path = Path(a.out) if a.out else ROOT / "data" / "04_terms" / "terms.jsonl"
    out_path.parent.mkdir(parents=True, exist_ok=True)

    terms = {}      # term_id -> record
    conflicts = []

    def add(domain, canonical, aliases=None, parent=None, source="",
            source_key=None, reviewed=True, extra=None, colloquial=None):
        canonical = (canonical or "").strip()
        if not canonical:
            return None
        i = tid(domain, canonical)
        if i in terms:
            t = terms[i]
            if aliases:
                t["aliases"] = sorted(set(t["aliases"]) | set(aliases))
            if colloquial:
                t["colloquial"] = sorted(set(t["colloquial"]) | set(colloquial))
            return i
        terms[i] = {
            "term_id": i, "canonical": canonical, "domain": domain,
            "aliases": sorted(set(aliases or [])),
            "colloquial": sorted(set(colloquial or [])),
            "parent_id": parent,
            "source": source, "source_key": source_key,
            "reviewed": reviewed, "version": VERSION,
            "extra": extra or {},
        }
        return i

    # ---------- 1. 本草典 ----------
    for fname, domain in SRC_MAP.items():
        p = EXT / f"{fname}.json"
        if not p.exists():
            print(f"[skip] 缺 {fname}.json")
            continue
        data = json.loads(p.read_text(encoding="utf-8"))
        for e in data:
            name = e.get("name_zh") or e.get("canonical_zh")
            aliases = list(e.get("synonyms_zh") or []) + list(e.get("aliases_zh") or [])
            extra = {}
            if domain == "point":
                extra = {"code": e.get("code"), "meridian": e.get("meridian_key"),
                         "location": (e.get("location") or {}).get("zh")}
            elif domain == "herb":
                extra = {"latin": e.get("name_latin"), "nature": e.get("nature"),
                         "flavors": e.get("flavors"), "category": e.get("category")}
            elif domain == "syndrome":
                extra = {"cardinal": e.get("cardinal_symptoms"),
                         "secondary": e.get("secondary_symptoms"),
                         "tongue": e.get("tongue"), "pulse": e.get("pulse")}
            elif domain == "formula":
                extra = {"category": e.get("category"), "source_text": e.get("source_text_key")}
            add(domain, name, aliases=aliases, source="bencaodian",
                source_key=e.get("key"), reviewed=True, extra=extra)

    # 穴位挂到经络（parent_id）
    mer = {t["source_key"]: t["term_id"] for t in terms.values()
           if t["domain"] == "meridian" and t["source_key"]}
    fixed = 0
    for t in terms.values():
        if t["domain"] == "point" and t["extra"].get("meridian"):
            pid = mer.get(t["extra"]["meridian"])
            if pid:
                t["parent_id"] = pid
                fixed += 1
    print(f"穴位挂经络: {fixed}")

    # ---------- 2. 历史症状词 ----------
    legacy_added = 0
    p = LEGACY / "symptom_atoms.jsonl"
    if not p.exists():
        print(f"[告警] 历史症状词表未找到：{p}")
        print("       缺这一步会少掉 legacy 来源的症状术语；用 ZHENGLIU_LEGACY_OUT 指定目录。")
    if p.exists():
        seen = set()
        for line in p.open(encoding="utf-8"):
            r = json.loads(line)
            for s in clean_legacy(r["text"]):
                if s in seen:
                    continue
                seen.add(s)
                before = len(terms)
                add("symptom", s, source="legacy", reviewed=False,
                    extra={"kind": r.get("kind")})
                if len(terms) > before:
                    legacy_added += 1
    print(f"历史症状词补入: {legacy_added}")

    # ---------- 3. 口语映射 ----------
    p = ROOT / "data" / "04_terms" / "colloquial_map.jsonl"
    coll_added = 0
    if p.exists():
        by_canon = {t["canonical"]: t for t in terms.values() if t["domain"] == "symptom"}
        for line in p.open(encoding="utf-8"):
            r = json.loads(line)
            std, col = r["standard"], r["colloquial"]
            t = by_canon.get(std)
            if t:
                t["colloquial"] = sorted(set(t["colloquial"]) | {col})
                coll_added += 1
            else:
                conflicts.append({"type": "alias_no_target", "colloquial": col,
                                  "standard": std})
    print(f"口语映射挂上: {coll_added}（无目标的 {len(conflicts)} 条）")

    # ---------- 写出 ----------
    rows = sorted(terms.values(), key=lambda t: (t["domain"], t["canonical"]))
    with out_path.open("w", encoding="utf-8") as f:
        for t in rows:
            f.write(json.dumps(t, ensure_ascii=False) + "\n")

    # ---------- 统计 ----------
    from collections import Counter
    c = Counter(t["domain"] for t in rows)
    print(f"\n写入 {out_path}  共 {len(rows)} 条")
    for d, n in c.most_common():
        rv = sum(1 for t in rows if t["domain"] == d and t["reviewed"])
        al = sum(len(t["aliases"]) for t in rows if t["domain"] == d)
        co = sum(len(t["colloquial"]) for t in rows if t["domain"] == d)
        print(f"  {d:10s} {n:>4} 条  reviewed {rv:>4}  别名 {al:>4}  口语 {co:>3}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
