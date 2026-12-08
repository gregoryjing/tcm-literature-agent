# -*- coding: utf-8 -*-
"""web_store.py —— Web 端会话与消息持久化（SQLite，stdlib）

只服务 Web 层，不碰 CIR / docs.db / 检索基线。

设计取舍：
  - 会话状态整包存 JSON（slots/stage/scope/history 都是 JSON 安全类型），
    这样重启后能接着上一轮槽位继续问，而不是只回看文字；
  - 消息单独一张表，按 id 递增，侧栏与转录都靠它；
  - 生效数据集单独一个 JSON 文件，开发端写、用户端读，默认全部录入层；
  - 不做账号与权限：本机单用户演示，路由分层不等于权限隔离。

用法：
    python scripts/web_store.py --show          # 看会话与生效数据集
    python scripts/web_store.py --active        # 看当前生效范围
"""
import argparse
import json
import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB_DIR = ROOT / "data" / "06_web"
DB = WEB_DIR / "web.db"
ACTIVE = WEB_DIR / "active_scope.json"
RUNTIME = WEB_DIR / "runtime.json"

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions(
    session_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    state_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS messages(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    role TEXT NOT NULL,
    kind TEXT NOT NULL,
    text TEXT,
    payload_json TEXT,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, id);
"""


@contextmanager
def _conn():
    """用完就关：Windows 上不关连接会让临时目录删不掉。"""
    DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    try:
        yield con
        con.commit()
    finally:
        con.close()


def init():
    with _conn() as con:
        con.executescript(SCHEMA)


# ── 会话 ────────────────────────────────────────────────

def save_state(s, title=None):
    """整包保存会话状态；已有标题不会被空标题覆盖。"""
    init()
    sid = s["session_id"]
    now = time.time()
    state = json.dumps(s, ensure_ascii=False)
    with _conn() as con:
        row = con.execute(
            "SELECT title FROM sessions WHERE session_id=?", (sid,)).fetchone()
        if row:
            con.execute(
                "UPDATE sessions SET state_json=?, updated_at=?, title=? WHERE session_id=?",
                (state, now, (title or row["title"]), sid))
        else:
            con.execute(
                "INSERT INTO sessions(session_id,title,created_at,updated_at,state_json)"
                " VALUES(?,?,?,?,?)",
                (sid, title or "新对话", now, now, state))


def load_state(sid):
    init()
    with _conn() as con:
        row = con.execute(
            "SELECT state_json FROM sessions WHERE session_id=?", (sid,)).fetchone()
    return json.loads(row["state_json"]) if row else None


def list_sessions():
    init()
    with _conn() as con:
        rows = con.execute("""
            SELECT s.session_id, s.title, s.created_at, s.updated_at,
                   (SELECT COUNT(*) FROM messages m WHERE m.session_id=s.session_id) AS n,
                   (SELECT text FROM messages m WHERE m.session_id=s.session_id
                     ORDER BY m.id DESC LIMIT 1) AS last_text
            FROM sessions s
            ORDER BY s.updated_at DESC
        """).fetchall()
    return [{
        "session_id": r["session_id"],
        "title": r["title"],
        "created_at": r["created_at"],
        "updated_at": r["updated_at"],
        "message_count": r["n"],
        "preview": (r["last_text"] or "")[:80],
    } for r in rows]


def delete_session(sid):
    init()
    with _conn() as con:
        con.execute("DELETE FROM messages WHERE session_id=?", (sid,))
        con.execute("DELETE FROM sessions WHERE session_id=?", (sid,))


def reset_session(sid):
    """清空消息但保留标题；状态由调用方重建后 save_state。

    标题是窗口身份，不是上下文；首条新描述会覆盖它。
    """
    init()
    with _conn() as con:
        con.execute("DELETE FROM messages WHERE session_id=?", (sid,))
        con.execute("UPDATE sessions SET updated_at=? WHERE session_id=?",
                    (time.time(), sid))


# ── 消息 ────────────────────────────────────────────────

def add_message(sid, role, kind, text, payload=None):
    init()
    now = time.time()
    with _conn() as con:
        con.execute(
            "INSERT INTO messages(session_id,role,kind,text,payload_json,created_at)"
            " VALUES(?,?,?,?,?,?)",
            (sid, role, kind, text or "",
             json.dumps(payload, ensure_ascii=False) if payload is not None else None,
             now))
        con.execute("UPDATE sessions SET updated_at=? WHERE session_id=?", (now, sid))


def list_messages(sid):
    init()
    with _conn() as con:
        rows = con.execute(
            "SELECT * FROM messages WHERE session_id=? ORDER BY id", (sid,)).fetchall()
    out = []
    for r in rows:
        out.append({
            "id": r["id"],
            "role": r["role"],
            "kind": r["kind"],
            "text": r["text"] or "",
            "payload": json.loads(r["payload_json"]) if r["payload_json"] else None,
            "created_at": r["created_at"],
        })
    return out


def count_sessions():
    init()
    with _conn() as con:
        return con.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]


def count_messages():
    init()
    with _conn() as con:
        return con.execute("SELECT COUNT(*) FROM messages").fetchone()[0]


# ── 生效数据集 ──────────────────────────────────────────

def active_scope(default):
    """开发端选择的生效 doc_id；文件缺失/损坏时回退到 default。"""
    try:
        data = json.loads(ACTIVE.read_text(encoding="utf-8"))
        docs = data.get("docs")
        if isinstance(docs, list):
            return [x for x in docs if isinstance(x, str)]
    except Exception:
        pass
    return list(default)


def set_active_scope(docs):
    ACTIVE.parent.mkdir(parents=True, exist_ok=True)
    tmp = ACTIVE.with_suffix(".tmp")
    tmp.write_text(json.dumps(
        {"docs": list(docs), "updated_at": time.time()},
        ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(ACTIVE)


def validate_scope(scope, allowed):
    """会话范围必须是生效范围的子集；None 表示用生效范围全量。"""
    if scope is None:
        return list(allowed)
    if not isinstance(scope, (list, tuple)):
        raise ValueError("范围必须是列表")
    out = [x for x in dict.fromkeys(scope) if isinstance(x, str)]
    if not out:
        raise ValueError("至少选择一份资料")
    bad = [x for x in out if x not in set(allowed)]
    if bad:
        raise ValueError("不在当前生效范围：" + "、".join(bad))
    return out


# ── 运行时端口 ──────────────────────────────────────────

def write_runtime(port):
    RUNTIME.parent.mkdir(parents=True, exist_ok=True)
    RUNTIME.write_text(json.dumps({
        "app": "zhenliu",
        "port": int(port),
        "pid": os.getpid(),
        "started_at": time.time(),
    }, ensure_ascii=False), encoding="utf-8")


def clear_runtime(pid=None):
    try:
        data = json.loads(RUNTIME.read_text(encoding="utf-8"))
        if pid is None or data.get("pid") == pid:
            RUNTIME.unlink(missing_ok=True)
    except Exception:
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--show", action="store_true")
    ap.add_argument("--active", action="store_true")
    a = ap.parse_args()
    init()
    if a.active:
        print(json.dumps({"docs": active_scope([])}, ensure_ascii=False, indent=1))
        return 0
    rows = list_sessions()
    print(f"会话 {len(rows)} 个，消息 {count_messages()} 条")
    for r in rows:
        print(f"  {r['session_id']}  {r['title'][:30]:32s}  "
              f"{r['message_count']:>3d} 条  {r['preview'][:40]}")
    print("生效范围：", "、".join(active_scope([])) or "（空）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
