# -*- coding: utf-8 -*-
"""freeform_parse.py —— 无标记自由文本的四元组解析（W3）

问题：录入数据可能没有「症状：」这类规范标记（OCR 串行、用户随笔），
现有体例解析器（extract_formula / ingest_structured）无法承接。

本模块只做两件事：
  1. 分段：按句切分，保留原句；
  2. 归类：用本地 4B 按受控 schema 归入「症状 / 辨证 / 方案 / 疗程 / 未归类」。

硬边界：
  - 只摘原文说法，不改写、不推断、不诊断、不开方；
  - 无法归类的句子进 unparsed，不硬塞；
  - 模型不可用时明确失败，不假装解析成功；
  - 不做实体链接（链接交给 semantic_enrich，保持分层）。

启用：ZHENGLIU_FREEFORM_PARSE=1。
独立验证阶段默认关闭；接入上传链路后再由启动器默认打开。
"""
import hashlib
import json
import os
import re
import urllib.error
import urllib.request

HOST = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434").rstrip("/")
MODEL = os.environ.get("ZHENGLIU_FREEFORM_MODEL", "qwen3:4b-instruct-2507-q4_K_M")

PLAN_KEYS = ("formulas", "herbs", "points", "techniques")
LIST_FIELDS = ("symptoms", "syndrome", "course", "unparsed")

PROMPT = (
    "你是中医文献的结构化解析助手。只做分段归类，不做诊断、不解释、不开方。\n"
    "输入是一段可能缺少格式标记的文本，可能来自 OCR 或被拼接过的资料。\n"
    "只输出 JSON，字段固定：\n"
    '{"in_tcm_domain":true/false,'
    '"symptoms":[],"syndrome":[],'
    '"plan":{"formulas":[],"herbs":[],"points":[],"techniques":[]},'
    '"course":[],"unparsed":[]}\n'
    "规则：\n"
    "1. 只摘原文里出现的说法，不改写、不推断、不补充原文没有的内容；\n"
    "2. symptoms 放症状描述，syndrome 放证型/辨证结论，"
    "plan.formulas 放方剂名/中成药，plan.herbs 放单味药，"
    "plan.points 放穴位，plan.techniques 放外治技术（针刺、艾灸、推拿等），"
    "course 放疗程、频次、时长；\n"
    "3. 无法确定归类的句子放 unparsed，不要硬塞进任何字段；\n"
    "4. 与中医/身体不适无关（天气、菜谱、闲聊）输出 in_tcm_domain=false；\n"
    "5. 不做诊断结论，不输出治疗建议，只做归类。"
)


def enabled():
    return os.environ.get("ZHENGLIU_FREEFORM_PARSE", "0") == "1"


def available(timeout=1.5):
    try:
        with urllib.request.urlopen(f"{HOST}/api/tags", timeout=timeout) as r:
            return r.status == 200
    except (urllib.error.URLError, OSError, ValueError):
        return False


_SPLIT = re.compile(r"(?<=[。；;！!？?\n])")


def split_sentences(text):
    """按句末标点/换行切分，保留原句文字（去首尾空白，丢弃空句）。"""
    out = []
    for part in _SPLIT.split(text or ""):
        s = part.strip()
        if s:
            out.append(s)
    return out


def _clean_list(value):
    """把模型输出强制成 str 列表；非列表一律丢弃，避免脏结构入库。"""
    if not isinstance(value, list):
        return []
    out = []
    for v in value:
        if isinstance(v, str) and v.strip():
            out.append(v.strip())
    return out


def _analyze(text, timeout=120):
    body = json.dumps({
        "model": MODEL,
        "messages": [{"role": "system", "content": PROMPT},
                     {"role": "user", "content": text}],
        "stream": False,
        "think": False,
        "format": "json",
        "keep_alive": "5m",
        "options": {"temperature": 0, "num_ctx": 4096},
    }).encode()
    req = urllib.request.Request(
        f"{HOST}/api/chat", data=body,
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        payload = json.loads(r.read().decode("utf-8", "replace"))
    content = (payload.get("message") or {}).get("content") or ""
    try:
        return json.loads(content)
    except (ValueError, TypeError):
        return None


def _covered(sentence, buckets):
    """句子是否已被某个字段收录：按去标点后的子串双向比对。"""
    core = re.sub(r"[。；;！!？?，,、\s]", "", sentence)
    if len(core) < 2:
        return True
    for group in buckets:
        for item in group:
            it = re.sub(r"[。；;！!？?，,、\s]", "", item)
            if it and (it in core or core in it):
                return True
    return False


def parse(text):
    """解析一段自由文本。

    返回：
      {ok, in_tcm_domain, symptoms, syndrome, plan, course, unparsed,
       coverage, model, error?}
    ok=False 时 error 说明原因（模型不可用/输出非法），调用方不得当作解析成功。
    """
    text = (text or "").strip()
    if not text:
        return {"ok": False, "error": "空文本"}
    if not enabled():
        return {"ok": False, "error": "未启用（ZHENGLIU_FREEFORM_PARSE!=1）"}
    if not available():
        return {"ok": False, "error": "Ollama 不可用，无法解析自由文本"}
    try:
        res = _analyze(text)
    except Exception as e:
        return {"ok": False, "error": f"模型调用失败：{e}"}
    if not isinstance(res, dict):
        return {"ok": False, "error": "模型输出不是合法 JSON"}

    plan_raw = res.get("plan") if isinstance(res.get("plan"), dict) else {}
    plan = {k: _clean_list(plan_raw.get(k)) for k in PLAN_KEYS}
    out = {
        "ok": True,
        "in_tcm_domain": bool(res.get("in_tcm_domain")),
        "symptoms": _clean_list(res.get("symptoms")),
        "syndrome": _clean_list(res.get("syndrome")),
        "plan": plan,
        "course": _clean_list(res.get("course")),
        "unparsed": _clean_list(res.get("unparsed")),
        "model": MODEL,
    }

    # 覆盖率校验：模型漏掉的句子补进 unparsed，不让原文凭空消失
    if out["in_tcm_domain"]:
        buckets = [out["symptoms"], out["syndrome"], out["course"],
                   out["unparsed"]]
        buckets.extend(plan[k] for k in PLAN_KEYS)
        missed = [s for s in split_sentences(text)
                  if not _covered(s, buckets)]
        if missed:
            out["unparsed"].extend(missed)
        out["coverage"] = round(
            1.0 - len(missed) / max(1, len(split_sentences(text))), 3)
    else:
        out["coverage"] = 0.0
    return out


def _case_id(doc_id, text):
    h = hashlib.sha1(f"{doc_id}|{text}".encode("utf-8")).hexdigest()[:8]
    return f"case-{h}"


def to_case(parsed, doc_id, original_text, para=None, original_file=None):
    """把 parse() 结果映射为 schema 注册的 case 记录（W4）。

    只做映射，不做实体链接：
      symptoms        → body.chief_complaint（必填；无症状则不生成记录）
      syndrome        → body.syndrome_dx
      course          → body.course
      plan            → body.plan_raw（原文保留）
      unparsed        → body.unparsed（保留依据）

    不生成 treatments 引用：自由文本里的方药没有对应 record_id，
    硬造引用会破坏可追溯性；该缺口写入 missing_reasons。
    """
    if not parsed or not parsed.get("ok") or not parsed.get("in_tcm_domain"):
        return None
    text = (original_text or "").strip()
    if not text:
        return None
    symptoms = parsed.get("symptoms") or []
    if not symptoms:
        return None
    syndrome = parsed.get("syndrome") or []
    plan = parsed.get("plan") or {}
    return {
        "case_id": _case_id(doc_id, text),
        "record_type": "case",
        "source": {"doc_id": doc_id, "para": para, "block": None,
                   "original_file": original_file},
        "provenance": {"extractor": "freeform_4b", "confidence": 0.8,
                       "human_decision": None, "semantic_assist": True},
        "expert": None,
        "entities": {"symptoms": [], "syndrome": [], "disease": []},
        "body": {
            "chief_complaint": "；".join(symptoms),
            "syndrome_dx": "；".join(syndrome),
            "course": "；".join(parsed.get("course") or []),
            "plan_raw": {k: list(plan.get(k) or []) for k in PLAN_KEYS},
            "unparsed": list(parsed.get("unparsed") or []),
        },
        "evidence": {"original": text},
        "missing_reasons": {
            "treatments": "自由文本方案未链接到已有记录",
            "entities": "实体 term_id 待 semantic_enrich 补链",
        },
    }


if __name__ == "__main__":
    import sys
    src = sys.argv[1] if len(sys.argv) > 1 else sys.stdin.read()
    print(json.dumps(parse(src), ensure_ascii=False, indent=1))
