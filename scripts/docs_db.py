# -*- coding: utf-8 -*-
"""docs_db.py —— 4.1 文档登记表（第 0 步）

为什么需要它：范围过滤、增量入库、判重三件事都靠"这份文档是谁、什么版本、
包含哪些记录"。现在这些信息散在记录里（doc_id 就是文件名），一旦同一本书
再来一批，无法归并，也无法回答"这次只入库了前三章"。

设计取舍（与 4.1 一致，但按实际数据落地）：
  - sqlite 单文件，stdlib，零部署
  - doc_id 沿用现有文件名（不改记录，避免牵动检索与评测基线）
  - sha256 只在原件随包时填；缺原件的 3 份留空并标 `original_missing`
  - 增量批次写 `batches` 表，不覆盖历史

用法：
    python scripts/docs_db.py --build     # 从 CIR + 原件重建登记表
    python scripts/docs_db.py --show      # 看当前登记情况
"""
import argparse
import hashlib
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import archive_registry as AR

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "03_cir" / "docs.db"
CIR = ROOT / "data" / "03_cir"
RAW = ROOT / "docs" / "01_converted_docx"
MANAGED = ROOT / "data" / "datasets"

# 已知但原件不在包内的文档（记录在，原件缺）
KNOWN_META = {
    "中医医疗技术手册2026": {"format": "pdf", "pages": 639, "trust_level": "权威文献",
                              "structure_strength": "strong", "original_missing": 1},
    "国宝级老中医经验方400首": {"format": "docx", "trust_level": "专家署名",
                                  "structure_strength": "medium", "original_missing": 1},
    "大陆「国宝级」名老中医　秘方大公开（一）": {
        "format": "docx", "trust_level": "专家署名",
        "structure_strength": "medium", "original_missing": 1},
    "名老中医家传秘方精选，值得珍藏！": {"format": "docx", "trust_level": "专家署名",
                                            "structure_strength": "medium",
                                            "original_missing": 1},
    # 病证教材体例：来源/作者未标注，不猜；结构强度 strong 是实测（编号证型 + 固定锚点）
    "心系肝胆病证与心脑血管疾病": {"format": "docx", "trust_level": "未标注",
                                    "structure_strength": "strong"},
}


def _sha256(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _as_int(v, default=0):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def collect():
    """从 CIR 汇总每个 doc 的记录数与类型"""
    docs = {}

    def add(doc_id, rtype, n=1, variants=0, counted=True):
        d = docs.setdefault(doc_id, {"record_count": 0, "types": {}, "variants": 0})
        if counted:
            d["record_count"] += n
        d["types"][rtype] = d["types"].get(rtype, 0) + n
        d["variants"] += variants

    for line in (CIR / "formulas_dedup.jsonl").open(encoding="utf-8"):
        r = json.loads(line)
        if r.get("variant_of"):
            add(r["source"]["doc_id"], "formula", 0, 1)
        else:
            add(r["source"]["doc_id"], "formula")
    for line in (CIR / "techniques_linked.jsonl").open(encoding="utf-8"):
        r = json.loads(line)
        add(r["source"]["doc_id"], "technique")
    reg_path = CIR / "regimens.jsonl"
    if reg_path.exists():
        for line in reg_path.open(encoding="utf-8"):
            r = json.loads(line)
            # regimen 已三章全量接入且默认 ON，属于用户侧可命中；
            # record_count = formula+technique+regimen = 693+36 = 729。
            add(r["source"]["doc_id"], "regimen", 1, counted=True)
    # 上传数据：只从 manifest 汇总，不混进内置 CIR 文件
    for mp in sorted(MANAGED.glob("*/manifest.json")):
        try:
            m = json.loads(mp.read_text(encoding="utf-8"))
        except Exception:
            continue
        doc_id = m.get("doc_id")
        if not doc_id:
            continue
        d = docs.setdefault(doc_id, {"record_count": 0, "types": {},
                                     "variants": 0, "layer": "managed"})
        d["layer"] = "managed"
        d["manifest"] = m
        d["record_count"] = _as_int(m.get("record_count", 0))
        d["types"] = {k: _as_int(v) for k, v in (m.get("types") or {}).items()}
    return docs


def build():
    DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB)
    con.executescript("""
    CREATE TABLE IF NOT EXISTS docs(
        doc_id TEXT PRIMARY KEY,
        title TEXT, format TEXT, sha256 TEXT, pages INTEGER,
        author TEXT, provider TEXT, trust_level TEXT, structure_strength TEXT,
        layer TEXT, collection TEXT, ingest_seq INTEGER,
        record_count INTEGER, types TEXT, variants INTEGER,
        original_missing INTEGER, batches TEXT, updated_at TEXT,
        status TEXT, ingested_at TEXT, archived_at TEXT, restored_at TEXT,
        mark TEXT
    );
    CREATE TABLE IF NOT EXISTS batches(
        batch_id TEXT PRIMARY KEY, doc_id TEXT, range TEXT,
        ingested_at TEXT, entry_count INTEGER, status TEXT
    );
    """)
    cols = [r[1] for r in con.execute("PRAGMA table_info(docs)")]
    if "layer" not in cols:
        con.execute("ALTER TABLE docs ADD COLUMN layer TEXT")
    if "collection" not in cols:
        con.execute("ALTER TABLE docs ADD COLUMN collection TEXT")
    if "ingest_seq" not in cols:
        con.execute("ALTER TABLE docs ADD COLUMN ingest_seq INTEGER")
    for col in ("status", "ingested_at", "archived_at", "restored_at", "mark"):
        if col not in cols:
            con.execute(f"ALTER TABLE docs ADD COLUMN {col} TEXT")
    cols = {r[1] for r in con.execute("PRAGMA table_info(docs)")}
    docs = collect()
    # 删除已不存在的资料（上传数据被物理删除后，登记表不能留幽灵行）
    current = set(docs)
    for (doc_id,) in con.execute("SELECT doc_id FROM docs").fetchall():
        if doc_id not in current:
            con.execute("DELETE FROM docs WHERE doc_id=?", (doc_id,))
            con.execute("DELETE FROM batches WHERE doc_id=?", (doc_id,))
    now = datetime.now().isoformat(timespec="seconds")
    n = 0
    # 顺次入库序号：按 doc_id 排序固定下来，仅用于管理视图
    for seq, (doc_id, d) in enumerate(sorted(docs.items()), 1):
        meta = dict(KNOWN_META.get(doc_id, {}))
        managed = d.get("manifest") or {}
        raw = RAW / f"{doc_id}.docx"
        sha = _sha256(raw) if raw.exists() else None
        missing = int(meta.get("original_missing", 0) or (0 if raw.exists() else 1))
        if d.get("layer") == "managed" and managed:
            cur = next((v for v in managed.get("versions") or []
                        if v.get("version") == managed.get("current_version")), {})
            sha = cur.get("sha256")
            missing = 0
            meta.update({"format": managed.get("format") or "docx",
                         "trust_level": "上传数据", "provider": "本机上传",
                         "structure_strength": "medium", "collection": "上传数据"})
        # 批次实际入库数：包含 regimen；与 record_count（只算 formula+technique）分开
        entry_count = sum(d["types"].values())
        old = con.execute("SELECT batches, mark FROM docs WHERE doc_id=?", (doc_id,)).fetchone()
        batches = json.loads(old[0]) if old and old[0] else []
        mark = old[1] if old else None
        if not any(b.get("batch_id") == f"{doc_id}@initial" for b in batches):
            batches.append({"batch_id": f"{doc_id}@initial", "ingested_at": now,
                            "entry_count": entry_count, "status": "done"})
            con.execute(
                "INSERT OR REPLACE INTO batches VALUES(?,?,?,?,?,?)",
                (f"{doc_id}@initial", doc_id, "全文", now, entry_count, "done"))
        layer = d.get("layer") or "input"
        state = AR.status(doc_id)
        # 录入时间：沿用登记表里第一批次的时间；首次入库才写当前时间
        ingested_at = batches[0]["ingested_at"] if batches else now
        con.execute("""
            INSERT OR REPLACE INTO docs
            (doc_id,title,format,sha256,pages,author,provider,trust_level,
             structure_strength,record_count,types,variants,original_missing,batches,
             updated_at,layer,collection,ingest_seq,status,ingested_at,archived_at,restored_at,
             mark)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """, (doc_id, doc_id, meta.get("format", "docx"), sha,
              meta.get("pages"), meta.get("author"), meta.get("provider", "未标注"),
              meta.get("trust_level", "专家署名"),
              meta.get("structure_strength", "medium"),
              d["record_count"], json.dumps(d["types"], ensure_ascii=False),
              d["variants"], missing, json.dumps(batches, ensure_ascii=False), now,
              layer, meta.get("collection", "未归档"), seq,
              state, ingested_at, AR.archived_at(doc_id), AR.restored_at(doc_id),
              mark))
        n += 1
    con.commit()
    con.close()
    print(f"docs.db 已更新：{n} 份文档 -> {DB}")
    return 0


def doc_summary():
    """返回 [{doc_id, record_count, types, trust_level, ...}]；库不存在则空"""
    if not DB.exists():
        return []
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    rows = [dict(r) for r in con.execute(
        "SELECT * FROM docs ORDER BY record_count DESC")]
    con.close()
    for r in rows:
        r["record_count"] = _as_int(r.get("record_count"))
        r["variants"] = _as_int(r.get("variants"))
        r["original_missing"] = _as_int(r.get("original_missing"))
        r["ingest_seq"] = _as_int(r.get("ingest_seq"))
        r["types"] = json.loads(r.get("types") or "{}")
        r["status"] = r.get("status") or "active"
    return rows


def set_mark(doc_id, mark):
    """设置/清除资料标记（仅显示用，不改记录与 doc_id）。"""
    if not DB.exists():
        raise ValueError("登记表不存在")
    con = sqlite3.connect(DB)
    row = con.execute("SELECT doc_id FROM docs WHERE doc_id=?", (doc_id,)).fetchone()
    if not row:
        con.close()
        raise ValueError("资料不存在")
    con.execute("UPDATE docs SET mark=?, updated_at=? WHERE doc_id=?",
                (mark or None, datetime.now().isoformat(timespec="seconds"), doc_id))
    con.commit()
    con.close()
    return {"ok": True, "doc_id": doc_id, "mark": mark or ""}


def resolve_scope(scope):
    """把 UI 勾选解析成 doc_id 集合；支持 provider。

    未登记的 doc_id 原样保留——不能因为登记表没跟上就把用户的勾选当"全选"。
    库不存在返回 None，调用方回退到旧的字符串过滤。
    """
    if isinstance(scope, str):
        scope = [scope]
    if not scope:
        return set() if scope == [] else None
    if not DB.exists():
        return None
    docs = {d["doc_id"] for d in doc_summary()}
    out = set()
    for s in scope:
        # 只认"数据集 id"。真实录入里没有机构/合集信息，
        # 按 provider 展开会把"未标注"变成"全选"，是范围泄漏。
        out.add(s if s in docs else s)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--build", action="store_true")
    ap.add_argument("--show", action="store_true")
    a = ap.parse_args()
    if a.build:
        return build()
    rows = doc_summary()
    if not rows:
        print("docs.db 不存在，先跑 --build")
        return 1
    print(f"{'doc_id':38s}{'记录':>6s}{'类型':>16s}{'变体':>6s}{'缺原件':>7s}  {'层':9s}{'状态':8s}{'可信度':8s}{'结构':6s}sha256")
    for r in rows:
        types = ",".join(f"{k}:{v}" for k, v in sorted(r["types"].items()))
        print(f"{r['doc_id'][:38]:38s}{r['record_count']:>6d}{types:>16s}{r['variants']:>6d}"
              f"{r['original_missing']:>7d}  {r.get('layer') or '-':9s}{r.get('status') or '-':8s}"
              f"{r['trust_level'] or '-':8s}"
              f"{r['structure_strength'] or '-':6s}{(r['sha256'] or '-')[:10]}")
    total = sum(r["record_count"] for r in rows)
    reg = sum(r["types"].get("regimen", 0) for r in rows)
    print(f"\n合计 {len(rows)} 份，{total} 条记录"
          f"（formula+technique+regimen；其中 regimen {reg} 条，已计入用户侧可命中）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
