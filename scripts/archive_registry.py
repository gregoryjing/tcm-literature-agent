# -*- coding: utf-8 -*-
"""archive_registry.py —— 单份归档登记（软归档 / 恢复 / 彻底删除）

设计：
  - 归档 = 该份资料从"活跃台账"移出（不删 CIR 记录），保留快照与事件时间线；
  - 恢复 = 回到活跃台账，并记录恢复时间；
  - 彻底删除 = 从 CIR 真正删掉该份记录，并清掉快照；历史事件保留，状态标 purged；
  - 事件只追加不改写：录入时间取 docs.db 的 batches，归档/恢复/删除时间取本表。

状态由最后一次事件决定：archive → archived，restore → active，purge → purged。
"""
import json
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ARCHIVES = ROOT / "data" / "archives"
PATH = ARCHIVES / "registry.json"

VALID = ("archive", "restore", "purge")


def _now():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _load():
    try:
        data = json.loads(PATH.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("docs"), dict):
            return data
    except Exception:
        pass
    return {"version": 1, "docs": {}}


def _save(data):
    PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(PATH)


def entry(doc_id):
    return _load()["docs"].get(doc_id)


def status(doc_id):
    e = entry(doc_id)
    if not e:
        return "active"
    events = e.get("events") or []
    return e.get("status") or (events[-1]["action"] if events else "active")


def events(doc_id):
    e = entry(doc_id) or {}
    return list(e.get("events") or [])


def _last(events_, action):
    for ev in reversed(events_):
        if ev.get("action") == action:
            return ev.get("at")
    return None


def archived_at(doc_id):
    return _last(events(doc_id), "archive")


def restored_at(doc_id):
    return _last(events(doc_id), "restore")


def add_event(doc_id, action, **fields):
    """追加一条事件；状态与快照目录由最后一个 archive 事件决定。"""
    if action not in VALID:
        raise ValueError(f"未知归档动作：{action}")
    data = _load()
    e = data["docs"].setdefault(doc_id, {"events": []})
    ev = {"action": action, "at": _now()}
    ev.update({k: v for k, v in fields.items() if v is not None})
    e["events"].append(ev)
    if action == "archive":
        e["status"] = "archived"
        if fields.get("record_count") is not None:
            e["record_count"] = fields["record_count"]
        if fields.get("types") is not None:
            e["types"] = fields["types"]
        if fields.get("layer") is not None:
            e["layer"] = fields["layer"]
        e["snapshot"] = fields.get("snapshot")
    elif action == "restore":
        e["status"] = "active"
    else:
        e["status"] = "purged"
    _save(data)
    return ev


def clear_purged():
    """清掉已彻底删除的历史条目（服务启动时调用）。返回清理条数。"""
    data = _load()
    docs = data.get("docs") or {}
    purged = [k for k in docs if status(k) == "purged"]
    for k in purged:
        docs.pop(k, None)
    _save(data)
    return len(purged)


def archived_entries():
    """当前处于归档状态、可恢复的条目：[(doc_id, entry)]。"""
    data = _load()
    return [(k, v) for k, v in data["docs"].items() if status(k) == "archived"]


def all_entries():
    data = _load()
    out = []
    for doc_id, e in data["docs"].items():
        evs = e.get("events") or []
        if not evs:
            continue
        out.append({
            "doc_id": doc_id,
            "status": status(doc_id),
            "record_count": e.get("record_count", 0),
            "types": e.get("types") or {},
            "layer": e.get("layer") or "",
            "snapshot": e.get("snapshot"),
            "ingested_at": e.get("ingested_at"),
            "archived_at": _last(evs, "archive"),
            "restored_at": _last(evs, "restore"),
            "purged_at": _last(evs, "purge"),
            "events": evs,
        })
    out.sort(key=lambda x: (x["archived_at"] or "", x["doc_id"]))
    return out
