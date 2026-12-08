# -*- coding: utf-8 -*-
"""store_db.py —— 主存库第一步（A 方案）

定位：
  jsonl / manifest 仍是当前事实源；本模块把现有数据灌入一个 SQLite 主存库
  （data/03_cir/store.db），用于验证表结构、数据完整性与后续事务化改造。
  本步不改任何写入链路，现有 publish/archive/restore 行为完全不变。

表：
  documents  资料登记（内置源按 jsonl 文件登记，上传按 manifest 登记）
  versions   每份资料的版本清单（内置源无版本，留空）
  records    记录主表（payload 为完整记录 JSON）
  record_terms 实体行（clinical 展平，与 records_index 口径一致）
  events     事件表（预留，第一步不灌）

用法：
    python scripts/store_db.py --build    重建主存库
    python scripts/store_db.py --show     查看计数
    python scripts/store_db.py --verify   与 jsonl/manifest 对照校验
"""
import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

ROOT = Path(__file__).resolve().parents[1]
STORE = ROOT / "data" / "03_cir" / "store.db"

SCHEMA = """
CREATE TABLE documents(
    doc_id TEXT PRIMARY KEY,
    title TEXT,
    layer TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    format TEXT,
    created_at TEXT,
    updated_at TEXT,
    current_version TEXT,
    record_count INTEGER,
    types TEXT
);
CREATE TABLE versions(
    doc_id TEXT NOT NULL,
    version TEXT NOT NULL,
    sha256 TEXT,
    record_count INTEGER,
    filename TEXT,
    created_at TEXT,
    PRIMARY KEY(doc_id, version)
);
CREATE TABLE records(
    record_id TEXT PRIMARY KEY,
    doc_id TEXT,
    record_type TEXT,
    origin TEXT NOT NULL,
    version TEXT,
    payload TEXT NOT NULL
);
CREATE INDEX idx_store_records_doc ON records(doc_id);
CREATE INDEX idx_store_records_type ON records(record_type);
CREATE TABLE record_terms(
    record_id TEXT NOT NULL,
    term_id TEXT NOT NULL,
    field TEXT NOT NULL,
    origin TEXT NOT NULL,
    PRIMARY KEY(record_id, term_id, field)
);
CREATE INDEX idx_store_terms_term ON record_terms(term_id);
CREATE TABLE events(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    action TEXT NOT NULL,
    doc_id TEXT,
    at TEXT,
    detail TEXT
);
"""

_FIELD_MAP = {"disease": "disease", "symptoms": "symptom",
              "syndrome": "syndrome", "points": "point"}


def _insert_terms(con, record, origin):
    rid = record.get("record_id")
    if not rid:
        return
    clinical = record.get("clinical") or {}
    for key, field in _FIELD_MAP.items():
        for tid in (clinical.get(key) or []):
            if tid:
                con.execute(
                    "INSERT OR IGNORE INTO record_terms"
                    "(record_id,term_id,field,origin) VALUES(?,?,?,?)",
                    (rid, tid, field, origin))


def _insert_record(con, record, record_type, origin, doc_id, version):
    rid = record.get("record_id")
    if not rid:
        return False
    con.execute(
        "INSERT OR REPLACE INTO records"
        "(record_id,doc_id,record_type,origin,version,payload)"
        " VALUES(?,?,?,?,?,?)",
        (rid, doc_id or (record.get("source") or {}).get("doc_id") or "",
         record_type or "", origin, version,
         json.dumps(record, ensure_ascii=False)))
    _insert_terms(con, record, origin)
    return True


def build():
    """从 jsonl + manifest 重建主存库；临时文件写完后原子替换。"""
    import data_admin
    import search
    STORE.parent.mkdir(parents=True, exist_ok=True)
    tmp = STORE.with_name(f"{STORE.name}.{os.getpid()}.tmp")
    if tmp.exists():
        try:
            tmp.unlink()
        except OSError:
            pass
    con = sqlite3.connect(tmp)
    stats = {"builtin_docs": 0, "builtin_records": 0,
             "managed_docs": 0, "managed_records": 0, "versions": 0, "terms": 0}
    try:
        con.executescript(SCHEMA)
        # 1) 内置源：每个 jsonl 文件登记为一份 document
        for rt, p in search.FILES.items():
            p = Path(p)
            if not p.exists():
                continue
            doc_id = f"builtin:{p.stem}"
            n = 0
            for line in p.open(encoding="utf-8"):
                if not line.strip():
                    continue
                r = json.loads(line)
                if r.get("variant_of"):
                    continue
                if _insert_record(con, r, rt, "builtin", doc_id, ""):
                    n += 1
            con.execute(
                "INSERT OR REPLACE INTO documents"
                "(doc_id,title,layer,status,format,created_at,updated_at,current_version,record_count,types)"
                " VALUES(?,?,?,?,?,?,?,?,?,?)",
                (doc_id, p.name, "builtin", "active", p.suffix.lstrip("."), "", "",
                 "", n, json.dumps({rt: n}, ensure_ascii=False)))
            stats["builtin_docs"] += 1
            stats["builtin_records"] += n
        # 2) 上传资料：按 manifest 登记 documents / versions / records
        for m in data_admin.list_datasets():
            doc_id = m.get("doc_id")
            if not doc_id:
                continue
            man = data_admin._read_manifest(doc_id)
            if not man:
                continue
            types = man.get("types")
            con.execute(
                "INSERT OR REPLACE INTO documents"
                "(doc_id,title,layer,status,format,created_at,updated_at,current_version,record_count,types)"
                " VALUES(?,?,?,?,?,?,?,?,?,?)",
                (doc_id, man.get("title") or doc_id, man.get("layer") or "managed",
                 "active", man.get("format") or "", man.get("created_at") or "",
                 man.get("updated_at") or "", man.get("current_version") or "",
                 int(man.get("record_count") or 0),
                 json.dumps(types or {}, ensure_ascii=False)))
            for v in (man.get("versions") or []):
                con.execute(
                    "INSERT OR REPLACE INTO versions"
                    "(doc_id,version,sha256,record_count,filename,created_at)"
                    " VALUES(?,?,?,?,?,?)",
                    (doc_id, v.get("version") or "", v.get("sha256") or "",
                     int(v.get("record_count") or 0), v.get("filename") or "",
                     v.get("created_at") or ""))
                stats["versions"] += 1
            rp = data_admin._current_records_path(man)
            n = 0
            if rp and Path(rp).exists():
                for r in data_admin._load_jsonl(rp):
                    if _insert_record(con, r, r.get("record_type"), "managed",
                                      doc_id, man.get("current_version") or ""):
                        n += 1
            stats["managed_docs"] += 1
            stats["managed_records"] += n
        stats["terms"] = con.execute(
            "SELECT COUNT(*) FROM record_terms").fetchone()[0]
        con.commit()
    finally:
        con.close()
    os.replace(tmp, STORE)
    stats["db"] = str(STORE)
    stats["built_at"] = datetime.now().isoformat(timespec="seconds")
    return stats


def _connect():
    if not STORE.exists():
        return None
    try:
        return sqlite3.connect(str(STORE))
    except Exception:
        return None


def show():
    con = _connect()
    if con is None:
        return {"ok": False, "error": "store.db 不存在，请先 --build"}
    try:
        return {
            "ok": True,
            "db": str(STORE),
            "documents": con.execute("SELECT COUNT(*) FROM documents").fetchone()[0],
            "versions": con.execute("SELECT COUNT(*) FROM versions").fetchone()[0],
            "records": con.execute("SELECT COUNT(*) FROM records").fetchone()[0],
            "records_by_origin": dict(con.execute(
                "SELECT origin, COUNT(*) FROM records GROUP BY origin").fetchall()),
            "records_by_type": dict(con.execute(
                "SELECT record_type, COUNT(*) FROM records GROUP BY record_type"
                " ORDER BY record_type").fetchall()),
            "terms": con.execute("SELECT COUNT(*) FROM record_terms").fetchone()[0],
        }
    finally:
        con.close()


def sync_doc(doc_id):
    """把一个资料的最新状态同步进 store.db（单事务，供 publish 双写）。"""
    import data_admin
    man = data_admin._read_manifest(doc_id)
    if not man:
        return {"ok": False, "error": "manifest 不存在"}
    if not STORE.exists():
        return {"ok": False, "error": "store.db 不存在，请先 --build"}
    con = sqlite3.connect(str(STORE))
    try:
        con.execute("BEGIN")
        con.execute(
            "INSERT OR REPLACE INTO documents"
            "(doc_id,title,layer,status,format,created_at,updated_at,current_version,record_count,types)"
            " VALUES(?,?,?,?,?,?,?,?,?,?)",
            (doc_id, man.get("title") or doc_id, man.get("layer") or "managed",
             "active", man.get("format") or "", man.get("created_at") or "",
             man.get("updated_at") or "", man.get("current_version") or "",
             int(man.get("record_count") or 0),
             json.dumps(man.get("types") or {}, ensure_ascii=False)))
        con.execute("DELETE FROM versions WHERE doc_id=?", (doc_id,))
        for v in (man.get("versions") or []):
            con.execute(
                "INSERT OR REPLACE INTO versions"
                "(doc_id,version,sha256,record_count,filename,created_at)"
                " VALUES(?,?,?,?,?,?)",
                (doc_id, v.get("version") or "", v.get("sha256") or "",
                 int(v.get("record_count") or 0), v.get("filename") or "",
                 v.get("created_at") or ""))
        con.execute(
            "DELETE FROM record_terms WHERE record_id IN"
            " (SELECT record_id FROM records WHERE doc_id=?)", (doc_id,))
        con.execute("DELETE FROM records WHERE doc_id=?", (doc_id,))
        rp = data_admin._current_records_path(man)
        n = 0
        if rp and Path(rp).exists():
            for r in data_admin._load_jsonl(rp):
                if _insert_record(con, r, r.get("record_type"), "managed",
                                  doc_id, man.get("current_version") or ""):
                    n += 1
        con.commit()
        return {"ok": True, "doc_id": doc_id, "records": n}
    except Exception as e:
        con.rollback()
        return {"ok": False, "error": f"{type(e).__name__}: {e}"}
    finally:
        con.close()


def load_managed(scope, types=None):
    """从主存库读上传资料的当前版本记录。

    返回 dict[record_type] -> list[record]；库不可用时返回 None（调用方回退）。
    """
    if not scope:
        return {}
    con = _connect()
    if con is None:
        return None
    try:
        marks = ",".join("?" * len(scope))
        cur = con.execute(
            "SELECT doc_id, current_version FROM documents"
            f" WHERE status='active' AND layer<>'builtin' AND doc_id IN ({marks})",
            tuple(scope)).fetchall()
        if not cur:
            return {}
        out = {}
        for doc_id, ver in cur:
            for rt, payload in con.execute(
                    "SELECT record_type, payload FROM records"
                    " WHERE doc_id=? AND version=?", (doc_id, ver or "")):
                rt = rt or ""
                # 与 records_index.fetch_managed / data_admin.managed_records 同口径：
                # 医案属经验层，types 未显式指定时不进默认检索
                if rt == "case" and not types:
                    continue
                out.setdefault(rt, []).append(json.loads(payload))
        if types:
            out = {k: v for k, v in out.items() if k in types}
        return out
    except Exception:
        return None
    finally:
        con.close()


def mark_archived(doc_id):
    """归档：标记状态，记录保留（历史完整，不再参与 active 校验）。"""
    con = _connect()
    if con is None:
        return {"ok": False, "error": "store.db 不存在"}
    try:
        con.execute("UPDATE documents SET status='archived', updated_at=?"
                    " WHERE doc_id=?",
                    (datetime.now().isoformat(timespec="seconds"), doc_id))
        con.commit()
        return {"ok": True, "doc_id": doc_id}
    finally:
        con.close()


def drop_doc(doc_id):
    """彻底删除：清掉该资料在主存库中的全部痕迹。"""
    con = _connect()
    if con is None:
        return {"ok": False, "error": "store.db 不存在"}
    try:
        con.execute("BEGIN")
        con.execute("DELETE FROM record_terms WHERE record_id IN"
                    " (SELECT record_id FROM records WHERE doc_id=?)", (doc_id,))
        con.execute("DELETE FROM records WHERE doc_id=?", (doc_id,))
        con.execute("DELETE FROM versions WHERE doc_id=?", (doc_id,))
        con.execute("DELETE FROM documents WHERE doc_id=?", (doc_id,))
        con.commit()
        return {"ok": True, "doc_id": doc_id}
    except Exception as e:
        con.rollback()
        return {"ok": False, "error": str(e)}
    finally:
        con.close()


def verify():
    """与 jsonl / manifest 逐项对照：记录数、record_id 集合、版本数。"""
    import data_admin
    import search
    con = _connect()
    if con is None:
        return {"ok": False, "error": "store.db 不存在，请先 --build"}
    problems = []
    try:
        # 内置：每份源文件的 record_id 集合
        for rt, p in search.FILES.items():
            p = Path(p)
            if not p.exists():
                continue
            doc_id = f"builtin:{p.stem}"
            disk = set()
            for line in p.open(encoding="utf-8"):
                if not line.strip():
                    continue
                r = json.loads(line)
                if r.get("variant_of"):
                    continue
                if r.get("record_id"):
                    disk.add(r["record_id"])
            db = {x[0] for x in con.execute(
                "SELECT record_id FROM records WHERE doc_id=?", (doc_id,))}
            if disk != db:
                problems.append(f"{doc_id}: 记录ID差异 disk={len(disk)} db={len(db)}")
        # 上传：当前版本记录 ID 集合 + 版本数
        for m in data_admin.list_datasets():
            doc_id = m.get("doc_id")
            man = data_admin._read_manifest(doc_id) if doc_id else None
            if not man:
                continue
            rp = data_admin._current_records_path(man)
            disk = {r.get("record_id") for r in data_admin._load_jsonl(rp)} if rp else set()
            db = {x[0] for x in con.execute(
                "SELECT record_id FROM records WHERE doc_id=?", (doc_id,))}
            if disk != db:
                problems.append(f"{doc_id}: 记录ID差异 disk={len(disk)} db={len(db)}")
            v_db = con.execute(
                "SELECT COUNT(*) FROM versions WHERE doc_id=?", (doc_id,)).fetchone()[0]
            v_man = len(man.get("versions") or [])
            if v_db != v_man:
                problems.append(f"{doc_id}: 版本数差异 manifest={v_man} db={v_db}")
        # 实体行：与 clinical 展平口径对照
        disk_terms = 0
        for rt, p in search.FILES.items():
            p = Path(p)
            if not p.exists():
                continue
            for line in p.open(encoding="utf-8"):
                if not line.strip():
                    continue
                r = json.loads(line)
                if r.get("variant_of"):
                    continue
                c = r.get("clinical") or {}
                for key in _FIELD_MAP:
                    disk_terms += len({t for t in (c.get(key) or []) if t})
        for m in data_admin.list_datasets():
            man = data_admin._read_manifest(m["doc_id"]) if m.get("doc_id") else None
            if not man:
                continue
            rp = data_admin._current_records_path(man)
            if not rp:
                continue
            for r in data_admin._load_jsonl(rp):
                c = r.get("clinical") or {}
                for key in _FIELD_MAP:
                    disk_terms += len({t for t in (c.get(key) or []) if t})
        db_terms = con.execute(
            "SELECT COUNT(*) FROM record_terms WHERE record_id IN"
            " (SELECT record_id FROM records WHERE doc_id IN"
            "  (SELECT doc_id FROM documents WHERE status='active'))").fetchone()[0]
        if disk_terms != db_terms:
            problems.append(f"实体行差异: 期望 {disk_terms} 实际 {db_terms}")
        return {"ok": not problems, "problems": problems,
                "archived_docs_in_db": con.execute(
                    "SELECT COUNT(*) FROM documents WHERE status='archived'").fetchone()[0],
                "checked": {"builtin_sources": len(search.FILES),
                            "managed_docs": len(data_admin.list_datasets())}}
    finally:
        con.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--build", action="store_true")
    ap.add_argument("--show", action="store_true")
    ap.add_argument("--verify", action="store_true")
    a = ap.parse_args()
    if a.build:
        print(json.dumps(build(), ensure_ascii=False))
    elif a.verify:
        print(json.dumps(verify(), ensure_ascii=False, indent=1))
    else:
        print(json.dumps(show(), ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
