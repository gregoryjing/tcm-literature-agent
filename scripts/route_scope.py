# -*- coding: utf-8 -*-
"""集合级检索收窄：记录集合标签 + 收窄过滤 + 零命中回退。

标签存 data/05_external/record_sets.json（record_id -> set_id），不覆盖业务数据。
开关：ZHENGLIU_ROUTE_SCOPE=1 启用；默认关闭，避免未验证前改变排序。

CLI:
    python scripts/route_scope.py tag
"""
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAP = ROOT / "data" / "05_external" / "record_sets.json"
DATASETS = ROOT / "data" / "datasets"

_MAP = None


def enabled():
    return os.environ.get("ZHENGLIU_ROUTE_SCOPE", "0") == "1"


def _load_map():
    global _MAP
    if _MAP is None:
        try:
            _MAP = json.loads(MAP.read_text(encoding="utf-8"))
        except Exception:
            _MAP = {}
    return _MAP


def _text_of(rec):
    parts = [str(rec.get("title") or "")]
    c = rec.get("clinical") or {}
    if isinstance(c, dict):
        for k in ("disease", "symptoms", "syndrome", "points", "chief_complaint"):
            v = c.get(k)
            if isinstance(v, list):
                parts += [str(x) for x in v if isinstance(x, str)]
            elif isinstance(v, str):
                parts.append(v)
        surfaces = c.get("symptom_surfaces")
        if isinstance(surfaces, list):
            parts += [str(x) for x in surfaces if isinstance(x, str)]
    b = rec.get("body") or {}
    if isinstance(b, dict):
        for k in ("text", "composition", "plan_raw", "unparsed"):
            v = b.get(k)
            if isinstance(v, str):
                parts.append(v[:200])
            elif isinstance(v, list):
                parts += [str(x)[:40] for x in v[:6]]
    return " ".join(parts)[:600]


def tag(verbose=True):
    """扫描所有资料记录，生成 record_id -> set_id 映射。"""
    import route_catalog as RC
    mapping, total = {}, 0
    for rj in DATASETS.glob("*/versions/*/records.jsonl"):
        for line in rj.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue
            rid = rec.get("record_id") or rec.get("id")
            if not rid:
                continue
            total += 1
            try:
                r = RC.route(_text_of(rec))
                top = (r or {}).get("top") or []
                if top and not r.get("fallback"):
                    mapping[rid] = top[0].get("id")
            except Exception:
                pass
    MAP.parent.mkdir(parents=True, exist_ok=True)
    MAP.write_text(json.dumps(mapping, ensure_ascii=False, indent=1), encoding="utf-8")
    global _MAP
    _MAP = mapping
    if verbose:
        print(f"打标 {len(mapping)} / {total} 条 -> {MAP}")
    return mapping


def filter_records(recs, query, scope):
    """按查询路由结果收窄记录；收窄后为空则原样返回（回退全量）。"""
    if not enabled() or not recs:
        return recs
    try:
        import route_catalog as RC
        r = RC.route(query)
        if not r or r.get("fallback"):
            return recs
        top = r.get("top") or []
        if not top:
            return recs
        keep = {top[0].get("id")}
        # 次集合分数接近时一并保留，降低路由误差
        if len(top) > 1 and (top[0].get("score", 0) - top[1].get("score", 0)) < 0.05:
            keep.add(top[1].get("id"))
        mapping = _load_map()
        narrowed, kept = {}, 0
        for rt, rows in recs.items():
            out = []
            for row in rows:
                rid = row.get("record_id") or row.get("id")
                sid = mapping.get(rid) if rid else None
                if sid is None or sid in keep:
                    out.append(row)
                    kept += 1
            if out:
                narrowed[rt] = out
        if kept == 0:
            return recs
        return narrowed
    except Exception:
        return recs


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "tag"
    if cmd == "tag":
        tag()
    else:
        print(json.dumps(_load_map(), ensure_ascii=False, indent=1))
