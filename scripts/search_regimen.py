# -*- coding: utf-8 -*-
"""search_regimen.py —— regimen 独立检索

为什么独立：regimen 是新体例，单独建索引、单独评测；
不 import search / slots / normalize，不改 search.FILES，
闭卷基线与用户侧现有链路不受影响。

检索口径：
  - 只做原文短语子串匹配；
  - 不接 colloquial_map（口语映射未接入，避免多一个变量）；
  - 字段权重：症状 3 / 证型 2 / 病名 2 / 治则 1 / 穴位 1；
  - 查询按标点/空白切短语，长度 >= 2 才参与匹配；
  - 穴位匹配前去掉「左/右/左右」前缀，原文值不动。

用法：
    python scripts/search_regimen.py "心悸气短，胸闷乏力" -k 3
"""
import argparse
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data" / "03_cir" / "regimens.jsonl"
TERMS = ROOT / "data" / "04_terms" / "terms.jsonl"
MANAGED = ROOT / "data" / "datasets"

PUNCT = re.compile(r"[\s\u3000，。；、,.;：:（）()\[\]【】“”\"'？?！!·—\-]+")
SIDE = re.compile(r"^[左右](?:、[左右])?")
FIELDS = (("symptoms", 3.0), ("syndrome", 2.0), ("disease", 2.0),
          ("treatment", 1.0), ("points", 1.0))
SYN_DOMAINS = {"disease", "symptom", "syndrome"}


def _norm(text):
    """去空白与标点；默认不做同义词/口语映射。"""
    return PUNCT.sub("", text or "")


_ALIAS = None


def _aliases():
    """规范名↔别名（只取病/证/症状域，不含口语）。

    只用于 search(expand=True) 的单短语查询；默认关闭，保持既有行为不变。
    """
    global _ALIAS
    if _ALIAS is None:
        idx = {}
        if TERMS.exists():
            for line in TERMS.open(encoding="utf-8"):
                t = json.loads(line)
                if t.get("domain") not in SYN_DOMAINS:
                    continue
                forms = [t.get("canonical")] + list(t.get("aliases") or [])
                forms = [_norm(x) for x in forms if x and len(_norm(x)) >= 2]
                for f in forms:
                    idx.setdefault(f, set()).update(forms)
        _ALIAS = idx
    return _ALIAS


def _phrases(query, expand=False):
    """整句 + 按标点切出的短语；长度 < 2 的丢弃。

    expand 只在"整句就是一个短语"时启用，避免多症状查询被同义词放大。
    """
    whole = _norm(query)
    out = [whole] if len(whole) >= 2 else []
    for part in PUNCT.split(query or ""):
        p = _norm(part)
        if len(p) >= 2 and p not in out:
            out.append(p)
    if expand and len(out) == 1:
        for s in sorted(_aliases().get(out[0], ())):
            p = _norm(s)
            if len(p) >= 2 and p not in out:
                out.append(p)
    return out


def _prepare(r):
    r["_text"] = {
        "symptoms": _norm(r.get("symptoms")),
        "syndrome": _norm(r.get("syndrome")),
        "disease": _norm(r.get("disease")),
        "treatment": _norm(r.get("treatment")),
        "points": _norm(" ".join(
            SIDE.sub("", p) for g in (r.get("points") or {}).values() for p in g)),
    }
    return r


def _load():
    return [_prepare(json.loads(line)) for line in DATA.open(encoding="utf-8")]


def _load_managed():
    """上传数据里的 regimen：只读 current 版本。"""
    if not MANAGED.exists():
        return []
    out = []
    for mp in sorted(MANAGED.glob("*/manifest.json")):
        try:
            m = json.loads(mp.read_text(encoding="utf-8"))
            p = (MANAGED / m["doc_id"] / "versions"
                 / m["current_version"] / "records.jsonl")
            if not p.exists():
                continue
            for line in p.open(encoding="utf-8"):
                r = json.loads(line)
                if r.get("record_type") == "regimen":
                    out.append(_prepare(r))
        except Exception:
            continue
    return out


RECORDS = _load() + _load_managed()


def reload():
    """发布/删除上传数据后刷新内存索引。"""
    global RECORDS
    RECORDS = _load() + _load_managed()


def _public(r):
    return {k: v for k, v in r.items() if not k.startswith("_")}


def _score(r, phrases):
    score = 0.0
    matched = []
    for ph in phrases:
        for field, weight in FIELDS:
            if ph in r["_text"][field]:
                score += len(ph) * weight
                matched.append({"phrase": ph, "field": field})
    return score, matched


def search(query, k=3, expand=False):
    """返回 [{record, score, matched}]；默认只做原文短语子串匹配。"""
    if k <= 0:
        return []
    phrases = _phrases(query, expand=expand)
    if not phrases:
        return []
    out = []
    for r in RECORDS:
        score, matched = _score(r, phrases)
        if score > 0:
            out.append({"record": _public(r), "score": round(score, 2),
                        "matched": matched})
    out.sort(key=lambda x: (-x["score"], x["record"]["record_id"]))
    return out[:k]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("query")
    ap.add_argument("-k", type=int, default=3)
    a = ap.parse_args()
    hits = search(a.query, a.k)
    if not hits:
        print("未命中：regimen 库中没有包含这些原文短语的证型处方。")
        return 0
    for i, h in enumerate(hits, 1):
        r = h["record"]
        pts = r["points"]
        ms = "；".join(f"{m['phrase']}（{m['field']}）" for m in h["matched"])
        print(f"【{i}】{r['disease']} / {r['syndrome']}  score={h['score']}")
        print(f"  命中：{ms}")
        print(f"  出处：{r['source']['doc_id']} p{r['source']['para']}")
        print(f"  穴位：主方 {len(pts['主方'])} / 辅方 {len(pts['辅方'])} / 处方 {len(pts['处方'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
