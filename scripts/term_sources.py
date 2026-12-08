# -*- coding: utf-8 -*-
"""词表来源元数据：为每条 term 标注 manual / alias_manual / extended。

只写旁路文件 data/04_terms/term_sources.json，不改 terms.jsonl，
避免覆盖业务数据；加载方可按需合并。

CLI:
    python scripts/term_sources.py build
    python scripts/term_sources.py stats
"""
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TERMS = ROOT / "data" / "04_terms" / "terms.jsonl"
OUT = ROOT / "data" / "04_terms" / "term_sources.json"
PDF = Path(os.environ.get(
    "ZHENGLIU_MANUAL_PDF",
    ROOT / "docs" / "中医医疗技术手册2026.pdf"))


def _manual_text():
    import pymupdf
    if not PDF.exists():
        raise SystemExit(f"未找到手册 PDF：{PDF}；用 ZHENGLIU_MANUAL_PDF 指定路径。")
    doc = pymupdf.open(str(PDF))
    try:
        return "\n".join(p.get_text() for p in doc)
    finally:
        doc.close()


def build():
    full = _manual_text()
    mapping, stat = {}, {}
    for line in TERMS.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        t = json.loads(line)
        tid, c = t.get("term_id"), (t.get("canonical") or "").strip()
        if not tid or not c:
            continue
        aliases = [a for a in (t.get("aliases") or []) if a]
        if c in full:
            src = "manual"
        elif any(a in full for a in aliases):
            src = "alias_manual"
        else:
            src = "extended"
        mapping[tid] = src
        stat[src] = stat.get(src, 0) + 1
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(mapping, ensure_ascii=False, indent=1), encoding="utf-8")
    total = sum(stat.values())
    print(f"写入 {total} 条 -> {OUT}")
    for k in ("manual", "alias_manual", "extended"):
        n = stat.get(k, 0)
        print(f"  {k:<13} {n:>5}  {n / total:.1%}" if total else f"  {k:<13} {n}")
    return mapping


def stats():
    m = json.loads(OUT.read_text(encoding="utf-8"))
    out = {}
    for v in m.values():
        out[v] = out.get(v, 0) + 1
    print(json.dumps({"total": len(m), **out}, ensure_ascii=False))


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "build"
    (stats if cmd == "stats" else build)()
