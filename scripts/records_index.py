# -*- coding: utf-8 -*-
"""records_index.py —— 检索读索引（W6 第一步）

定位：
  jsonl 与 datasets/manifest 仍是事实源；本模块只生成一个可随时重建的
  SQLite 读索引，让 search.load 不再每次请求全量读取 jsonl。对外 API、
  记录结构与检索排序完全不变。

边界（第一步）：
  - 只做读索引，不切主存；删除索引后 search 自动回退 jsonl 读取路径
  - documents/versions 继续由 docs_db 与 manifest 承担
  - record_terms 表等到主存切换时再落，当前检索不依赖它

用法：
    python scripts/records_index.py --build
    python scripts/records_index.py --show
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
DB = ROOT / "data" / "03_cir" / "records_index.db"

SCHEMA = """
CREATE TABLE records(
    seq INTEGER PRIMARY KEY,
    record_id TEXT NOT NULL,
    record_type TEXT NOT NULL,
    doc_id TEXT,
    origin TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE INDEX idx_records_type ON records(record_type);
CREATE INDEX idx_records_doc ON records(doc_id);
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE record_terms(
    record_id TEXT NOT NULL,
    term_id TEXT NOT NULL,
    field TEXT NOT NULL,
    origin TEXT NOT NULL,
    PRIMARY KEY(record_id, term_id, field)
);
CREATE INDEX idx_rt_term ON record_terms(term_id);
CREATE INDEX idx_rt_record ON record_terms(record_id);
"""

# clinical 的键 → 规范域（term 的 domain 用单数）
_FIELD_MAP = {"disease": "disease", "symptoms": "symptom",
              "syndrome": "syndrome", "points": "point"}


def _stat(path):
    try:
        st = Path(path).stat()
        return [st.st_mtime_ns, st.st_size]
    except Exception:
        return [None, None]


def fingerprint():
    """源文件/上传版本的轻量指纹：任一变化就重建索引。"""
    import data_admin
    import search
    builtin = []
    for rt, p in search.FILES.items():
        builtin.append([rt, Path(p).name, *_stat(p)])
    managed = []
    for m in data_admin.list_datasets():
        doc_id = m.get("doc_id")
        if not doc_id:
            continue
        manifest = data_admin._read_manifest(doc_id)
        mp = data_admin.DATASETS / doc_id / "manifest.json"
        rp = data_admin._current_records_path(manifest) if manifest else None
        managed.append([doc_id, _stat(mp), _stat(rp) if rp else [None, None]])
    managed.sort(key=lambda x: x[0])
    return json.dumps({"v": 3, "builtin": builtin, "managed": managed},
                      ensure_ascii=False, sort_keys=True)


def _insert(con, seq, record, record_type, origin):
    src = record.get("source") or {}
    con.execute(
        "INSERT INTO records(seq,record_id,record_type,doc_id,origin,payload)"
        " VALUES(?,?,?,?,?,?)",
        (seq, record.get("record_id") or f"{origin}-{seq}", record_type or "",
         src.get("doc_id") or "", origin,
         json.dumps(record, ensure_ascii=False)))


def _insert_terms(con, record, origin):
    """把 clinical 的实体列表展平进 record_terms（双边归一的落点）。"""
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


def build(fp=None):
    """从 jsonl + 上传版本重建索引；临时文件写完后原子替换。"""
    import data_admin
    import search
    fp = fp or fingerprint()
    DB.parent.mkdir(parents=True, exist_ok=True)
    tmp = DB.with_name(f"{DB.name}.{os.getpid()}.tmp")
    if tmp.exists():
        try:
            tmp.unlink()
        except OSError:
            pass
    con = sqlite3.connect(tmp)
    try:
        con.executescript(SCHEMA)
        seq = builtin = managed = 0
        df = {}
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
                seq += 1
                builtin += 1
                _insert(con, seq, r, rt, "builtin")
                _insert_terms(con, r, "builtin")
                c = r.get("clinical") or {}
                seen = (set(c.get("disease") or []) | set(c.get("symptoms") or [])
                        | set(c.get("syndrome") or [])
                        | set(c.get("points") or []))
                for tid in seen:
                    df[tid] = df.get(tid, 0) + 1
        for m in data_admin.list_datasets():
            manifest = data_admin._read_manifest(m["doc_id"])
            if not manifest:
                continue
            rp = data_admin._current_records_path(manifest)
            if not rp.exists():
                continue
            for r in data_admin._load_jsonl(rp):
                seq += 1
                managed += 1
                _insert(con, seq, r, r.get("record_type"), "managed")
                _insert_terms(con, r, "managed")
        con.execute("INSERT INTO meta VALUES(?,?)", ("fingerprint", fp))
        con.execute("INSERT INTO meta VALUES(?,?)", (
            "idf", json.dumps({"df": df, "n": builtin}, ensure_ascii=False)))
        con.execute("INSERT INTO meta VALUES(?,?)", (
            "counts", json.dumps({"builtin": builtin, "managed": managed,
                                  "total": seq}, ensure_ascii=False)))
        con.execute("INSERT INTO meta VALUES(?,?)", (
            "built_at", datetime.now().isoformat(timespec="seconds")))
        con.commit()
    finally:
        con.close()
    os.replace(tmp, DB)
    return {"db": str(DB), "builtin": builtin, "managed": managed,
            "total": seq}


def _meta(con, key):
    row = con.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row[0] if row else None


def ready():
    """返回已就绪的读连接；索引不可用时返回 None，由调用方回退 jsonl。"""
    try:
        fp = fingerprint()
    except Exception:
        return None
    try:
        if DB.exists():
            con = sqlite3.connect(str(DB))
            try:
                if _meta(con, "fingerprint") == fp:
                    return con
            except Exception:
                pass
            con.close()
        build(fp)
        return sqlite3.connect(str(DB))
    except Exception:
        return None


def fetch_builtin(con, record_type, allowed=None, layers=None, layer_map=None):
    """按类型读内置记录；allowed=None 表示不限制 doc，空集表示一份都没选。"""
    if allowed is not None and not allowed:
        return []
    sql = ("SELECT payload FROM records"
           " WHERE origin='builtin' AND record_type=?")
    args = [record_type]
    if allowed is not None:
        docs = sorted(allowed)
        sql += " AND doc_id IN (" + ",".join("?" * len(docs)) + ")"
        args.extend(docs)
    sql += " ORDER BY seq"
    rows = [json.loads(x[0]) for x in con.execute(sql, args)]
    if layers:
        lm = layer_map or {}
        rows = [r for r in rows
                if lm.get((r.get("source") or {}).get("doc_id")) in layers]
    return rows


def fetch_managed(con, allowed, types=None):
    """按类型读上传记录；types 为空时与旧逻辑一致，默认排除 case。"""
    if allowed is None or not allowed:
        return {}
    docs = sorted(set(allowed))
    sql = ("SELECT payload FROM records"
           " WHERE origin='managed' AND doc_id IN ("
           + ",".join("?" * len(docs)) + ")")
    args = list(docs)
    if types:
        wanted = sorted(types)
        sql += " AND record_type IN (" + ",".join("?" * len(wanted)) + ")"
        args.extend(wanted)
    else:
        sql += " AND record_type != 'case'"
    sql += " ORDER BY seq"
    out = {}
    for (payload,) in con.execute(sql, args):
        r = json.loads(payload)
        out.setdefault(r.get("record_type"), []).append(r)
    return out


def records_with_terms(term_ids):
    """返回含任一给定 term_id 的记录 ID 集合；索引不可用时返回 None（调用方回退遍历）。"""
    if not term_ids:
        return set()
    con = ready()
    if con is None:
        return None
    try:
        ids = list(term_ids)
        out = set()
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            sql = ("SELECT DISTINCT record_id FROM record_terms"
                   " WHERE term_id IN (" + ",".join("?" * len(chunk)) + ")")
            out.update(x[0] for x in con.execute(sql, chunk))
        return out
    except Exception:
        return None
    finally:
        con.close()


def idf():
    """返回内置记录的 (df, n)，与 search._idf 旧口径一致。"""
    con = ready()
    if con is None:
        return None
    try:
        raw = _meta(con, "idf")
        if not raw:
            return None
        data = json.loads(raw)
        return data.get("df") or {}, max(1, int(data.get("n") or 0))
    finally:
        con.close()


def stats():
    con = ready()
    if con is None:
        return {"ok": False, "error": "索引不可用"}
    try:
        counts = json.loads(_meta(con, "counts") or "{}")
        by_type = {rt: n for rt, n in con.execute(
            "SELECT record_type, COUNT(*) FROM records GROUP BY record_type"
            " ORDER BY record_type")}
        by_field = {f: n for f, n in con.execute(
            "SELECT field, COUNT(*) FROM record_terms GROUP BY field"
            " ORDER BY field")}
        terms_total = con.execute(
            "SELECT COUNT(*) FROM record_terms").fetchone()[0]
        return {"ok": True, "db": str(DB), "counts": counts,
                "by_type": by_type,
                "terms": {"total": terms_total, "by_field": by_field},
                "built_at": _meta(con, "built_at")}
    finally:
        con.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--build", action="store_true", help="强制重建索引")
    ap.add_argument("--show", action="store_true", help="查看索引统计（默认）")
    a = ap.parse_args()
    if a.build:
        print(json.dumps(build(), ensure_ascii=False))
    else:
        print(json.dumps(stats(), ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
