# -*- coding: utf-8 -*-
"""归并集目录路由：按集合描述为查询选 top2 集合。

只做对话层提示，不改变检索范围与排序。向量缓存到
data/05_external/catalog_vectors.json，目录更新后自动重建。
开关：ZHENGLIU_ROUTE_HINT=0 关闭。
"""
import json
import os
import urllib.request
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "data" / "04_terms" / "catalog_v1.json"
CACHE = ROOT / "data" / "05_external" / "catalog_vectors.json"
HOST = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
MODEL = os.environ.get("ZHENGLIU_EMBED_MODEL", "qwen3-embedding:4b")
FALLBACK_SIM = 0.42

_CAT = None
_MAT = None


def enabled():
    return os.environ.get("ZHENGLIU_ROUTE_HINT", "1") != "0"


def _embed(texts):
    body = json.dumps({"model": MODEL, "input": texts}).encode("utf-8")
    req = urllib.request.Request(HOST + "/api/embed", data=body,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read())["embeddings"]


def _unit(v):
    v = np.asarray(v, dtype="float32")
    return v / (np.linalg.norm(v) + 1e-9)


def _load():
    global _CAT, _MAT
    if _CAT is not None:
        return
    _CAT = json.loads(CATALOG.read_text(encoding="utf-8"))
    sets = _CAT.get("sets") or []
    texts = ["；".join([s.get("name", ""), s.get("description", ""),
                        "、".join(s.get("keywords") or []),
                        "包含：" + "、".join(s.get("include") or []),
                        "排除：" + "、".join(s.get("exclude") or [])])
             for s in sets]
    vecs = None
    try:
        if CACHE.exists():
            cache = json.loads(CACHE.read_text(encoding="utf-8"))
            if (cache.get("catalog_mtime") == CATALOG.stat().st_mtime
                    and cache.get("model") == MODEL
                    and len(cache.get("vectors") or []) == len(sets)):
                vecs = cache["vectors"]
    except Exception:
        vecs = None
    if vecs is None:
        vecs = _embed(texts)
        try:
            CACHE.parent.mkdir(parents=True, exist_ok=True)
            CACHE.write_text(json.dumps({
                "catalog_mtime": CATALOG.stat().st_mtime,
                "model": MODEL, "vectors": vecs}, ensure_ascii=False),
                encoding="utf-8")
        except Exception:
            pass
    _MAT = np.stack([_unit(x) for x in vecs])


def route(q):
    """返回 {top: [{id,name,source,score,sim}], fallback: bool}；失败返回 None。"""
    _load()
    sets = _CAT.get("sets") or []
    if not sets:
        return None
    qv = _unit(_embed([q])[0])
    sims = _MAT @ qv
    kw, neg = [], []
    for s in sets:
        hits = sum(1 for k in (s.get("keywords") or []) if k in q)
        kw.append(min(1.0, hits / 2.0))
        neg.append(sum(1 for k in (s.get("negative") or []) if k in q))
    total = 0.55 * sims + 0.45 * (np.asarray(kw) - 0.6 * np.asarray(neg))
    idx = {s.get("id"): i for i, s in enumerate(sets)}
    dept = ("pediatrics", "gynecology", "orthopedics", "skin_five")
    if "internal" in idx and not any(
            any(k in q for k in (sets[idx[d]].get("keywords") or []))
            for d in dept if d in idx):
        total[idx["internal"]] += 0.05
    order = np.argsort(-total)[:2]
    top = [{"id": sets[i].get("id"), "name": sets[i].get("name"),
            "source": sets[i].get("source"),
            "score": round(float(total[i]), 3),
            "sim": round(float(sims[i]), 3)} for i in order]
    return {"top": top, "fallback": bool(float(max(sims)) < FALLBACK_SIM)}
