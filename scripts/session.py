# -*- coding: utf-8 -*-
"""session.py —— 会话状态（内存、单进程、非持久）

设计约束（docs/18）：
  - 只存"用户说过什么"，不存推断；
  - 舌脉只接收、不索取；
  - 每次修改前压一份快照，支持"上一题答错了"回退；
  - 明确不落库：进程重启即失，不对外承诺跨会话。
"""
import time
import uuid

SESSIONS = {}
MAX_TURNS = 8


def new(sid=None, scope=None):
    sid = sid or uuid.uuid4().hex[:12]
    SESSIONS[sid] = {
        "session_id": sid,
        # 数据范围跟着会话走：None=全库，[]=一份都没选（不等于全选）
        "scope": None if scope is None else list(scope),
        "slots": {"symptoms": [], "surfaces": [], "duration": None,
                  "trigger": None, "tongue": None, "pulse": None},
        "negated": [],
        "unknown": [],
        "history": [],
        "stage": "new",
        "turns": 0,
        "edits": 0,
        "gender": None,        # 妇科/孕期类主诉首次追问性别
        "rounds": 0,           # 已追问轮次（上限 5）
        "extra_rounds": 0,     # 满 5 轮后用户说"还有补充"的额外轮次（上限 3）
        # 主症只记录，不参与排序：避免系统替用户判断轻重
        "priority": None,
        "priority_asked": False,
        "priority_options": [],
        # 首轮补充追问：单症状分不出方向时，从候选里给可选补充症状
        "clarify_asked": False,
        "clarify_options": [],
        # 低召回时的模型兜底：只记录是否试过与归一结果
        "fallback_tried": False,
        "fallback": None,
        # 语义召回：只作检索线索，不写进"用户说过的症状"
        "semantic": [],
        "semantic_source": "none",
        "last_text": "",
        "created_at": time.time(),
    }
    return sid


def get(sid):
    if sid not in SESSIONS:
        return new(sid)
    return SESSIONS[sid]


def reset(sid):
    if sid in SESSIONS:
        SESSIONS.pop(sid)
    return new(sid)


def set_scope(sid, scope):
    """设置会话的数据范围；空列表保留原样，由调用方明确拒绝空范围。"""
    s = get(sid)
    s["scope"] = None if scope is None else list(scope)
    return s


def snapshot(s):
    """只压必要字段，避免 history 膨胀"""
    return {
        "slots": {k: ([dict(x) if isinstance(x, dict) else x for x in v]
                      if isinstance(v, list) else v)
                  for k, v in s["slots"].items()},
        "negated": list(s["negated"]),
        "unknown": list(s.get("unknown") or []),
        "edits": s.get("edits", 0),
        "gender": s.get("gender"),
        "rounds": s.get("rounds", 0),
        "extra_rounds": s.get("extra_rounds", 0),
        "stage": s["stage"],
        "scope": None if s.get("scope") is None else list(s["scope"]),
        "priority": s.get("priority"),
        "priority_asked": s.get("priority_asked", False),
        "priority_options": list(s.get("priority_options") or []),
        "clarify_asked": s.get("clarify_asked", False),
        "clarify_options": list(s.get("clarify_options") or []),
        "fallback_tried": s.get("fallback_tried", False),
        "fallback": s.get("fallback"),
        "semantic": list(s.get("semantic") or []),
        "semantic_source": s.get("semantic_source", "none"),
        "last_text": s.get("last_text", ""),
    }


def push(s):
    s["history"].append(snapshot(s))
    if len(s["history"]) > 8:
        s["history"] = s["history"][-8:]


def undo(sid):
    s = get(sid)
    if not s["history"]:
        return s, False
    prev = s["history"].pop()
    s["slots"] = prev["slots"]
    s["negated"] = prev["negated"]
    s["unknown"] = prev.get("unknown") or []
    s["edits"] = prev.get("edits", 0)
    s["gender"] = prev.get("gender")
    s["rounds"] = prev.get("rounds", 0)
    s["extra_rounds"] = prev.get("extra_rounds", 0)
    s["stage"] = prev["stage"]
    s["scope"] = prev.get("scope")
    s["priority"] = prev.get("priority")
    s["priority_asked"] = prev.get("priority_asked", False)
    s["priority_options"] = prev.get("priority_options") or []
    s["clarify_asked"] = prev.get("clarify_asked", False)
    s["clarify_options"] = prev.get("clarify_options") or []
    s["fallback_tried"] = prev.get("fallback_tried", False)
    s["fallback"] = prev.get("fallback")
    s["semantic"] = list(prev.get("semantic") or [])
    s["semantic_source"] = prev.get("semantic_source", "none")
    s["last_text"] = prev.get("last_text", "")
    return s, True
