# -*- coding: utf-8 -*-
"""dialogue.py —— D 形态：自由描述 → 结构化回显确认 → 给候选

为什么是"回显确认 + 预览"而不是"先问完再给"（docs/18 §10-D）：
  用户说一段话，系统先把理解到的点摆出来让他确认；但**同屏先给一眼候选**，
  这样即使还要确认一轮，第一屏也不是空的。确认只花一轮，不挡内容。

边界：
  - 只回显用户说过的（症状/病程/诱因/舌脉），不推断；
  - 舌脉只接收，不主动问；
  - 纠正走否定：用户说「不是夜里出汗」→ 把盗汗从槽位移除。
"""
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import compose as C  # noqa: E402
import search as S  # noqa: E402
import semantic_index as SI  # noqa: E402
import session as SS  # noqa: E402
import slots as SL  # noqa: E402

MAX_EDITS = 2   # 允许改口两次；第三次不再追问，先给结果
# 主症追问：只记录，不参与排序。候选太杂时才问，避免每次描述都被打断。
# 触发条件（满足其一）：3 个以上症状且总候选≥10；方药/技术候选≥6。
PRIORITY_MIN_SYMPTOMS = 3
PRIORITY_MIN_CANDIDATES = 10
PRIORITY_MIN_NAMES = 6

DUR_RX = re.compile(r"(\d+|[一二三四五六七八九十两半]+)\s*(天|周|个?月|年)")
TRIGGERS = [("饭后", r"饭后|吃完|进食后"), ("受凉", r"受凉|着凉|吹风|遇冷"),
            ("生气", r"生气|发火|情绪|着急"), ("夜间", r"夜里|半夜|晚上|睡前"),
            ("劳累", r"劳累|熬夜|累了"), ("久坐", r"久坐|坐久|久站|站久"),
            ("经期", r"月经|经期|来例假")]
TONGUE_RX = re.compile(r"(舌[苔质色]?[^，。；、]{0,8})")
PULSE_RX = re.compile(r"(脉[象]?[^，。；、]{0,8})")


def _extra(text):
    out = {"duration": None, "trigger": None, "tongue": None, "pulse": None}
    m = DUR_RX.search(text or "")
    if m:
        out["duration"] = m.group(0)
    for label, rx in TRIGGERS:
        if re.search(rx, text or ""):
            out["trigger"] = label
            break
    m = TONGUE_RX.search(text or "")
    if m:
        out["tongue"] = m.group(1)
    m = PULSE_RX.search(text or "")
    if m:
        out["pulse"] = m.group(1)
    return out


def _names(ids):
    return [S.BY_ID[i]["canonical"] for i in ids if i in S.BY_ID]


def _colloquial(canonical):
    for t in S.BY_ID.values():
        if t["canonical"] == canonical and t.get("colloquial"):
            return t["colloquial"][0]
    return None


STOP = {"最近", "已经", "还有", "就是", "感觉", "有点", "一直", "最近老是",
        "不舒服", "难受", "怎么办", "吃什么", "能不能", "可以", "请问", "大概"}


def _unrecognized(text, trace, extra=None):
    """把没被识别到的短句原样回显，别装作听懂了。

    做法：按标点切片，若某片里没有任何已匹配 surface，且长度 2–10、
    不是纯数字/停用词，就当作"没听出来"。
    """
    covered = [t[1] for t in trace if t[1]]
    out = []
    for frag in re.split(r"[，。；、,.;!?！？\s]+", text or ""):
        f = frag.strip()
        if not (2 <= len(f) <= 10) or f in STOP:
            continue
        if any(c and c in f for c in covered):
            continue
        if re.fullmatch(r"[\d一二三四五六七八九十两半月天周年]+", f):
            continue
        # 已抽到的病程/诱因/舌脉，不算"没听懂"
        ex = extra or {}
        if ex.get("duration") and ex["duration"] in f:
            continue
        if any(w in f for w in ("饭后", "吃完", "受凉", "着凉", "吹风", "遇冷",
                                "生气", "发火", "情绪", "着急", "夜里", "半夜",
                                "晚上", "睡前", "劳累", "熬夜", "累了", "久坐",
                                "坐久", "久站", "站久", "月经", "经期", "例假")):
            continue
        out.append(f)
    return list(dict.fromkeys(out))[:3]


def _apply(s, text, replace=False):
    ids, neg, trace = SL.extract(text, S.SURFACE, S.ORDER, S.BY_ID)
    extra = _extra(text)
    pos = _names(ids)
    negn = _names(neg)
    if replace:
        s["slots"]["symptoms"] = []
        s["slots"]["surfaces"] = []
        s["negated"] = []
        s["negated_surfaces"] = []
        s["priority"] = None
        s["priority_asked"] = False
        s["priority_options"] = []
        s["clarify_asked"] = False
        s["clarify_options"] = []
        s["fallback_tried"] = False
        s["fallback"] = None
        s["semantic"] = []
        s["semantic_source"] = "none"
    # 纠正：被否定的从正向里剔除，并记入 negated
    s["slots"]["symptoms"] = [x for x in s["slots"]["symptoms"] if x not in negn]
    for x in pos:
        if x not in s["slots"]["symptoms"] and x not in s["negated"]:
            s["slots"]["symptoms"].append(x)
    s["negated"] = list(dict.fromkeys(s["negated"] + negn))
    neg_all = set(s["negated"])
    # 主症被否定/改口后不再挂着
    if s.get("priority") and s["priority"] not in s["slots"]["symptoms"]:
        s["priority"] = None
    if negn:
        neg_surfaces = [surf for kind, surf, canon in trace if kind != "正向" and canon]
        s["negated_surfaces"] = list(dict.fromkeys(
            (s.get("negated_surfaces") or []) + neg_surfaces))
    # 被否定的说法要从"回显"里撤掉，否则用户改了之后还看到旧说法。
    # 只有"这个说法的全部含义都被否定"才撤；多指向里否定一半不能整条删。
    if negn:
        s["slots"]["surfaces"] = [
            g for g in s["slots"]["surfaces"]
            if not set(g.get("canonicals") or []) <= neg_all]
        # 「不是夜里出汗」后，夜间这个诱因也不该再挂着
        if s["slots"].get("trigger") == "夜间" and "夜" in (text or ""):
            s["slots"]["trigger"] = None
    # 按"用户原话"分组：一个「怕冷」可能归一出恶寒/畏寒/畏寒肢冷，
    # 直接列三个概念像复读，也让人以为说了三件事
    if replace:
        s["slots"]["surfaces"] = []
    seen = {g["surface"] for g in s["slots"]["surfaces"]}
    for kind, surf, canon in trace:
        if kind != "正向" or not canon or surf in seen:
            continue
        # 正向提到过、但后文明确否定的，不再重新加回回显
        if set(canon) <= neg_all:
            continue
        s["slots"]["surfaces"].append({"surface": surf, "canonicals": list(canon)})
        seen.add(surf)
    s["slots"]["surfaces"] = [
        g for g in s["slots"]["surfaces"]
        if not set(g.get("canonicals") or []) <= neg_all
    ]
    for k in ("duration", "trigger", "tongue", "pulse"):
        if extra[k]:
            s["slots"][k] = extra[k]
    # 否定句里的诱因不算数：「不是夜里出汗」不该把"夜间"记成诱因
    if negn and s["slots"].get("trigger") == "夜间" and re.search(r"不是.{0,6}夜", text or ""):
        s["slots"]["trigger"] = None
    if replace:
        s["unknown"] = []
    for u in _unrecognized(text, trace, extra):
        if u not in s["unknown"]:
            s["unknown"].append(u)
    return pos, negn


def _echo(s):
    """把理解到的点摆出来，并说明缺什么——不索取舌脉"""
    lines = []
    syms = s["slots"]["symptoms"]
    surfaces = s["slots"].get("surfaces") or []
    if surfaces:
        items = []
        for i, g in enumerate(surfaces[:6], 1):
            cans = g["canonicals"]
            uniq = list(dict.fromkeys(cans))
            items.append(f"  {i}) {g['surface']}" + (f"（{'、'.join(uniq)}）" if uniq else ""))
        lines.append(f"我理解到 {len(surfaces)} 点：")
        lines.extend(items)
    elif syms:
        items = []
        for i, x in enumerate(syms[:6], 1):
            col = _colloquial(x)
            items.append(f"  {i}) {x}" + (f"（{col}）" if col and col != x else ""))
        lines.append(f"我理解到 {len(syms)} 点：")
        lines.extend(items)
    elif s.get("semantic"):
        lines.append("规则没直接认出症状词，先用语义召回找线索。")
    else:
        lines.append("我还没听出具体的症状名词。")
    extra = []
    for k, label in (("duration", "病程"), ("trigger", "诱因"),
                     ("tongue", "舌象"), ("pulse", "脉象")):
        if s["slots"].get(k):
            extra.append(f"{label}「{s['slots'][k]}」")
    if extra:
        lines.append("另外记下：" + "、".join(extra))
    if s["negated"]:
        lines.append("已排除：" + "、".join(s["negated"][:4]))
    if s.get("unknown") and not s.get("semantic"):
        lines.append("没听出来：" + "、".join(s["unknown"][:3])
                     + "（可以换个常见说法，或先跳过）")
    if s.get("priority"):
        lines.append(f"主症记下了：{s['priority']}（只记录，不改变本轮排序）。")
    fb = s.get("fallback")
    if fb and fb.get("used"):
        parts = []
        if fb.get("symptoms"):
            parts.append("识别到 " + "、".join(fb["symptoms"]))
        if fb.get("negated"):
            parts.append("排除 " + "、".join(fb["negated"]))
        lines.append("模型兜底：" + "；".join(parts) + "（只做词表归一，未做诊断）。")
    sem = s.get("semantic") or []
    if sem:
        label = "语义召回"
        if s.get("semantic_source") == "model":
            label += "（4B 复核）"
        lines.append(label + "：" + "、".join(
            f"{h['canonical']}（{_band(h['score'])}）" for h in sem[:3])
            + "（仅作检索线索，未当作你说过的症状）")
    return "\n".join(lines)


def _band(score):
    """语义召回分数分级：不暴露 0.x 小数。"""
    if score >= 0.80:
        return "high"
    if score >= 0.65:
        return "middle"
    return "low"


def _semantic(s, text):
    """向量召回 + 低置信 4B 复核；只记录检索线索，不改槽位。"""
    s["last_text"] = text or ""
    s["semantic"] = []
    s["semantic_source"] = "none"
    if not SI.enabled():
        return
    try:
        raw = SI.candidates(text, top_k=5, threshold=SI.MIN_SCORE)
        hits, src = SI.rerank(text, raw)
    except Exception:
        hits, src = [], "none"
    if not hits:
        # 整句会被多个意思稀释（「我胃里老是胀，吃完饭就打嗝，还反酸水」
        # 整句召回为空）。按标点切片逐段召回，只作检索线索，不改槽位。
        merged = {}
        for frag in re.split(r"[，。；、,.;!?！？\s]+", text or ""):
            f = frag.strip()
            if len(f) < 2:
                continue
            try:
                for h in SI.candidates(f, top_k=3, threshold=SI.MIN_SCORE):
                    if h["score"] > (merged.get(h["canonical"]) or {}).get("score", 0):
                        merged[h["canonical"]] = h
            except Exception:
                continue
        hits = sorted(merged.values(), key=lambda h: -h["score"])[:5]
        src = "embedding"
    known = set(s["slots"]["symptoms"]) | set(s.get("negated") or [])
    s["semantic"] = [h for h in hits if h["canonical"] not in known][:3]
    s["semantic_source"] = src


def _query(s):
    """检索用查询：规则槽位 + 语义召回 top2；症状已够多时不再加语义词。"""
    syms = list(s["slots"]["symptoms"])
    sem = [h["canonical"] for h in (s.get("semantic") or [])
           if h["canonical"] not in syms] if len(syms) < 2 else []
    parts = syms + sem[:2]
    return " ".join(parts) or (s.get("last_text") or "")


def _preview(s):
    """候选预览：文字给 CLI，结构化数据给 Web；两者同一查询、同一范围。"""
    syms = s["slots"]["symptoms"]
    q = _query(s)
    if not q:
        return None, None
    scope = s.get("scope")
    if scope is not None and len(scope) == 0:
        return "还没选择任何数据源：请先勾选至少一份资料。", None
    res = S.search(q, 2, scope)
    names = [S._name(r) for hits in res["groups"].values() for _c, _r, r in hits]
    lines = []
    if names:
        lead = "先按这几点找" if syms else "先按语义召回线索找"
        lines.append(f"{lead}，已有 {len(names)} 条可能相关："
                     f"{'、'.join(names[:3])}。确认后给完整依据。")
    else:
        lines.append("按这几点暂时没找到直接对应的方药/技术记载"
                     "（可能未收录，也可能说法不同）。")
        near = res.get("near_misses") or []
        if near:
            label = {"high": "高", "middle": "中", "low": "低"}
            desc = "、".join(
                f"{n['canonical']}（{label.get(n.get('band'), n.get('band'))}）"
                for n in near[:3])
            lines.append(f"规范库里与你的描述接近的有：{desc}；"
                         "但所选资料中没有达到高置信对应的记载。")
    neg = list(s.get("negated") or []) + list(s.get("negated_surfaces") or [])
    rp = C.regimen_preview(q, 2, scope=scope, negated=neg)
    if rp["items"]:
        def _fmt(it):
            return (f"{it['disease']}/{it['syndrome']}"
                    f"（命中 {it['matched']} 项；{it['counts']}）")
        shown = "、".join(_fmt(it) for it in rp["items"])
        extra = (f"；另有 {rp['total'] - len(rp['items'])} 条"
                 if rp["total"] > len(rp["items"]) else "")
        lines.append(f"针灸：{shown}{extra}。确认后给完整穴位与出处。")
    data = {"names": names[:3], "name_count": len(names),
            "regimen": rp["items"], "regimen_total": rp["total"],
            "semantic": [h["canonical"] for h in (s.get("semantic") or [])],
            "near_misses": res.get("near_misses") or []}
    return "\n".join(lines), data


def _priority_prompt(s, data):
    """候选太杂时才问主症；只记录，不参与排序。

    不满足条件返回 None。问过一次（priority_asked）就不再问，
    避免用户每改一次说法都被打断。
    """
    if s.get("priority") or s.get("priority_asked") or not data:
        return None
    n_syms = len(s["slots"]["symptoms"])
    name_count = data.get("name_count") or 0
    total = name_count + (data.get("regimen_total") or 0)
    if n_syms < 2:
        return None
    if not ((n_syms >= PRIORITY_MIN_SYMPTOMS and total >= PRIORITY_MIN_CANDIDATES)
            or name_count >= PRIORITY_MIN_NAMES):
        return None
    opts = []
    for g in s["slots"].get("surfaces") or []:
        for c in g.get("canonicals") or []:
            if c and c not in opts:
                opts.append(c)
    for c in s["slots"]["symptoms"]:
        if c and c not in opts:
            opts.append(c)
    if len(opts) < 2:
        return None
    opts = opts[:4]
    s["priority_options"] = opts
    return {"options": opts,
            "question": "几个不舒服同时出现，确实容易分不清主次。哪个更让你难受？",
            "hint": "只用于记录，不改变本轮排序；不选也能继续。"}


def _priority_text(pr):
    lines = [pr["question"]]
    for i, o in enumerate(pr["options"], 1):
        lines.append(f"  {i}) {o}")
    lines.append("  0) 说不清 / 差不多")
    lines.append("  " + pr["hint"])
    return "\n".join(lines)


def _clarify_prompt(s):
    """单症状且候选多时，先问"还有没有这些情况"。

    通用实现：方向取自命中文档的病种，选项取自命中文档原文里出现过的
    其他症状（经术语表归一），不凭空造；只问一次，用户可直接确认跳过。
    """
    if s.get("clarify_asked") or s.get("priority"):
        return None
    syms = s["slots"]["symptoms"]
    if len(syms) != 1:
        return None
    exclude = set(syms) | set(s.get("negated") or [])
    try:
        import search as S
        import slots as SL
        res = S.search(syms[0], 100, scope=s.get("scope"))
        by_id = S.BY_ID
        directions, freq = [], Counter()
        for rt, hits in (res.get("groups") or {}).items():
            for _cov, _w, r in hits:
                for d in ((r.get("clinical") or {}).get("disease") or []):
                    name = None
                    if isinstance(d, str):
                        name = (by_id.get(d) or {}).get("canonical") or (
                            None if d.startswith(("disease-", "sym-")) else d)
                    if name and name not in directions:
                        directions.append(str(name))
                orig = ((r.get("evidence") or {}).get("original")
                        or (r.get("body") or {}).get("original") or "")
                if orig:
                    _pos, _neg, tr = SL.extract(orig, by_id=by_id)
                    for _k, _surf, cans in tr:
                        for c in cans:
                            if c and c not in exclude:
                                freq[c] += 1
        if len(directions) < 2:
            for rt in (res.get("groups") or {}):
                nm = {"formula": "方剂", "technique": "技术", "regimen": "证型处方",
                      "case": "医案", "qa": "问答"}.get(rt, rt)
                if nm not in directions:
                    directions.append(nm)
        opts = [c for c, _n in freq.most_common(6)]
    except Exception:
        return None
    if len(directions) < 2 and len(opts) < 2:
        return None
    s["clarify_asked"] = True
    surface = ((s["slots"].get("surfaces") or [{}])[0].get("surface")
               or syms[0])
    return {"directions": directions[:6], "options": opts[:4],
            "question": f"仅凭「{surface}」分不出方向，是否还有下面这些情况？",
            "hint": "选一个补充会更准；不选也可以直接确认。"}


def _clarify_text(cl):
    lines = [cl["question"]]
    if cl["directions"]:
        lines.append("  可能方向：" + "、".join(cl["directions"]))
    for i, o in enumerate(cl["options"], 1):
        lines.append(f"  {i}) {o}")
    lines.append("  0) 就这些，直接看结果")
    lines.append("  " + cl["hint"])
    return "\n".join(lines)


def _fallback(s, text):
    """规则抽取很差时，用本地模型做一次受控词表归一。

    只在症状为空/单症状且存在未识别片段时调用；模型输出必须能落到
    术语表症状词表，否则丢弃。只改槽位，不做诊断。
    """
    if s.get("fallback_tried"):
        return
    # 语义召回已经给出候选时，不再让 4B 重复做一遍词表归一
    if s.get("semantic"):
        return
    syms = s["slots"]["symptoms"]
    if syms and len(syms) >= 2:
        return
    if syms and not s.get("unknown"):
        return
    s["fallback_tried"] = True
    try:
        import semantic_fallback as SF
        res = SF.analyze(text)
    except Exception:
        return
    if not res or not res.get("in_tcm_domain"):
        return
    added, negated = [], []
    for name in res.get("symptoms") or []:
        if name not in syms and name not in s["negated"]:
            s["slots"]["symptoms"].append(name)
            added.append(name)
            if not any(g.get("surface") == name for g in s["slots"]["surfaces"]):
                s["slots"]["surfaces"].append(
                    {"surface": name, "canonicals": [name]})
    for name in res.get("negated") or []:
        if name not in s["negated"]:
            s["negated"].append(name)
            negated.append(name)
        s["slots"]["symptoms"] = [x for x in s["slots"]["symptoms"] if x != name]
        s["slots"]["surfaces"] = [
            g for g in s["slots"]["surfaces"]
            if not set(g.get("canonicals") or []) <= set(s["negated"])]
    if added or negated:
        # 模型已把整句归一，不再同时显示"没听出来"，否则用户会收到矛盾信息
        s["unknown"] = []
        s["fallback"] = {
            "used": True,
            "symptoms": added,
            "negated": negated,
            "model": res.get("model"),
            "confidence": res.get("confidence"),
        }


def set_priority(sid, symptom):
    """记录主症（或明确说"差不多"）；不改检索排序。"""
    s = SS.get(sid)
    SS.push(s)
    opts = s.get("priority_options") or []
    if symptom and symptom not in opts and symptom not in s["slots"]["symptoms"]:
        return {"stage": s.get("stage") or "confirm",
                "text": "这个主症不在当前候选里，请重新选择。",
                "session": s, "priority": s.get("priority"),
                "priority_ask": None}
    s["priority_asked"] = True
    s["priority"] = symptom or None
    return describe_after(sid)


def _route_hint(text):
    return _route(text)[0]


def _route(text):
    """返回 (提示文案, 路由原始结果)；失败返回 ("", None)。"""
    try:
        import route_catalog as RC
        if not RC.enabled():
            return "", None
        r = RC.route(text)
        if not r or r.get("fallback"):
            return "", r
        top = r.get("top") or []
        names = [x.get("name") for x in top[:1] if x.get("name")]
        # 两个集合分数接近时才并列提示，避免把明显次要的集合也塞给用户
        if len(top) > 1 and (top[0].get("score", 0) - top[1].get("score", 0)) < 0.05:
            names.append(top[1].get("name"))
        if not names:
            return "", r
        return f"先在「{'、'.join(names)}」里找。", r
    except Exception:
        return "", None


def describe(sid, text):
    s = SS.get(sid)
    SS.push(s)
    prev_stage = s["stage"]          # 先记下阶段，再改；否则 replace 永远算错
    s["stage"] = "confirm"
    s["turns"] += 1
    _apply(s, text, replace=(prev_stage != "confirm"))
    _semantic(s, text)
    _fallback(s, text)
    body = _echo(s)
    hint, route = _route(text)
    if hint:
        body = body + "\n" + hint
    prev, prev_data = _preview(s)
    try:
        import query_log as QL
        QL.log(sid, "describe", text, route, not prev_data, s.get("semantic"))
    except Exception:
        pass
    pr = _priority_prompt(s, prev_data)
    cl = _clarify_prompt(s)
    out = [body]
    if prev:
        out += ["", prev]
    if cl:
        out += ["", _clarify_text(cl)]
    if pr:
        out += ["", _priority_text(pr)]
    out += ["", "对吗？回「对」看完整结果；哪里不对就直接说，比如「不是夜里出汗，是一动就出汗」。"]
    return {"stage": "confirm", "text": "\n".join(out), "session": s,
            "preview": prev_data, "priority_ask": pr,
            "clarify": cl, "fallback": s.get("fallback"),
            "semantic": s.get("semantic"),
            "semantic_source": s.get("semantic_source"),
            "priority": s.get("priority")}


def confirm(sid):
    s = SS.get(sid)
    syms = s["slots"]["symptoms"]
    q = _query(s)
    if not q:
        return {"stage": "confirm", "text": "我还没听出具体症状，能再说说哪里不舒服吗？",
                "session": s}
    s["stage"] = "answered"
    neg = list(s.get("negated") or []) + list(s.get("negated_surfaces") or [])
    # 单症状确认时多给两条方向，避免"另有 N 条"把更相关的证型藏在后面
    ans = C.answer(q, 3, scope=s.get("scope"), regimen_negated=neg,
                   regimen_k=4 if len(syms) == 1 else 2)
    if syms:
        head = "按你确认的这几点查：\n" + "、".join(syms)
    else:
        sem = [h["canonical"] for h in (s.get("semantic") or [])]
        head = "按语义召回线索查：\n" + "、".join(sem)
    if s.get("priority"):
        head += f"\n已记录主症：{s['priority']}（仅记录，不改变本轮排序）。"
    if len(ans.get("packs") or []) >= 4:
        head += f"\n候选较多（{len(ans['packs'])} 条），按现在的理解分不出来，先都列给你。"
    return {"stage": "answered", "text": head + "\n\n" + ans["text"],
            "answer": ans, "session": s}


def correct(sid, text):
    """纠正：支持否定（「不是夜里出汗」）与补充。

    改口次数到上限就不再问，直接按当前理解给结果——
    连续追问会变成审问，而且用户越改越说明系统没听懂，再问也难对。
    """
    s = SS.get(sid)
    SS.push(s)
    s["edits"] = s.get("edits", 0) + 1
    _apply(s, text, replace=False)
    _semantic(s, text)
    _fallback(s, text)
    if s["edits"] > MAX_EDITS:
        r = confirm(sid)
        r["text"] = ("你改了两轮了，我先按现在的理解查——再问下去就变成审问了。\n\n"
                     + r["text"])
        r["stage"] = "stopped"
        return r
    return describe_after(sid)


def describe_after(sid):
    s = SS.get(sid)
    s["stage"] = "confirm"
    body = _echo(s)
    prev, prev_data = _preview(s)
    pr = _priority_prompt(s, prev_data)
    cl = _clarify_prompt(s)
    out = [body]
    if prev:
        out += ["", prev]
    if cl:
        out += ["", _clarify_text(cl)]
    if pr:
        out += ["", _priority_text(pr)]
    out += ["", "改好了。对吗？回「对」看完整结果。"]
    return {"stage": "confirm", "text": "\n".join(out), "session": s,
            "preview": prev_data, "priority_ask": pr,
            "clarify": cl, "fallback": s.get("fallback"),
            "semantic": s.get("semantic"),
            "semantic_source": s.get("semantic_source"),
            "priority": s.get("priority")}


def undo(sid):
    s, ok = SS.undo(sid)
    if not ok:
        return {"stage": "confirm", "text": "没有可回退的上一步。", "session": s}
    return describe_after(sid)


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("text")
    ap.add_argument("--yes", action="store_true", help="回显后直接确认")
    ap.add_argument("--correct", default=None, help="纠正一句后再确认")
    a = ap.parse_args()
    sid = SS.new()
    r = describe(sid, a.text)
    print(r["text"])
    if a.correct:
        print("\n" + "=" * 60)
        r = correct(sid, a.correct)
        print(r["text"])
    if a.yes or a.correct:
        print("\n" + "=" * 60)
        print(confirm(sid)["text"])


if __name__ == "__main__":
    main()


# ── 按用户规则的多轮问诊（5 + 3） ───────────────────────────────
MAX_ROUNDS = 5
EXTRA_ROUNDS = 3
GENDER_RX = re.compile(r"月经|经期|带下|妊娠|怀孕|孕期|产后|胎|乳|子宫|崩漏|痛经|白带")


def _need_more(s):
    """关键字是否不足以支撑分析：少于 2 个症状就补问。
    这是"追问只在不够用时发生"的落点，不是每次描述都问。
    """
    return len(s["slots"]["symptoms"]) < 2


def _gender_needed(s, text=""):
    if s.get("gender"):
        return False
    return bool(GENDER_RX.search(" ".join(s["slots"]["symptoms"]) + " " + (text or "")))


def _options(s):
    """从已检索到的候选里取"用户还没提到"的症状，作为可点选项。
    选项全部来自库里真实存在的表述，不凭空造。
    """
    syms = s["slots"]["symptoms"]
    res = S.search(" ".join(syms) or " ", 3, s.get("scope"))
    pool = []
    for hits in res["groups"].values():
        for _c, _r, r in hits:
            for tid in (r["clinical"].get("symptoms") or []):
                if tid in S.BY_ID:
                    name = S.BY_ID[tid]["canonical"]
                    if name not in syms and name not in pool:
                        pool.append(name)
    return pool[:3]


def _ask(s, question, options, allow_none=True):
    lines = [question]
    for i, o in enumerate(options, 1):
        lines.append(f"  {i}) {o}")
    if allow_none and len(options) < 3:
        lines.append("  0) 都没有 / 说不清")
    return "\n".join(lines)


def _degree(s):
    """匹配度用"命中几项 + 候选几条"说人话，不暴露内部得分"""
    syms = s["slots"]["symptoms"]
    res = S.search(" ".join(syms), 3, s.get("scope"))
    packs = [r for hits in res["groups"].values() for _c, _r, r in hits]
    n = len(packs)
    if n == 0:
        return "没有匹配到"
    if n >= 4:
        return f"只能模糊匹配到 {n} 条，请按上面的依据自行判断"
    if len(syms) >= 3:
        return f"匹配到 {n} 条，依据较充分"
    return f"匹配到 {n} 条，依据有限"


def intake(sid, text):
    """用户第一次描述：判断够不够，不够才追问。

    stage: gender → ask → supplement → confirm → answered
    """
    s = SS.get(sid)
    SS.push(s)
    s["stage"] = "confirm"
    _apply(s, text, replace=True)
    s["rounds"] = 0

    if _gender_needed(s, text):
        s["stage"] = "gender"
        return {"stage": "gender", "session": s,
                "text": _ask(s, "这类情况与性别有关，先确认一下：你是男性还是女性？",
                             ["女性", "男性"], allow_none=False)}
    if _need_more(s):
        s["stage"] = "ask"
        return {"stage": "ask", "session": s,
                "text": _ask(s, "还需要补充一点才能判断。有没有下面这些情况？", _options(s))}
    return describe_after(sid)


def reply(sid, text):
    """回答上一问。到 5 轮仍未问清 → 问"还有补充吗"；补充最多 3 轮。"""
    s = SS.get(sid)
    t = (text or "").strip()

    if s["stage"] == "gender":
        s["gender"] = "女" if ("女" in t or "孕" in t) else ("男" if "男" in t else None)
        s["rounds"] += 1
        return _after_round(sid)

    if s["stage"] == "supplement":
        if re.search(r"没有|没有了|无|不用|没了", t):
            r = confirm(sid)
            r["text"] = _degree(s) + "\n\n" + r["text"]
            return r
        s["stage"] = "ask"
        s["extra_rounds"] = 0
        return _after_round(sid, first=True)

    if s["stage"] == "ask":
        if re.search(r"都没有|没有|说不清|跳过|0", t):
            return confirm(sid)
        _apply(s, t, replace=False)
        if s["rounds"] >= MAX_ROUNDS:
            s["extra_rounds"] += 1
        else:
            s["rounds"] += 1
        return _after_round(sid)

    return describe(sid, t)


def _after_round(sid, first=False):
    s = SS.get(sid)
    if not first and s["rounds"] >= MAX_ROUNDS and s["extra_rounds"] >= EXTRA_ROUNDS:
        r = confirm(sid)
        r["text"] = _degree(s) + "\n\n" + r["text"]
        r["stage"] = "answered"
        return r
    if not first and s["rounds"] >= MAX_ROUNDS and s["extra_rounds"] == 0:
        s["stage"] = "supplement"
        return {"stage": "supplement", "session": s,
                "text": "已经问了 5 轮，我这边还没法确定。还有什么要补充的吗？（有 / 没有）"}
    if s["extra_rounds"] > 0:
        s["extra_rounds"] += 1
    if _need_more(s):
        s["stage"] = "ask"
        return {"stage": "ask", "session": s,
                "text": _ask(s, "再确认一点：", _options(s))}
    return describe_after(sid)
