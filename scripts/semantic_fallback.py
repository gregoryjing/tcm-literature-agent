# -*- coding: utf-8 -*-
"""semantic_fallback.py —— 低召回时的本地模型兜底（只做实体归一）

严格边界：
  - 只在规则抽取结果很差时调用（dialogue 判断）；
  - 模型只允许从术语表的症状词表里选，输出必须逐项校验；
  - 只归一口语/错字/否定，不做诊断、不生成方药、不改剂量；
  - 模型不可用/超时/输出非法 → 返回 None，主流程照旧。

启用：ZHENGLIU_SEMANTIC_FALLBACK=1；一键启动器默认给 Web 进程打开。
"""
import json
import os
import re
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TERMS = ROOT / "data" / "04_terms" / "terms.jsonl"
HOST = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
MODEL = os.environ.get("ZHENGLIU_FALLBACK_MODEL",
                       "qwen3:4b-instruct-2507-q4_K_M")

_CANON = None
_ALIAS = None


def _load_terms():
    global _CANON, _ALIAS
    if _CANON is not None:
        return
    _CANON, _ALIAS = set(), {}
    if not TERMS.exists():
        return
    for line in TERMS.open(encoding="utf-8"):
        t = json.loads(line)
        if t.get("domain") != "symptom":
            continue
        c = (t.get("canonical") or "").strip()
        if c:
            _CANON.add(c)
            for s in [c] + list(t.get("aliases") or []) + list(t.get("colloquial") or []):
                s = (s or "").strip()
                if s:
                    _ALIAS.setdefault(s, c)


def enabled():
    return os.environ.get("ZHENGLIU_SEMANTIC_FALLBACK", "0") == "1"


def available(timeout=1.5):
    try:
        with urllib.request.urlopen(f"{HOST}/api/tags", timeout=timeout) as r:
            return r.status == 200
    except (urllib.error.URLError, OSError, ValueError):
        return False


def _pick(values):
    _load_terms()
    out = []
    for v in values or []:
        v = (v or "").strip()
        if not v:
            continue
        c = v if v in _CANON else _ALIAS.get(v)
        if c and c not in out:
            out.append(c)
    return out


def analyze(text, timeout=15):
    """返回 {in_tcm_domain, symptoms, negated, confidence, model} 或 None。"""
    if not enabled() or not available():
        return None
    _load_terms()
    vocab = "、".join(sorted(_CANON))
    prompt = (
        "你是中医文献检索的实体归一助手。只做一件事：把用户口语里的症状，"
        "映射到给定症状词表中的标准词。不要诊断、不要开方、不要解释。\n"
        f"症状词表：{vocab}\n"
        "规则：\n"
        "1. 只输出 JSON：{\"in_tcm_domain\":true/false,"
        "\"symptoms\":[],\"negated\":[],\"surfaces\":{},\"confidence\":0-1}\n"
        "2. symptoms/negated 只能从词表里选；口语、错别字、近义说法可映射；"
        "无法确定就留空，不要猜。\n"
        "3. 用户明确否定的症状放 negated（如「不是胸口疼」「没有盗汗」「不发烧」）。\n"
        "4. 与中医/身体不适无关（天气、菜谱等）输出 in_tcm_domain=false。\n"
        "5. surfaces 是「规范词 → 原文里的说法」，例如 "
        "{\"乏力\":\"不得劲\",\"头痛\":\"头有点疼\"}；原文没有就不写。\n"
        "6. 示例：{\"in_tcm_domain\":true,\"symptoms\":[\"乏力\",\"失眠\"],"
        "\"negated\":[\"发热\"],\"surfaces\":{\"乏力\":\"不得劲\"},\"confidence\":0.9}；"
        "「不得劲」可映射乏力，「睡不好/睡不着」可映射失眠。"
    )
    body = json.dumps({
        "model": MODEL,
        "messages": [{"role": "system", "content": prompt},
                     {"role": "user", "content": text}],
        "stream": False,
        "think": False,
        "format": "json",
        "keep_alive": "5m",
        "options": {"temperature": 0, "num_ctx": 4096},
    }).encode()
    req = urllib.request.Request(
        f"{HOST}/api/chat", data=body,
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode())
        obj = json.loads((data.get("message") or {}).get("content") or "{}")
    except Exception:
        return None
    if not isinstance(obj, dict):
        return None
    syms = _pick(obj.get("symptoms"))
    neg = _pick(obj.get("negated"))
    if not syms and not neg:
        return None
    surfaces = {}
    raw_surfaces = obj.get("surfaces")
    if isinstance(raw_surfaces, dict):
        for k, v in raw_surfaces.items():
            if k in syms and isinstance(v, str) and v.strip():
                surfaces[k] = v.strip()
    return {
        "in_tcm_domain": bool(obj.get("in_tcm_domain", True)),
        "symptoms": syms,
        "negated": neg,
        "surfaces": surfaces,
        "confidence": obj.get("confidence"),
        "model": MODEL,
    }
