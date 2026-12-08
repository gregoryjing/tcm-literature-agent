# -*- coding: utf-8 -*-
"""ontology.py —— 上传数据的最低限度本体校验

只校验“记录类型是否注册、必填字段是否存在”，不做语义正确性判断；
完整的手册→schema/LLM 抽取仍在后续阶段。缺失注册表时给明确错误。
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FILE = ROOT / "config" / "ontology.json"


def load():
    if not FILE.exists():
        try:
            import build_ontology
            build_ontology.build()
        except Exception:
            return {}
    return json.loads(FILE.read_text(encoding="utf-8"))


def _get(rec, path):
    cur = rec
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def validate(records):
    data = load()
    types = data.get("record_types") or {}
    if not types:
        raise ValueError("缺少 config/ontology.json，无法校验上传记录")
    for r in records:
        rt = r.get("record_type")
        if rt not in types:
            raise ValueError(f"未注册的记录类型：{rt}")
        for req in types[rt].get("required") or []:
            val = _get(r, req)
            if val in (None, "", [], {}):
                raise ValueError(f"{r.get('record_id', '?')} 缺少必填字段 {req}")
    return True
