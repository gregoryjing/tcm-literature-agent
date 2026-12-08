# -*- coding: utf-8 -*-
"""semantic_index.py —— 术语向量索引（bge-m3），给检索做近义召回

边界：
  - 只索引术语表里的症状/病名/证型规范词；
  - 只返回 term_id / canonical / domain / score，不生成文本；
  - Ollama 不可用、缓存缺失、模型名变化 → 返回空，主流程照旧；
  - 缓存按 terms.jsonl 的 sha256 失效。

启用：ZHENGLIU_SEMANTIC_RECALL=1（一键启动器默认给 Web 进程打开）。
模型：ZHENGLIU_EMBED_MODEL，默认 bge-m3:latest。
"""
import hashlib
import json
import math
import os
import time
import urllib.error
import urllib.request
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TERMS = ROOT / "data" / "04_terms" / "terms.jsonl"
CACHE = ROOT / "data" / "05_external" / "semantic_vectors.json"
NEIGHBOR_FILE = ROOT / "data" / "05_external" / "term_neighbors.json"
HOST = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
MODEL = os.environ.get("ZHENGLIU_EMBED_MODEL", "bge-m3:latest")

# 同域近邻：解决"查询与记录各自归一到不同规范词"的漏召回。
# 实测（qwen3-embedding:4b）：食欲不振↔不思饮食 0.871、哮喘↔支气管哮喘 0.913、
# 支气管炎↔慢性支气管炎 0.852、胃胀↔腹胀 0.919。阈值取 0.85，同域内 top3。
NEIGHBOR_MIN = 0.85
NEIGHBOR_TOP = 3

# 只索引临床检索最常用的三个域；穴位有独立通道，不在这里抢召回。
DOMAINS = ("symptom", "disease", "syndrome")
DOMAIN_PRIORITY = {"symptom": 0, "disease": 1, "syndrome": 2}

MIN_SCORE = 0.60        # 低于此分不进候选，避免把无关词拉进来
KEEP_SCORE = 0.72       # 模型没复核出结果时，只保留高置信 top1
CONFIDENT_SCORE = 0.80  # 高于此分且与第二名有明显差距，不再调用 4B
CONFIDENT_MARGIN = 0.04

_CACHE = None
_CACHE_KEY = None


def enabled():
    return os.environ.get("ZHENGLIU_SEMANTIC_RECALL", "0") == "1"


def available(timeout=1.5):
    try:
        with urllib.request.urlopen(f"{HOST}/api/tags", timeout=timeout) as r:
            return r.status == 200
    except (urllib.error.URLError, OSError, ValueError):
        return False


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _load_terms():
    """按 canonical 去重，同形时症状优先；保留别名/口语，供上传侧做原文依据校验。"""
    if not TERMS.exists():
        return []
    rows = [json.loads(l) for l in TERMS.open(encoding="utf-8") if l.strip()]
    rows.sort(key=lambda t: DOMAIN_PRIORITY.get(t.get("domain"), 9))
    items, seen = [], set()
    for t in rows:
        d = t.get("domain")
        if d not in DOMAINS:
            continue
        c = (t.get("canonical") or "").strip()
        if not c or c in seen:
            continue
        seen.add(c)
        surfaces = []
        for s in [c] + list(t.get("aliases") or []) + list(t.get("colloquial") or []):
            s = (s or "").strip()
            if len(s) >= 2 and s not in surfaces:
                surfaces.append(s)
        items.append({"term_id": t.get("term_id"), "canonical": c,
                      "domain": d, "surfaces": surfaces})
    return items


def _embed(texts, timeout=120):
    body = json.dumps({"model": MODEL, "input": texts}).encode()
    req = urllib.request.Request(
        f"{HOST}/api/embed", data=body,
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read().decode())
    out = data.get("embeddings") or []
    if len(out) != len(texts):
        raise ValueError("embedding 返回数量不一致")
    return out


def _embed_batch(texts, size=64):
    out = []
    for i in range(0, len(texts), size):
        out.extend(_embed(texts[i:i + size]))
    return out


def build(force=False):
    """建索引并落盘；返回状态 dict。失败抛异常，由调用方决定是否吞。"""
    items = _load_terms()
    if not items:
        raise ValueError("术语表里没有可索引的症状/病名/证型词")
    key = {"model": MODEL, "terms_sha": _sha(TERMS), "count": len(items)}
    if not force and CACHE.exists():
        try:
            old = json.loads(CACHE.read_text(encoding="utf-8"))
            if old.get("model") == key["model"] and old.get("terms_sha") == key["terms_sha"]:
                return {"ok": True, "cached": True, **key, "path": str(CACHE)}
        except Exception:
            pass
    vectors = _embed_batch([x["canonical"] for x in items])
    for x, v in zip(items, vectors):
        x["vector"] = v
    payload = {**key, "built_at": time.time(), "items": items}
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    global _CACHE, _CACHE_KEY
    _CACHE, _CACHE_KEY = payload, (key["model"], key["terms_sha"])
    return {"ok": True, "cached": False, **key, "path": str(CACHE)}


def _load_cache():
    global _CACHE, _CACHE_KEY
    if not TERMS.exists():
        return None
    key = (MODEL, _sha(TERMS))
    if _CACHE is not None and _CACHE_KEY == key:
        return _CACHE
    try:
        data = json.loads(CACHE.read_text(encoding="utf-8"))
    except Exception:
        return None
    if data.get("model") != key[0] or data.get("terms_sha") != key[1]:
        return None
    _CACHE, _CACHE_KEY = data, key
    return data


def _cos(a, b):
    s = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(x * x for x in b))
    return s / (na * nb) if na and nb else 0.0


@lru_cache(maxsize=128)
def _query_vector(text):
    return tuple(_embed([text])[0])


def candidates(text, top_k=5, threshold=MIN_SCORE, force=False, domain=None):
    """返回 [{term_id, canonical, domain, surfaces, score}]，按分数降序。

    force=True 供上传补链使用：录入侧有独立开关，不依赖查询侧开关。
    domain：限定域，None 不限；可为字符串或域集合（如 {"symptom", "tongue"}）。
    先定域再匹配，避免「腹泻三天」错连到病名域的「泄泻」（实测 0.762）。
    """
    text = (text or "").strip()
    if not text or (not enabled() and not force):
        return []
    wanted = None
    if domain is not None:
        wanted = {domain} if isinstance(domain, str) else set(domain)
    data = _load_cache()
    if not data:
        return []
    try:
        qv = _query_vector(text)
    except Exception:
        return []
    scored = []
    for item in data.get("items") or []:
        if wanted is not None and item.get("domain") not in wanted:
            continue
        v = item.get("vector")
        if not v:
            continue
        sc = _cos(qv, v)
        if sc >= threshold:
            scored.append({
                "term_id": item.get("term_id"),
                "canonical": item.get("canonical"),
                "domain": item.get("domain"),
                "surfaces": item.get("surfaces") or [],
                "score": round(sc, 4),
            })
    scored.sort(key=lambda x: (-x["score"], x["canonical"]))
    out, seen = [], set()
    for h in scored:
        if h["term_id"] in seen:
            continue
        seen.add(h["term_id"])
        out.append(h)
        if len(out) >= top_k:
            break
    return out


@lru_cache(maxsize=128)
def _analyze_cached(text):
    try:
        import semantic_fallback as SF
        return SF.analyze(text)
    except Exception:
        return None


_NEIGHBORS = None


def _neighbors_stale():
    try:
        return (not NEIGHBOR_FILE.exists()
                or NEIGHBOR_FILE.stat().st_mtime < CACHE.stat().st_mtime)
    except OSError:
        return True


def _build_neighbors():
    """按域分组算余弦近邻，落盘缓存；返回 {term_id: [{term_id, canonical, score}]}。"""
    import numpy as np
    data = _load_cache()
    items = (data or {}).get("items") or []
    groups = {}
    for it in items:
        if it.get("domain") in DOMAINS and it.get("vector"):
            groups.setdefault(it["domain"], []).append(it)
    out = {}
    for _dom, arr in groups.items():
        mat = np.asarray([x["vector"] for x in arr], dtype="float32")
        mat /= (np.linalg.norm(mat, axis=1, keepdims=True) + 1e-9)
        sim = mat @ mat.T
        for i, it in enumerate(arr):
            row = sim[i]
            idx = np.argsort(-row)[:NEIGHBOR_TOP + 1]
            nbs = [{"term_id": arr[j].get("term_id"),
                    "canonical": arr[j].get("canonical"),
                    "score": round(float(row[j]), 4)}
                   for j in idx if j != i and row[j] >= NEIGHBOR_MIN]
            if nbs:
                out[it.get("term_id")] = nbs[:NEIGHBOR_TOP]
    payload = {"built_at": time.strftime("%Y-%m-%d %H:%M:%S"),
               "min": NEIGHBOR_MIN, "top": NEIGHBOR_TOP,
               "source_mtime": CACHE.stat().st_mtime, "items": out}
    NEIGHBOR_FILE.write_text(json.dumps(payload, ensure_ascii=False),
                             encoding="utf-8")
    return out


def neighbors(term_id):
    """该规范词的同域近邻，供检索侧补召回；不可用时返回空列表。"""
    global _NEIGHBORS
    if _NEIGHBORS is None:
        try:
            if _neighbors_stale():
                _NEIGHBORS = _build_neighbors()
            else:
                _NEIGHBORS = ((json.loads(NEIGHBOR_FILE.read_text(encoding="utf-8"))
                               or {}).get("items") or {})
        except Exception:
            _NEIGHBORS = {}
    return _NEIGHBORS.get(term_id) or []


def rerank(text, hits, top_k=3):
    """低置信/候选接近时用 4B 复核；返回 (hits, source)。

    source: embedding（纯向量）/ model（4B 复核过）
    """
    if not hits:
        return [], "none"
    top = hits[0]["score"]
    margin = top - (hits[1]["score"] if len(hits) > 1 else 0.0)
    if top >= CONFIDENT_SCORE and margin >= CONFIDENT_MARGIN:
        return hits[:top_k], "embedding"
    res = _analyze_cached((text or "").strip())
    if not res:
        return (hits[:1] if top >= KEEP_SCORE else []), "embedding"
    neg = set(res.get("negated") or [])
    allowed = set(res.get("symptoms") or [])
    surfaces = res.get("surfaces") or {}
    kept = []
    for h in hits:
        if h["canonical"] not in allowed or h["canonical"] in neg:
            continue
        h = dict(h)
        s = surfaces.get(h["canonical"])
        if s and s in (text or ""):
            h["matched_surface"] = s
        kept.append(h)
    if kept:
        return kept[:top_k], "model"
    # 模型没给出可用词时，只保留高置信 top1，避免"复核"变成瞎扩
    return (hits[:1] if top >= KEEP_SCORE else []), "model"


def review(text, hits):
    """上传补链用：向量候选 ∪ 4B 候选，交给证据校验；不做交集过滤。

    查询侧用 rerank（交集更保守）；上传侧有原文依据校验，并集能多召回，
    错误候选会在 semantic_enrich._surface 里被丢掉。
    """
    res = _analyze_cached((text or "").strip())
    if not res:
        return hits, "embedding"
    data = _load_cache() or {}
    by_c = {item["canonical"]: item for item in data.get("items") or []}
    neg = set(res.get("negated") or [])
    surfaces = res.get("surfaces") or {}
    out = [dict(h) for h in hits]
    seen = {h["term_id"] for h in out}
    for name in res.get("symptoms") or []:
        if name in neg:
            continue
        item = by_c.get(name)
        if not item or item["term_id"] in seen:
            continue
        h = {"term_id": item["term_id"], "canonical": name,
             "domain": item.get("domain"),
             "surfaces": item.get("surfaces") or [], "score": 0.70}
        s = surfaces.get(name)
        if s:
            h["matched_surface"] = s
        out.append(h)
        seen.add(item["term_id"])
    for h in out:
        s = surfaces.get(h["canonical"])
        if s:
            h["matched_surface"] = s
    return out, "model"


def status():
    data = _load_cache()
    return {
        "enabled": enabled(),
        "available": available(),
        "model": MODEL,
        "terms": len((data or {}).get("items") or []),
        "cached": bool(data),
        "built_at": (data or {}).get("built_at"),
        "path": str(CACHE),
    }


def warm():
    if not enabled():
        return {"ok": False, "reason": "disabled"}
    try:
        return build()
    except Exception as e:
        return {"ok": False, "reason": str(e)}
