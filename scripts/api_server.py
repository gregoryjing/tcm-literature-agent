# -*- coding: utf-8 -*-
"""api_server.py —— 本地 Web 服务：中台 + 用户端 + 开发端

用法：
    python scripts/api_server.py                 # http://127.0.0.1:8765
    python scripts/api_server.py --port 9000
    python scripts/web_launch.py                 # 自动挑端口并打开浏览器（推荐）

边界：
  - 只服务本机；无登录，路由分层不是权限隔离；
  - 会话存 SQLite（data/06_web/web.db），重启可恢复；
  - 不新增检索/生成逻辑，答案仍由 compose.answer 产出；
  - 主症只记录，不参与排序（见 dialogue.set_priority）。
"""
import argparse
import json
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import List, Optional

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from fastapi import FastAPI, HTTPException, Query, Request  # noqa: E402
from fastapi.responses import FileResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402
from pydantic import BaseModel  # noqa: E402

import compose as C  # noqa: E402
import data_admin  # noqa: E402
import dialogue as D  # noqa: E402
import docs_db  # noqa: E402
import session as SS  # noqa: E402
import web_store  # noqa: E402

WEB = ROOT / "web"


@asynccontextmanager
async def _lifespan(app):
    web_store.init()
    web_store.write_runtime(app.state.port)
    try:
        data_admin.clear_purged_entries()
    except Exception:
        pass
    try:
        yield
    finally:
        web_store.clear_runtime(os.getpid())


app = FastAPI(title="蒸馏名医 · 本地中台", docs_url=None, redoc_url=None,
              lifespan=_lifespan)
app.state.port = 8765


class ScopeBody(BaseModel):
    scope: Optional[List[str]] = None


class TextBody(BaseModel):
    text: str


class PriorityBody(BaseModel):
    symptom: Optional[str] = None


class ActiveBody(BaseModel):
    docs: List[str]


class PublishBody(BaseModel):
    jobs: List[str]


class MarkBody(BaseModel):
    doc_id: str
    mark: str = ""


# ── 基础 ────────────────────────────────────────────────

def _selectable_docs():
    """内置录入层 + 上传数据；规范层与已归档资料不参与用户侧。"""
    return [d["doc_id"] for d in docs_db.doc_summary()
            if d.get("layer") in ("input", "managed")
            and d.get("status") != "archived"]


def _active_docs():
    """开发端选中的生效范围；文件失效时回退到全部可选资料。"""
    defaults = _selectable_docs()
    chosen = [x for x in web_store.active_scope(defaults) if x in set(defaults)]
    return chosen or defaults


def _public(s):
    return {
        "session_id": s["session_id"],
        "stage": s["stage"],
        "scope": s.get("scope"),
        "slots": s["slots"],
        "negated": s.get("negated") or [],
        "unknown": s.get("unknown") or [],
        "gender": s.get("gender"),
        "turns": s.get("turns", 0),
        "edits": s.get("edits", 0),
        "rounds": s.get("rounds", 0),
        "extra_rounds": s.get("extra_rounds", 0),
        "priority": s.get("priority"),
        "priority_asked": s.get("priority_asked", False),
        "priority_options": s.get("priority_options") or [],
    }


def _ensure(sid):
    """内存没有就从磁盘恢复；恢复不了才是 404。"""
    if sid in SS.SESSIONS:
        return SS.SESSIONS[sid]
    state = web_store.load_state(sid)
    if not state:
        raise HTTPException(404, "会话不存在")
    state.setdefault("priority", None)
    state.setdefault("priority_asked", False)
    state.setdefault("priority_options", [])
    state.setdefault("scope", None)
    SS.SESSIONS[sid] = state
    return state


def _require_scope(s):
    if s.get("scope") is not None and len(s["scope"]) == 0:
        raise HTTPException(400, "至少选择一份资料，或者点「全选录入层」。")


def _answer_view(ans):
    if not ans:
        return None
    packs = []
    for p in ans.get("packs") or []:
        packs.append({
            "record_id": p.get("record_id"),
            "record_type": p.get("record_type"),
            "type_label": C.TYPE_LABEL.get(p.get("record_type"), p.get("record_type")),
            "title": p.get("title"),
            "expert": p.get("expert"),
            "summary": C._summary(p),
            "matched": p.get("matched") or [],
            "composition": p.get("composition") or [],
            "indications": p.get("indications") or "",
            "usage": p.get("usage") or "",
            "modification": p.get("modification") or [],
            "category": p.get("category") or "",
            "points": p.get("points") or [],
            "steps": p.get("steps") or 0,
            "cases": p.get("cases") or [],
            "source": p.get("source") or {},
            "quote": p.get("quote") or "",
            "constraints": p.get("constraints") or {"structured": [], "unparsed": []},
            "redacted": p.get("redacted") or 0,
            "see_also": p.get("see_also") or [],
        })
    regimen = []
    for r in ans.get("regimen") or []:
        regimen.append({
            "record_id": r.get("record_id"),
            "disease": r.get("disease"),
            "syndrome": r.get("syndrome"),
            "symptoms": r.get("symptoms") or "",
            "tongue_pulse": r.get("tongue_pulse") or "",
            "treatment": r.get("treatment") or "",
            "points": r.get("points") or {},
            "matched": r.get("match_terms") or [],
            "source": r.get("source") or {},
            "quote": (r.get("evidence") or {}).get("original") or "",
        })
    qa = []
    for r in ans.get("qa") or []:
        b = r.get("body") or {}
        qa.append({
            "record_id": r.get("record_id"),
            "question": b.get("question") or "",
            "answer": b.get("answer") or "",
            "tags": b.get("tags") or "",
            "source": r.get("source") or {},
        })
    cases = []
    for r in ans.get("case") or []:
        b = r.get("body") or {}
        cases.append({
            "record_id": r.get("record_id"),
            "chief_complaint": b.get("chief_complaint") or "",
            "syndrome_dx": b.get("syndrome_dx") or "",
            "course": b.get("course") or "",
            "plan_raw": b.get("plan_raw") or {},
            "unparsed": b.get("unparsed") or [],
            "source": r.get("source") or {},
            "quote": (r.get("evidence") or {}).get("original") or "",
        })
    return {
        "refused": ans.get("refused"),
        "text": ans.get("text") or "",
        "packs": packs,
        "regimen": regimen,
        "qa": qa,
        "cases": cases,
        "blocks": ans.get("blocks") or [],
        "cautions": ans.get("cautions") or [],
        "block_details": ans.get("block_details") or [],
        "caution_details": ans.get("caution_details") or [],
    }


def _echo_payload(r):
    s = r.get("session") or {}
    return {
        "text": r.get("text") or "",
        "session": _public(s),
        "preview": r.get("preview"),
        "priority_ask": r.get("priority_ask"),
        "clarify": r.get("clarify"),
        "fallback": s.get("fallback"),
        "semantic": s.get("semantic"),
        "semantic_source": s.get("semantic_source"),
        "priority": s.get("priority"),
    }


def _answer_payload(r):
    s = r.get("session") or {}
    return {
        "text": r.get("text") or "",
        "session": _public(s),
        "answer": _answer_view(r.get("answer")),
        "priority": s.get("priority"),
    }


def _record_echo(sid, r):
    web_store.add_message(sid, "assistant", "echo", r.get("text") or "",
                          _echo_payload(r))


def _record_answer(sid, r):
    web_store.add_message(sid, "assistant", "answer", r.get("text") or "",
                          _answer_payload(r))


def _session_payload(sid, s, extra=None):
    active = _active_docs()
    data = {
        "session": _public(s),
        "messages": web_store.list_messages(sid),
        "active_docs": active,
        "active_changed": (s.get("scope") is not None
                           and not set(s["scope"]) <= set(active)),
    }
    data.update(extra or {})
    return data


# ── 健康 / 数据源 ───────────────────────────────────────

@app.get("/api/health")
def health():
    rows = docs_db.doc_summary()
    total = sum(r["record_count"] for r in rows if r.get("status") != "archived")
    regimen = sum((r.get("types") or {}).get("regimen", 0) for r in rows
                  if r.get("status") != "archived")
    active = _active_docs()
    active_records = sum(r["record_count"] for r in rows if r["doc_id"] in set(active))
    return {"ok": True, "app": "zhenliu", "docs": len(rows), "records": total,
            "regimen": regimen,
            "archived_docs": sum(1 for r in rows if r.get("status") == "archived"),
            "layer_input": sum(1 for r in rows if r.get("layer") == "input"),
            "managed_docs": sum(1 for r in rows if r.get("layer") == "managed"),
            "active_docs": len(active), "active_records": active_records,
            "sessions": web_store.count_sessions()}


@app.get("/api/docs")
def docs():
    """用户端只看到开发端选中的生效资料。"""
    active = _active_docs()
    rows = [{
        "doc_id": r["doc_id"],
        "record_count": r["record_count"],
        "types": r.get("types") or {},
        "variants": r.get("variants") or 0,
        "layer": r.get("layer") or "input",
        "trust_level": r.get("trust_level") or "",
        "structure_strength": r.get("structure_strength") or "",
        "original_missing": r.get("original_missing") or 0,
        "format": r.get("format") or "",
        "pages": r.get("pages"),
    } for r in docs_db.doc_summary() if r["doc_id"] in set(active)]
    rows.sort(key=lambda x: -x["record_count"])
    return {"docs": rows, "total": sum(x["record_count"] for x in rows),
            "active_scope": active}


# ── 会话 ────────────────────────────────────────────────

@app.get("/api/sessions")
def list_sessions():
    return {"sessions": web_store.list_sessions()}


@app.post("/api/sessions")
def create_session(body: Optional[ScopeBody] = None):
    active = _active_docs()
    try:
        scope = web_store.validate_scope(body.scope if body else None, active)
    except ValueError as e:
        raise HTTPException(400, str(e))
    sid = SS.new(scope=scope)
    s = SS.get(sid)
    web_store.save_state(s, title="新对话")
    return _session_payload(sid, s)


@app.get("/api/sessions/{sid}")
def get_session(sid: str):
    s = _ensure(sid)
    return _session_payload(sid, s)


@app.delete("/api/sessions/{sid}")
def delete_session(sid: str):
    _ensure(sid)
    SS.SESSIONS.pop(sid, None)
    web_store.delete_session(sid)
    return {"ok": True}


@app.post("/api/sessions/{sid}/reset")
def reset_session(sid: str):
    s = _ensure(sid)
    scope = s.get("scope") or _active_docs()
    SS.new(sid, scope=scope)
    web_store.reset_session(sid)
    web_store.save_state(SS.SESSIONS[sid])
    return _session_payload(sid, SS.SESSIONS[sid])


@app.post("/api/sessions/{sid}/scope")
def set_scope(sid: str, body: ScopeBody):
    s = _ensure(sid)
    try:
        s["scope"] = web_store.validate_scope(body.scope, _active_docs())
    except ValueError as e:
        raise HTTPException(400, str(e))
    r = None
    # 还没开始问时改范围只更新设置，不往转录里塞提示
    if s["stage"] in ("confirm", "answered"):
        web_store.add_message(sid, "system", "notice", "范围已更新，已按新范围重算。")
        if s["stage"] == "answered":
            r = D.confirm(sid)
            _record_answer(sid, r)
        else:
            r = D.describe_after(sid)
            _record_echo(sid, r)
    web_store.save_state(s)
    return _session_payload(sid, s, {
        "priority": s.get("priority"),
        "priority_ask": (r or {}).get("priority_ask"),
    })


@app.post("/api/sessions/{sid}/describe")
def describe(sid: str, body: TextBody):
    text = (body.text or "").strip()
    if not text:
        raise HTTPException(400, "描述不能为空")
    s = _ensure(sid)
    _require_scope(s)
    r = D.describe(sid, text)
    web_store.add_message(sid, "user", "text", text)
    _record_echo(sid, r)
    web_store.save_state(s, title=text[:24])
    return _session_payload(sid, s, {
        "priority": s.get("priority"),
        "priority_ask": r.get("priority_ask"),
        "clarify": r.get("clarify"),
    })


@app.post("/api/sessions/{sid}/confirm")
def confirm(sid: str):
    s = _ensure(sid)
    _require_scope(s)
    r = D.confirm(sid)
    if not r.get("answer"):
        raise HTTPException(400, r.get("text") or "还缺一点信息")
    web_store.add_message(sid, "user", "action", "对，查看完整结果")
    _record_answer(sid, r)
    web_store.save_state(s)
    return _session_payload(sid, s, {
        "priority": s.get("priority"),
        "answer": _answer_view(r.get("answer")),
    })


@app.post("/api/sessions/{sid}/correct")
def correct(sid: str, body: TextBody):
    text = (body.text or "").strip()
    if not text:
        raise HTTPException(400, "纠正内容不能为空")
    s = _ensure(sid)
    _require_scope(s)
    r = D.correct(sid, text)
    web_store.add_message(sid, "user", "text", text)
    if r.get("answer"):
        _record_answer(sid, r)
    else:
        _record_echo(sid, r)
    web_store.save_state(s)
    return _session_payload(sid, s, {
        "priority": s.get("priority"),
        "priority_ask": r.get("priority_ask"),
        "clarify": r.get("clarify"),
    })


@app.post("/api/sessions/{sid}/undo")
def undo(sid: str):
    s = _ensure(sid)
    ok = bool(s.get("history"))
    r = D.undo(sid)
    if not ok:
        return _session_payload(sid, s, {"ok": False})
    web_store.add_message(sid, "system", "notice", "已撤回上一步。")
    _record_echo(sid, r)
    web_store.save_state(s)
    return _session_payload(sid, s, {
        "ok": True,
        "priority": s.get("priority"),
        "priority_ask": r.get("priority_ask"),
    })


@app.post("/api/sessions/{sid}/priority")
def set_priority(sid: str, body: PriorityBody):
    s = _ensure(sid)
    symptom = (body.symptom or "").strip() or None
    if symptom and symptom not in (s.get("priority_options") or []) \
            and symptom not in s["slots"]["symptoms"]:
        raise HTTPException(400, "这个主症不在当前候选里")
    r = D.set_priority(sid, symptom)
    web_store.add_message(sid, "user", "action",
                          f"主症：{symptom or '说不清 / 差不多'}")
    _record_echo(sid, r)
    web_store.save_state(s)
    return _session_payload(sid, s, {
        "priority": s.get("priority"),
        "priority_ask": r.get("priority_ask"),
    })


# ── 开发端 ──────────────────────────────────────────────

@app.get("/api/admin/docs")
def admin_docs():
    active = set(_active_docs())
    rows = []
    for r in docs_db.doc_summary():
        rows.append({
            "doc_id": r["doc_id"],
            "record_count": r["record_count"],
            "types": r.get("types") or {},
            "variants": r.get("variants") or 0,
            "layer": r.get("layer") or "input",
            "trust_level": r.get("trust_level") or "",
            "structure_strength": r.get("structure_strength") or "",
            "original_missing": r.get("original_missing") or 0,
            "status": r.get("status") or "active",
            "ingested_at": r.get("ingested_at"),
            "archived_at": r.get("archived_at"),
            "restored_at": r.get("restored_at"),
            "mark": r.get("mark") or "",
            "active": r["doc_id"] in active and r.get("layer") in ("input", "managed")
                      and r.get("status") != "archived",
            "selectable": r.get("layer") in ("input", "managed")
                          and r.get("status") != "archived",
            "managed": r.get("layer") == "managed",
        })
    rows.sort(key=lambda x: (not x["selectable"], -x["record_count"]))
    return {"docs": rows, "active_scope": list(active),
            "active_records": sum(x["record_count"] for x in rows if x["active"])}


@app.post("/api/admin/active")
def admin_active(body: ActiveBody):
    allowed = set(_selectable_docs())
    docs = [x for x in dict.fromkeys(body.docs) if isinstance(x, str)]
    if not docs:
        raise HTTPException(400, "至少保留一份生效资料")
    bad = [x for x in docs if x not in allowed]
    if bad:
        raise HTTPException(400, "不可作为用户侧数据源：" + "、".join(bad))
    web_store.set_active_scope(docs)
    return {"ok": True, "active_scope": docs}


@app.get("/api/admin/stats")
def admin_stats():
    rows = docs_db.doc_summary()
    active = set(_active_docs())
    return {
        "docs": len(rows),
        "records": sum(r["record_count"] for r in rows
                       if r.get("status") != "archived"),
        "archived_docs": sum(1 for r in rows if r.get("status") == "archived"),
        "active_docs": len(active),
        "active_records": sum(r["record_count"] for r in rows
                              if r["doc_id"] in active),
        "sessions": web_store.count_sessions(),
        "messages": web_store.count_messages(),
        "spec_docs": sum(1 for r in rows if r.get("layer") == "spec"),
        "managed_docs": sum(1 for r in rows if r.get("layer") == "managed"),
        "managed_records": sum(r["record_count"] for r in rows
                               if r.get("layer") == "managed"),
    }


@app.post("/api/admin/import/upload")
async def admin_import_upload(request: Request, filename: str = Query(...),
                             mode: str = Query("auto"),
                             target_doc_id: str = Query(None),
                             pdf_mode: str = Query("auto")):
    data = await request.body()
    try:
        return data_admin.stage_upload(filename, data, mode=mode,
                                       target_doc_id=target_doc_id,
                                       pdf_mode=pdf_mode)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(500, f"解析失败：{e}")


@app.post("/api/admin/import/publish")
def admin_import_publish(body: PublishBody):
    published, errors = [], []
    for job in body.jobs:
        try:
            published.append(data_admin.publish(job))
        except Exception as e:
            errors.append({"job": job, "error": str(e)})
    return {"published": published, "errors": errors}


@app.get("/api/admin/previews")
def admin_previews():
    """返回未发布的暂存预览，供页面刷新后恢复（此前刷新即丢失）。"""
    staging = data_admin.STAGING
    out = []
    if staging.exists():
        for jobdir in staging.iterdir():
            if not jobdir.is_dir():
                continue
            p = jobdir / "preview.json"
            if not p.exists():
                continue
            try:
                item = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                continue
            item.setdefault("job_id", jobdir.name)
            out.append(item)
    out.sort(key=lambda x: x.get("created_at") or 0, reverse=True)
    return {"previews": out[:10]}


@app.get("/api/admin/datasets")
def admin_datasets():
    return {"datasets": data_admin.list_datasets()}


@app.get("/api/admin/open-dir")
def admin_open_dir(which: str = "datasets"):
    import os
    paths = {
        "datasets": data_admin.DATASETS,
        "external": data_admin.ROOT / "data" / "05_external",
        "terms": data_admin.ROOT / "data" / "04_terms",
        "config": data_admin.ROOT / "config",
    }
    p = paths.get(which)
    if not p or not p.exists():
        raise HTTPException(404, "目录不存在")
    try:
        os.startfile(str(p))
    except Exception as e:
        raise HTTPException(500, f"打开失败：{e}")
    return {"ok": True, "path": str(p)}


@app.get("/api/admin/ontology")
def admin_ontology():
    import ontology
    return ontology.load()


@app.get("/api/admin/semantic")
def admin_semantic():
    import semantic_index
    return semantic_index.status()


@app.post("/api/admin/semantic/rebuild")
def admin_semantic_rebuild():
    import semantic_index
    try:
        return semantic_index.build(force=True)
    except Exception as e:
        raise HTTPException(500, f"语义索引重建失败：{e}")


@app.post("/api/admin/ontology/rebuild")
def admin_ontology_rebuild():
    import build_ontology
    build_ontology.build()
    import ontology
    return ontology.load()


@app.delete("/api/admin/datasets/{doc_id}")
def admin_delete_dataset(doc_id: str):
    try:
        return data_admin.delete_dataset(doc_id)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(500, f"删除失败：{e}")


# ── 单份归档 / 恢复 / 彻底删除 ───────────────────────────

@app.get("/api/admin/archives")
def admin_archives():
    return {"archives": data_admin.list_archives()}


@app.post("/api/admin/docs/{doc_id}/archive")
def admin_archive_doc(doc_id: str):
    try:
        return data_admin.archive_doc(doc_id)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(500, f"归档失败：{e}")


@app.post("/api/admin/archives/{doc_id}/restore")
def admin_restore_doc(doc_id: str):
    try:
        return data_admin.restore_doc(doc_id)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(500, f"恢复失败：{e}")


@app.delete("/api/admin/archives/{doc_id}")
def admin_purge_archive(doc_id: str):
    try:
        return data_admin.purge_archive(doc_id)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(500, f"彻底删除失败：{e}")


# ── 页面 ────────────────────────────────────────────────

@app.get("/")
def portal_page():
    return FileResponse(WEB / "index.html")


@app.get("/chat")
def chat_page():
    return FileResponse(WEB / "chat.html")


@app.get("/admin")
def admin_page():
    return FileResponse(WEB / "admin.html")


app.mount("/", StaticFiles(directory=str(WEB), html=True), name="web")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    a = ap.parse_args()
    if not (WEB / "index.html").exists():
        print(f"缺少 {WEB / 'index.html'}")
        return 1
    import uvicorn
    app.state.port = a.port
    print(f"蒸馏名医中台已启动：http://{a.host}:{a.port}")
    uvicorn.run(app, host=a.host, port=a.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
