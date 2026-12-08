# -*- coding: utf-8 -*-
"""link_entities.py —— 实体链接：把术语表落到记录字段上

填三个地方：
  clinical.symptoms  ← 主治/病名文本里的症状实体
  clinical.disease   ← 病名（原来是原始字符串，改为 term_id + 保留原名）
  composition[].herb_id ← 药名归一

规则：
  1) 长词优先，命中后遮蔽，防短词重复计
  2) 别名/口语/标准名统一走一个索引
  3) 不猜：未命中就留空，记 unlinked

用法：python scripts/link_entities.py [--in path] [--out path]
"""
import argparse
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TERMS = ROOT / "data" / "04_terms" / "terms.jsonl"
SRC = ROOT / "data" / "03_cir" / "formulas.jsonl"

MASK = "\u0000"
LEAD_RX = re.compile(r"^(兼症|主症|症见|伴|伴有|时有|偶有|有时|自觉|无明显|无)\s*[:：]?")


def load_terms():
    terms = [json.loads(l) for l in TERMS.open(encoding="utf-8")]
    idx = {}      # surface -> (term_id, domain)
    for t in terms:
        d = t["domain"]
        for s in [t["canonical"]] + t["aliases"] + t["colloquial"]:
            s = (s or "").strip()
            if len(s) < 2:
                continue
            # 同 surface 多域时，症状优先（用户问的多数是症状）
            if s in idx and idx[s][1] != d:
                if d != "symptom":
                    continue
            idx[s] = (t["term_id"], d)
    return terms, idx


def build_patterns(idx, domains):
    """只取指定域的 surface，按长度降序"""
    items = [(s, v) for s, v in idx.items() if v[1] in domains]
    items.sort(key=lambda x: -len(x[0]))
    return items


def extract(text, pats, max_hits=20):
    """长词优先 + 遮蔽"""
    if not text:
        return []
    buf = text
    hits = []
    for surface, (tid, dom) in pats:
        if surface in buf:
            hits.append({"term_id": tid, "surface": surface, "domain": dom})
            buf = buf.replace(surface, MASK * len(surface))
            if len(hits) >= max_hits:
                break
    return hits


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--in", dest="inp", default=str(SRC))
    ap.add_argument("--out", dest="out", default=None)
    a = ap.parse_args()
    out_path = Path(a.out) if a.out else ROOT / "data" / "03_cir" / "formulas_linked.jsonl"

    terms, idx = load_terms()
    sym_pats = build_patterns(idx, {"symptom", "tongue", "pulse"})
    dis_pats = build_patterns(idx, {"disease", "symptom"})
    herb_idx = {t["canonical"]: t["term_id"] for t in terms if t["domain"] == "herb"}
    herb_alias = {}
    for t in terms:
        if t["domain"] == "herb":
            for al in t["aliases"]:
                herb_alias.setdefault(al, t["term_id"])
    dis_all = {t["canonical"]: t["term_id"] for t in terms if t["domain"] in ("disease",)}

    recs = [json.loads(l) for l in open(a.inp, encoding="utf-8")]
    stat = {"total": 0, "sym": 0, "dis": 0, "herb": 0,
            "sym_n": 0, "herb_n": 0, "herb_unlinked_n": 0}
    unlinked_herbs = {}

    out = []
    for r in recs:
        stat["total"] += 1
        b = r["body"]
        text = " ".join(filter(None, [b.get("indications"), " ".join(b.get("modification") or [])]))

        # 症状
        sym_hits = extract(text, sym_pats)
        # 去重保序
        seen, syms = set(), []
        for h in sym_hits:
            if h["term_id"] not in seen:
                seen.add(h["term_id"])
                syms.append(h["term_id"])
        r["clinical"]["symptoms"] = syms
        if syms:
            stat["sym"] += 1
            stat["sym_n"] += len(syms)
        r["clinical"]["symptom_surfaces"] = [h["surface"] for h in sym_hits]

        # 病名：原名保留，另存 term_id
        raw_dis = r["clinical"].get("disease") or []
        dis_ids = []
        for d in raw_dis:
            d2 = LEAD_RX.sub("", d.strip())
            tid = dis_all.get(d2)
            if not tid:
                hit = extract(d2, dis_pats, max_hits=1)
                tid = hit[0]["term_id"] if hit else None
            if tid:
                dis_ids.append(tid)
        r["clinical"]["disease_term"] = dis_ids
        if dis_ids:
            stat["dis"] += 1

        # 药名
        linked = 0
        for c in b["composition"]:
            raw = (c.get("herb_raw") or "").strip()
            tid = herb_idx.get(raw) or herb_alias.get(raw)
            if not tid:
                # 剥炮制前缀再试
                for p in ("炒", "炙", "生", "煅", "醋", "酒", "盐", "蜜", "制", "焦", "熟", "法", "清"):
                    if raw.startswith(p) and len(raw) > len(p) + 1:
                        tid = herb_idx.get(raw[len(p):]) or herb_alias.get(raw[len(p):])
                        if tid:
                            c["prep"] = c.get("prep") or p
                            break
            c["herb_id"] = tid
            if tid:
                linked += 1
                stat["herb_n"] += 1
            else:
                stat["herb_unlinked_n"] += 1
                unlinked_herbs[raw] = unlinked_herbs.get(raw, 0) + 1
        if linked:
            stat["herb"] += 1
        out.append(r)

    with out_path.open("w", encoding="utf-8") as f:
        for r in out:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    n = stat["total"]
    print(f"记录 {n} 条 -> {out_path.name}")
    print(f"  有症状   {stat['sym']:>4} ({stat['sym']/n*100:5.1f}%)  共 {stat['sym_n']} 个症状实体，"
          f"平均 {stat['sym_n']/max(stat['sym'],1):.1f}/条")
    print(f"  有病名   {stat['dis']:>4} ({stat['dis']/n*100:5.1f}%)")
    print(f"  有药名   {stat['herb']:>4} ({stat['herb']/n*100:5.1f}%)  "
          f"药味链接 {stat['herb_n']}/{stat['herb_n']+stat['herb_unlinked_n']} "
          f"({stat['herb_n']/max(stat['herb_n']+stat['herb_unlinked_n'],1)*100:.1f}%)")
    top = sorted(unlinked_herbs.items(), key=lambda x: -x[1])[:10]
    print("  未链接药名 top10:", [f"{k}({v})" for k, v in top])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
