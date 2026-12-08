# -*- coding: utf-8 -*-
"""未落地查询日志：记录每次对话输入的检索结果与路由，供后续收窄检索评估。

存储用 SQLite（data/05_external/queries.db），只追加、不影响主流程；
写入失败一律静默，日志问题不能阻断对话。

CLI:
    python scripts/query_log.py summary [days]
    python scripts/query_log.py recent [limit]
"""
import json
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "data" / "05_external" / "queries.db"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS queries (
  id         INTEGER PRIMARY KEY AUTOINCREMENT,
  ts         TEXT NOT NULL,
  session_id TEXT,
  stage      TEXT,
  text       TEXT,
  route      TEXT,
  miss       INTEGER DEFAULT 0,
  corrected  INTEGER DEFAULT 0,
  semantic   TEXT
);
CREATE INDEX IF NOT EXISTS idx_queries_ts ON queries(ts);
CREATE INDEX IF NOT EXISTS idx_queries_miss ON queries(miss);
CREATE INDEX IF NOT EXISTS idx_queries_session ON queries(session_id);
"""


def _con():
    DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(DB), timeout=5)
    con.executescript(_SCHEMA)
    return con


def log(session_id, stage, text, route=None, miss=False, semantic=None):
    """写入一条记录；任何异常静默。"""
    try:
        con = _con()
        try:
            corrected = 0
            if stage == "describe":
                n = con.execute(
                    "SELECT COUNT(*) FROM queries WHERE session_id=? AND stage='describe'",
                    (session_id,)).fetchone()[0]
                corrected = 1 if n else 0
            con.execute(
                "INSERT INTO queries(ts,session_id,stage,text,route,miss,corrected,semantic)"
                " VALUES(?,?,?,?,?,?,?,?)",
                (time.strftime("%Y-%m-%d %H:%M:%S"), session_id, stage, text,
                 json.dumps(route, ensure_ascii=False) if route else None,
                 1 if miss else 0, corrected,
                 json.dumps(semantic, ensure_ascii=False) if semantic else None))
            con.commit()
        finally:
            con.close()
    except Exception:
        pass


def summary(days=7):
    since = time.strftime("%Y-%m-%d %H:%M:%S",
                          time.localtime(time.time() - days * 86400))
    con = _con()
    try:
        total = con.execute("SELECT COUNT(*) FROM queries WHERE ts>=?", (since,)).fetchone()[0]
        miss = con.execute("SELECT COUNT(*) FROM queries WHERE ts>=? AND miss=1",
                           (since,)).fetchone()[0]
        corr = con.execute("SELECT COUNT(*) FROM queries WHERE ts>=? AND corrected=1",
                           (since,)).fetchone()[0]
        rows = con.execute("SELECT route FROM queries WHERE ts>=? AND route IS NOT NULL",
                           (since,)).fetchall()
    finally:
        con.close()
    fb = 0
    sets = {}
    for (raw,) in rows:
        try:
            r = json.loads(raw)
        except Exception:
            continue
        if r.get("fallback"):
            fb += 1
        for x in (r.get("top") or [])[:1]:
            n = x.get("name")
            if n:
                sets[n] = sets.get(n, 0) + 1
    return {"days": days, "total": total, "miss": miss,
            "miss_rate": round(miss / total, 3) if total else 0,
            "route_fallback": fb,
            "fallback_rate": round(fb / total, 3) if total else 0,
            "corrected": corr,
            "corrected_rate": round(corr / total, 3) if total else 0,
            "top_sets": sorted(sets.items(), key=lambda x: -x[1])[:8]}


def recent(limit=20):
    con = _con()
    try:
        return con.execute(
            "SELECT ts,text,route,miss FROM queries WHERE miss=1"
            " ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    finally:
        con.close()


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "summary"
    if cmd == "recent":
        for ts, text, route, _ in recent(int(sys.argv[2]) if len(sys.argv) > 2 else 20):
            names = []
            try:
                names = [x.get("name") for x in (json.loads(route or "{}").get("top") or [])][:2]
            except Exception:
                pass
            print(f"{ts}  {text}  路由={names}")
    else:
        print(json.dumps(summary(int(sys.argv[2]) if len(sys.argv) > 2 else 7),
                         ensure_ascii=False, indent=1))
