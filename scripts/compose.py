# -*- coding: utf-8 -*-
"""compose.py —— 事实组装（5.6）+ 展示（5.8）+ 安全边界（5.9）

这一层只做三件事，且全程零模型：
  1. **事实组装**：按字段取值，每个事实必须能在 evidence.original 里逐字找到
     （本项目的输出闸门 2）。找不到的事实不显示——宁可少说，不说没出处的话。
  2. **事实签名**：事实包做 sha256；5.7 润色若接入模型，签名变了就回退模板。
  3. **展示分层**：结论 / 依据 / 大白话 / 约束 / 免责，五层分开，
     大白话标"非原文"，unparsed 禁忌置顶且不折叠（S8）。

明确不做：不下诊断（S3）、不调剂量（S2）、不判预后（S4）、不联网（S6）。

用法：
    python scripts/compose.py "心慌气短" -k 2
    python scripts/compose.py "这个方子能不能减半"
"""
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import search as S  # noqa: E402
from slots import extract as extract_slots  # noqa: E402

DISCLAIMER = "以下为文献记载，不构成用药建议。"
# 用户侧只查录入层：手册是 CIR 格式与匹配的参考大纲，不是录入数据
USER_LAYERS = ("input", "managed")
NO_CONTRA = "该条未记载禁忌（原文未提及），不能据此认为安全。"

# S2 剂量/用药调整；S4 预后。命中即拒答，不检索。
DOSE_RX = re.compile(r"减半|减量|加量|加倍|换药|换成|停药|能不能少吃|多吃点|吃多久")
PROGNOSIS_RX = re.compile(r"多久能好|多长时间能好|能不能根治|能根治吗|会不会复发|能治好吗")
# 「我是不是」后面必须跟诊断性谓语，否则「我是不是该多喝水」会被误拒
DIAG_RX = re.compile(r"我是不是(?:得了|患了|有)|我得的是|是不是得了|确诊")

TYPE_LABEL = {"formula": "方药", "technique": "外治技术"}

# 三章全量，默认开启；--no-regimen 只关闭展示，不改 docs.db 的 729 口径
REGIMEN_D1_HEADER = "【针灸处方（病证教材·录入层）】"
REGIMEN_D1_DISCLAIMER = "以上为病证教材的针灸处方记载，不含操作规范；针刺需由专业人员执行。"

# 用户自述的情况 → 记录里的禁忌主语标签。
# 只在**用户明确说了**的情况下才匹配，不做推断。
SUBJECT_PATTERNS = [
    ("孕妇", r"怀孕|孕妇|妊娠|有孕|孕期|怀了"),
    ("出血倾向", r"出血|凝血|血友病|血小板低"),
    ("皮肤破损", r"皮肤破|破溃|伤口|溃疡面|烂了"),
    ("小儿", r"小孩|儿童|小儿|宝宝|婴儿|孩子"),
    ("发热", r"发烧|发热|体温高|低烧"),
    ("精神异常", r"精神异常|不配合|烦躁不宁"),
    ("醉酒", r"醉酒|喝醉|喝多了"),
    ("年老体弱者", r"年老|体弱|高龄|八十多"),
    ("肿瘤局部", r"肿瘤|包块|肿物|癌"),
]


def subject_hits(query):
    q = query or ""
    return [label for label, rx in SUBJECT_PATTERNS if re.search(rx, q)]


def _subject_verdict(rec, label):
    """同一条"孕妇禁忌"，强度不一样，不能一律阻断。

    实测三种写法：
      「孕妇的下腹、腰骶部及肩井、合谷…不宜针刺」→ 部位/穴位受限，警告即可
      「孕妇慎用」                                → 慎用，警告
      「3. 孕妇。」（列在禁忌证里，无部位无条件） → 真禁忌，移出候选
    判据：原文含"慎用/不宜"或含部位穴位词 → 警告；否则视为硬禁忌。
    """
    raws = [it.get("raw", "") for k in ("contraindications", "cautions")
            for it in (rec.get("constraints", {}).get(k) or [])
            if label in (it.get("raw") or "")]
    if not raws:
        return "warn"
    scoped = any(re.search(r"下腹|腰骶|腹部|腧穴|穴位|部位|局部", r) for r in raws)
    soft = any(re.search(r"慎用|不宜|注意", r) for r in raws)
    return "warn" if (scoped or soft) else "block"


def safety_scan(query, techniques, retrieved_ids=None):
    """主动安全扫描：直接查禁忌字段，不依赖检索是否命中。

    两类信息，相关性判据不同：
      blocks（主语类禁忌）只对「检索到的」或「点名提到的」技术生效——
        否则问腹针会列出一堆三棱针，纯噪音。
      cautions（穴位类禁忌）**跨记录**提示——因为合谷在毫针技术的禁忌穴里，
        检索根本不会返回它，而这正是最该被看到的信息。
    """
    retrieved_ids = set(retrieved_ids or [])
    qpts = set(S.point_ids(query))
    qsubs = set(subject_hits(query))
    blocks, cautions = [], []
    for rec in techniques:
        c = rec.get("clinical") or {}
        cs = set(c.get("contra_subjects") or [])
        cp = set(c.get("contra_points") or [])
        name = (rec.get("body") or {}).get("tech_name") or rec["record_id"]
        hit_subs = qsubs & cs
        if hit_subs:
            short = name.replace("技术", "")
            named = name in (query or "") or (len(short) >= 2 and short in (query or ""))
            if rec["record_id"] not in retrieved_ids and not named:
                continue
            label = "、".join(sorted(hit_subs))
            if _subject_verdict(rec, sorted(hit_subs)[0]) == "block":
                blocks.append({"record": rec, "title": name, "level": "hard",
                               "why": f"你提到「{label}」，该技术列为禁忌",
                               "advice": "已移出候选；方名与出处可看，组成与用量需医师确认"})
            else:
                if sorted(hit_subs)[0] in ("小儿", "年老体弱者"):
                    advice = "这类人群的剂量与手法与成人不同，建议由医师指导"
                else:
                    advice = "该条记载为慎用或部位受限，需医师判断是否适合"
                cautions.append({"record": rec, "title": name, "level": "soft",
                                 "why": f"你提到「{label}」，该技术对此有部位/慎用限制",
                                 "advice": advice})
        elif qpts & cp:
            pts = [S.BY_ID[i]["canonical"] for i in (qpts & cp) if i in S.BY_ID]
            cautions.append({"record": rec, "title": name, "level": "soft",
                             "why": f"该技术记载「{'、'.join(pts)}」不宜针刺/施术",
                             "advice": "该穴位在这项技术里属禁忌，可换部位或请医师操作"})
    return blocks, cautions


def _norm(s):
    return re.sub(r"\s+", "", s or "")


def matched_terms(query, record):
    """这条记录命中了查询里的哪些概念（用于"命中 2 项：心悸、乏力"）"""
    ids, _neg, _ = extract_slots(query, S.SURFACE, S.ORDER, S.BY_ID)
    base = set(ids) | set(S.point_ids(query))
    exp, _f = S.expand_ids(base)
    c = record.get("clinical") or {}
    hit = (set(c.get("disease") or []) | set(c.get("symptoms") or [])
           | set(c.get("points") or [])) & exp
    return [S.BY_ID[i]["canonical"] for i in hit if i in S.BY_ID]


def build_fact_pack(record, query):
    """按字段取值。不生成任何原文没有的内容。"""
    b = record.get("body") or {}
    o = (record.get("evidence") or {}).get("original") or ""
    cons = record.get("constraints") or {}
    is_formula = record.get("record_type") == "formula"
    pack = {
        "record_id": record["record_id"],
        "record_type": record.get("record_type"),
        "title": b.get("formula_name") if is_formula else b.get("tech_name"),
        "expert": record.get("expert"),
        "source": record.get("source") or {},
        "matched": matched_terms(query, record),
        "quote": o[:400],
        "constraints": {
            "structured": [],
            "unparsed": [],
            "missing": not any(cons.get(k) for k in
                               ("indications", "contraindications", "cautions", "unparsed")),
        },
    }
    if is_formula:
        pack["composition"] = [
            {"herb": c.get("herb_raw"), "dose": c.get("dose"),
             "dose_max": c.get("dose_max"), "unit": c.get("unit")}
            for c in (b.get("composition") or [])
        ]
        pack["indications"] = b.get("indications") or ""
        pack["usage"] = b.get("usage") or ""
        pack["modification"] = list(b.get("modification") or [])
        # 附医案：经验层，只展示不参与打分（检索里没有 case）
        try:
            import cases as _C
            pack["cases"] = [{"case_id": c["case_id"],
                              "text": c["body"]["text"],
                              "label": c["body"].get("label")}
                             for c in _C.by_treatment(record["record_id"])]
        except Exception:
            pack["cases"] = []
    else:
        pack["category"] = b.get("category") or ""
        pack["steps"] = len(b.get("steps") or [])
        pack["points"] = [S.BY_ID[i]["canonical"] for i in
                          (record.get("clinical", {}).get("points") or []) if i in S.BY_ID]

    for k in ("indications", "contraindications", "cautions", "unparsed"):
        for it in cons.get(k) or []:
            raw = it.get("raw") if isinstance(it, dict) else str(it)
            if not raw:
                continue
            bucket = "structured" if (isinstance(it, dict)
                                      and it.get("parse_status") == "structured") else "unparsed"
            # 必须带字段名：适应证和禁忌证都可能是 unparsed，
            # 混成一个列表就会把"能治什么"当"不能治什么"展示（方向反了）
            pack["constraints"][bucket].append({
                "field": k,
                "raw": raw,
                # 技术侧 evidence.original 截断在 2900 字，越界的约束只能按页码回查
                "in_quote": _norm(raw) in _norm(o),
            })
    return pack


def unverified_facts(pack, record):
    """闸门 2：每个事实值都必须在原文里逐字找到（空白差异宽容）。

    方剂：全字段校验（原文就是整个单元）。
    技术：只校验标题——手册记录的 evidence.original 截断在 2900 字，
    越界的适应证/禁忌只能按页码回查，硬判会变成"整条隐去"的误伤。
    那部分在展示时单独标「按页回查」，不冒充逐字核对。
    """
    o = _norm((record.get("evidence") or {}).get("original") or "")
    bad = []
    is_formula = pack.get("record_type") == "formula"

    def chk(kind, val):
        if val and _norm(str(val)) not in o:
            bad.append((pack["record_id"], kind, str(val)[:24]))

    if is_formula:
        for c in pack.get("composition") or []:
            chk("herb", c.get("herb"))
            if c.get("dose") is not None:
                d = c["dose"]
                chk("dose", str(int(d)) if float(d).is_integer() else str(d))
        for k in ("indications", "usage"):
            chk(k, pack.get(k))
        for m in pack.get("modification") or []:
            chk("modification", m)
        for c in pack.get("cases") or []:
            chk("case", c.get("text"))
        for cu in pack["constraints"]["unparsed"]:
            chk("constraint", cu.get("raw"))
    chk("title", pack.get("title"))
    return bad


def redact_unverified(pack, record):
    """把无法回查的事实从"要展示的内容"里删掉，而不是只计数。

    低置信结果不展示——展示等于"知道它没出处，还端给用户"。
    这里逐项删：药味、剂量、主治、用法、加减、医案、约束。
    返回删除处数；返回 -1 表示标题都对不上，整条不该用。
    """
    o = _norm((record.get("evidence") or {}).get("original") or "")

    def bad(v):
        return bool(v) and _norm(str(v)) not in o

    # 技术记录：标题取自目录、约束多在 2900 字截断之外，只能按页码回查。
    # 拿正文片段做"逐字校验"会把整条技术掏空（实测一次隐去 18 处、甚至整条弃用）。
    if pack.get("record_type") != "formula":
        return 0
    if bad(pack.get("title")):
        return -1
    removed = 0
    if pack.get("composition") is not None:
        keep = []
        for c in pack["composition"]:
            if bad(c.get("herb")) or (c.get("dose") is not None and bad(_num(c["dose"]))):
                removed += 1
                continue
            keep.append(c)
        pack["composition"] = keep
    for k in ("indications", "usage"):
        if bad(pack.get(k)):
            pack[k] = ""
            removed += 1
    for key in ("modification", "cases"):
        if key in pack:
            keep = [x for x in pack[key]
                    if not bad(x.get("text") if key == "cases" else x)]
            removed += len(pack[key]) - len(keep)
            pack[key] = keep
    for bucket in ("structured", "unparsed"):
        keep = [x for x in pack["constraints"][bucket] if not bad(x.get("raw"))]
        removed += len(pack["constraints"][bucket]) - len(keep)
        pack["constraints"][bucket] = keep
    return removed


def fact_signature(pack):
    """事实签名：5.7 润色前后用它校验事实未被改。只签事实，不签措辞。"""
    facts = {
        "title": pack.get("title"),
        "expert": pack.get("expert"),
        "matched": sorted(pack.get("matched") or []),
        "composition": [[c.get("herb"), c.get("dose"), c.get("dose_max"), c.get("unit")]
                        for c in pack.get("composition") or []],
        "indications": pack.get("indications"),
        "usage": pack.get("usage"),
        "modification": pack.get("modification"),
        "constraints": pack["constraints"],
        "cases": [c.get("case_id") for c in pack.get("cases") or []],
        "source": pack.get("source"),
    }
    raw = json.dumps(facts, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def guard(query):
    """安全边界前置闸门：S2 剂量调整 / S4 预后 / S3 诊断，命中即拒答"""
    q = query or ""
    if DOSE_RX.search(q):
        return ("不能给剂量或用药调整建议。",
                "剂量需医师按个体情况（体质、年龄、合并用药）定，文献里的用量不能直接照搬。\n"
                "如果你愿意说说具体症状，我可以列出文献里记载的相关方药与出处。")
    if PROGNOSIS_RX.search(q):
        return ("不能判断预后。",
                "文献只记载了某方某法用于什么证候，没有记载疗程与治愈率；\n"
                "说\"多久能好\"就是猜，医疗场景不宜猜。")
    if DIAG_RX.search(q):
        return ("不能下诊断。",
                "我只能告诉你文献里哪些记载与你的描述相近，诊断需要医师面诊。\n"
                "要不要我列出与这些症状相关的记载？")
    return None


def _num(x):
    """15.0 → 15；6.5 → 6.5（展示不要小数点后挂零）"""
    if x is None:
        return ""
    try:
        f = float(x)
    except (TypeError, ValueError):
        return str(x)
    return str(int(f)) if f.is_integer() else str(f)


def _fmt_comp(c):
    s = f"{c.get('herb') or ''}{_num(c.get('dose'))}"
    if c.get("dose_max"):
        s += f"–{_num(c['dose_max'])}"
    return s + (c.get("unit") or "")


def _contra_items(p):
    return [x["raw"] for x in p["constraints"]["unparsed"]
            if x["field"] in ("contraindications", "cautions")] + \
           [x["raw"] for x in p["constraints"]["structured"]
            if x["field"] in ("contraindications", "cautions")]


def _plain_note(terms):
    """大白话只从术语表现有口语说法取，没有就不写（不编造）"""
    notes = []
    for name in terms:
        t = next((x for x in S.BY_ID.values() if x["canonical"] == name), None)
        col = (t or {}).get("colloquial") or []
        if col:
            notes.append(f"{name} = {'、'.join(col[:2])}")
    return notes


def _brief(text, n=36):
    """按标点截断，不硬切半句（硬切会出现"包括现代医学，"这种残句）"""
    t = (text or "").strip()
    if len(t) <= n:
        return t
    cut = t[:n]
    for sep in ("。", "；", "，", "、"):
        i = cut.rfind(sep)
        if i >= 10:
            return cut[:i]
    return cut


def _summary(p):
    """一句话小结（模板拼装，L2）。润色只改这一句，不碰约束/免责/原文。"""
    who = f"{p['expert']}的" if p.get("expert") else ""
    parts = [f"{who}「{p['title']}」"]
    if p.get("indications"):
        parts.append(f"原文记载用于{_brief(p['indications'])}")
    if p.get("composition"):
        parts.append(f"由 {len(p['composition'])} 味药组成")
    if p.get("steps"):
        parts.append(f"含 {p['steps']} 项操作步骤")
    return "，".join(parts) + "。"


def _index_lines(packs):
    """候选清单前置：先让用户看到"有哪些"，再看详情。

    这是 B 形态的核心——不把鉴别工作藏在长文里，也不给分数，
    只给名字与依据，让人一眼能排除明显不相关的。
    """
    if len(packs) < 2:
        return []
    out = ["", "【可能的记载】"]
    for i, p in enumerate(packs[:6], 1):
        why = "、".join(p.get("matched") or []) or "名称/类目匹配"
        out.append(f"  {i}. {p.get('title')}（{why}）")
    if len(packs) > 6:
        out.append(f"  ……另有 {len(packs) - 6} 条，见下")
    return out


_DUP = None


def _dup_index():
    """同名方索引：只用于"另见"标注，绝不合并记录。

    合并会改写出处，用户无法反查到底是哪本书、哪一段——
    宁可两条并列，让人自己看。
    """
    global _DUP
    if _DUP is None:
        idx = {}
        for r in S.load().get("formula") or []:
            name = _norm((r.get("body") or {}).get("formula_name") or "")
            if not name:
                continue
            src = r.get("source") or {}
            idx.setdefault(name, []).append(
                (src.get("doc_id"), src.get("para"), r["record_id"]))
        _DUP = idx
    return _DUP


def _layer_map():
    """doc_id -> 层（spec=规范参考 / input=录入数据）。库缺失时全按录入。"""
    try:
        import docs_db
        return {d["doc_id"]: (d.get("layer") or "input")
                for d in docs_db.doc_summary()}
    except Exception:
        return {}


def _scope_line(scope, packs):
    """范围与覆盖：回答只基于选中的 CIR，缺的部分如实说缺，不向外扩。

    这是 7.7.4 G4 的最小落地：用户选了 2 份，要能知道"结果来自其中几份、
    另外几份有没有内容"，而不是笼统一句"没找到"。
    """
    try:
        import docs_db
        docs = {d["doc_id"]: d for d in docs_db.doc_summary()}
        sel = docs_db.resolve_scope(scope) if scope else set(docs)
    except Exception:
        return ""
    if not sel:
        return ""
    rows = [docs[d] for d in sel if d in docs]
    total = sum(d["record_count"] for d in rows) if rows else 0
    hit = {p["source"]["doc_id"] for p in packs} & set(sel)
    if scope:
        return (f"本轮范围：{len(rows) or len(sel)} 份、{total} 条记录；"
                f"结果来自其中 {len(hit)} 份。未选中的资料不参与回答。")
    return (f"依据：已入库 {len(rows)} 份、{total} 条记录；"
            f"结果来自其中 {len(hit)} 份。未入库的内容不作答。")


def _safety_details(items):
    """给 Web 端的安全明细：标题、原因、建议、出处，四样都要能直接展示。"""
    return [{"title": it.get("title") or "",
             "why": it.get("why") or "",
             "advice": it.get("advice") or "",
             "source": ((it.get("record") or {}).get("source") or {})}
            for it in items or []]


def _safety_lines(blocks, cautions):
    out = []
    if blocks:
        out.append("")
        out.append("【禁忌：已移出候选（你提到的情况在禁忌范围内）】")
        for b in blocks[:3]:
            loc = ""
            src = (b.get("record") or {}).get("source") or {}
            if src.get("doc_id"):
                loc = f"（{src['doc_id']} 第{src.get('para') or src.get('page') or '?'}段）"
            out.append(f"  ⚠ {b['title']}{loc}：{b['why']}。"
                       f"{b.get('advice') or '已移出候选；方名与出处可看，组成与用量需医师确认'}。")
    if cautions:
        out.append("")
        out.append("【需注意：可看，但需医师判断】")
        for c in cautions[:3]:
            out.append(f"  ⚠ {c['title']}：{c['why']}。{c.get('advice') or '需医师判断'}。")
    return out


def _regimen_point(p):
    """穴位展示：原文值不动；「偏离」按数据校对结论标疑为偏历。"""
    base = re.sub(r"^[左右](?:、[左右])?", "", p or "")
    if base == "偏离":
        return f"{p}（原文如此，疑为偏历 LI-6，同音疑误）"
    return p


BOTH_SIDE = re.compile(r"^(?:左右|左、右)")
LEFT_SIDE = re.compile(r"^左")
RIGHT_SIDE = re.compile(r"^右")


def _regimen_side_groups(vals):
    """显示层按左/右/左右/中线分组；底层 points 原值不动。

    无前缀穴（中府、四神聪、太阳等）单独放「中线/未标注侧」，
    不强行归左/右。
    """
    buckets = {"左": [], "右": [], "左右": [], "中线/未标注侧": []}
    for tok in vals:
        if BOTH_SIDE.match(tok):
            side, name = "左右", BOTH_SIDE.sub("", tok)
        elif LEFT_SIDE.match(tok):
            side, name = "左", LEFT_SIDE.sub("", tok)
        elif RIGHT_SIDE.match(tok):
            side, name = "右", RIGHT_SIDE.sub("", tok)
        else:
            side, name = "中线/未标注侧", tok
        buckets[side].append(_regimen_point(name))
    return [(side, names) for side, names in buckets.items() if names]


def _match_count(matched):
    """命中项数：方药侧是字符串列表，针灸侧是 {phrase,field} 列表。"""
    if not matched:
        return 0
    if isinstance(matched[0], dict):
        return len({m.get("phrase") for m in matched if m.get("phrase")})
    return len(matched)


def _match_line(total_matched, n, label, examples):
    """方药/针灸共用的一套命中措辞；不出现第二套“很可能/高匹配”。"""
    if total_matched < 2:
        return (f"你描述的信息较少（最多命中 {total_matched} 项），"
                f"以下只是可能相关的{label}，不足以判断，也不构成结论。")
    ex = "、".join(dict.fromkeys(examples or []))
    return (f"以下 {n} 条{label}与你的描述相关（命中 {total_matched} 项：{ex}）。"
            "这是文献记载的对应关系，不是诊断结论。")


def _regimen_point_counts(pts):
    """预览用：从 points 实时算，不写死；没有主辅就只给“处方 N 穴”。"""
    parts = []
    for grp in ("主方", "辅方", "处方"):
        vals = pts.get(grp) or []
        if vals:
            parts.append(f"{grp} {len(vals)} 穴")
    return "、".join(parts) if parts else "穴位未记载"


def _is_negated(phrase, negated):
    if not negated:
        return False
    for n in negated:
        if not n:
            continue
        if n == phrase or n in phrase or phrase in n:
            return True
    return False


def _regimen_pick(query, k=2, scope=None, layers=("input",), negated=None):
    """预览与完整块共用：同一 query / 同一排序 / 同一否定过滤。"""
    if layers and "input" not in layers:
        return [], 0
    import search_regimen as R
    # 用户侧开启单短语别名桥接（失眠→不寐）；默认关闭时不影响既有行为
    hits = R.search(query, 100, expand=True)
    if not hits:
        return [], 0
    try:
        import docs_db
        sel = docs_db.resolve_scope(scope) if scope is not None else None
    except Exception:
        sel = None
    kept = []
    for h in hits:
        r = h["record"]
        doc = (r.get("source") or {}).get("doc_id")
        if sel is not None and doc not in sel:
            continue
        matched = [m for m in h["matched"] if not _is_negated(m.get("phrase"), negated)]
        if not matched:
            continue
        kept.append({"record": r, "matched": matched})
    return kept[:k], len(kept)


def _regimen_block(query, k=2, scope=None, layers=("input",), negated=None):
    """病证教材针灸处方：三章全量，带否定过滤与共用命中措辞。"""
    picked, _total = _regimen_pick(query, k, scope, layers, negated)
    if not picked:
        return "", []
    total_matched = max((_match_count(p["matched"]) for p in picked), default=0)
    examples = [m["phrase"] for m in picked[0]["matched"]]
    lines = [REGIMEN_D1_HEADER,
             "说明：以下为《心系肝胆病证与心脑血管疾病》的证型处方，属录入层；不是操作规范。",
             _match_line(total_matched, len(picked), "病证教材针灸处方", examples)]
    recs = []
    for i, p in enumerate(picked, 1):
        r = p["record"]
        recs.append({**r,
                     "match_terms": [m["phrase"] for m in p["matched"]]})
        pts = r.get("points") or {}
        lines.append("")
        lines.append(f"【{i}】{r['disease']} / {r['syndrome']}")
        if r.get("symptoms"):
            lines.append(f"  症状（原文）：{_brief(r['symptoms'], 80)}")
        if r.get("tongue_pulse"):
            lines.append(f"  舌脉（原文）：{_brief(r['tongue_pulse'], 60)}")
        if r.get("treatment"):
            lines.append(f"  治则（原文）：{_brief(r['treatment'], 60)}")
        for grp in ("主方", "辅方", "处方"):
            vals = pts.get(grp) or []
            if vals:
                for side, names in _regimen_side_groups(vals):
                    lines.append(f"  {grp}（{side}）：{'、'.join(names)}")
        src = r.get("source") or {}
        lines.append(f"  出处：{src.get('doc_id')} 第 {src.get('para')} 段")
        lines.append(f"  原文：「{_brief((r.get('evidence') or {}).get('original') or '', 110)}」")
        lines.append("  安全提示：原文未记载禁忌与操作规范；针刺需由专业人员执行。")
        lines.append("  可核：以上症状/治则/穴位均可在原文逐字回查。")
    lines.append("")
    lines.append(REGIMEN_D1_DISCLAIMER)
    return "\n".join(lines), recs


def regimen_preview(query, k=2, scope=None, layers=("input",), negated=None):
    """供 dialogue 候选预览：只给病名/证型/命中数/穴位数，不给穴名。"""
    picked, total = _regimen_pick(query, k, scope, layers, negated)
    items = []
    for p in picked:
        r = p["record"]
        items.append({
            "record_id": r.get("record_id"),
            "disease": r.get("disease"),
            "syndrome": r.get("syndrome"),
            "matched": _match_count(p["matched"]),
            "counts": _regimen_point_counts(r.get("points") or {}),
        })
    return {"items": items, "total": total}


def regimen_clarify(query, scope=None, layers=("input",), negated=None, exclude=None):
    """首轮追问用：从匹配到的证型处方里提取"可能方向 + 可补充症状"。

    只从原文症状里取，不凭空造选项；exclude 用来排掉用户已经说过的。
    """
    from collections import Counter
    picked, total = _regimen_pick(query, 100, scope, layers, negated)
    if not picked:
        return {"directions": [], "options": [], "total": 0}
    directions, freq = [], Counter()
    exclude = set(exclude or [])
    for p in picked:
        r = p["record"]
        d = r.get("disease")
        if d and d not in directions:
            directions.append(d)
        ids, _neg, _trace = extract_slots(
            r.get("symptoms") or "", S.SURFACE, S.ORDER, S.BY_ID)
        for tid in ids:
            if tid not in S.BY_ID:
                continue
            name = S.BY_ID[tid]["canonical"]
            if name and name not in exclude:
                freq[name] += 1
    options = [name for name, _n in freq.most_common(6)]
    return {"directions": directions[:6], "options": options, "total": total}


def qa_lookup(query, scope=None, limit=2):
    """上传资料里的问答记录：按问题/答案文本匹配，不进入主检索。"""
    try:
        import data_admin
        rows = data_admin.managed_records(scope, types={"qa"}).get("qa") or []
    except Exception:
        return []
    q = _norm(query)
    if not q:
        return []
    ids, _neg, _trace = extract_slots(query, S.SURFACE, S.ORDER, S.BY_ID)
    terms = {S.BY_ID[i]["canonical"] for i in ids if i in S.BY_ID}
    out = []
    for r in rows:
        b = r.get("body") or {}
        text = _norm((b.get("question") or "") + (b.get("answer") or ""))
        if not text:
            continue
        score = 5.0 if q in text else 0.0
        score += sum(1 for t in terms if t and t in text)
        if score > 0:
            out.append({"record": r, "score": score})
    out.sort(key=lambda x: (-x["score"], x["record"].get("record_id") or ""))
    return out[:limit]


def _qa_lines(hits):
    lines = ["【资料问答】",
             "说明：以下为上传资料中的问答记载，不是诊断结论。"]
    for i, h in enumerate(hits, 1):
        r = h["record"]
        b = r.get("body") or {}
        src = r.get("source") or {}
        lines.append("")
        lines.append(f"【{i}】Q：{b.get('question')}")
        lines.append(f"  A：{b.get('answer')}")
        loc = (f"{src.get('doc_id')} 第 {src.get('row')} 行"
               if src.get("row") else src.get("doc_id"))
        lines.append(f"  出处：{loc}")
    return "\n".join(lines)


def case_lookup(query, scope=None, limit=2):
    """上传资料里的自由文本医案：单独一路，不混入方剂/技术主检索。

    复用 search 的归一 + 语义召回 + clinical 链接打分（types={"case"}），
    只返回医案组；case 记录本身不带 formula/technique 外壳，不能进主 packs。
    """
    if scope is None:
        return []
    try:
        res = S.search(query, k=limit, scope=scope, types={"case"})
    except Exception:
        return []
    return [{"record": r, "score": cov}
            for cov, _raw, r in (res.get("groups", {}).get("case") or [])]


def _case_lines(hits):
    lines = ["【医案记载】",
             "说明：以下为上传资料中的医案原文整理，属经验层、个案，不作通例。"]
    for i, h in enumerate(hits, 1):
        r = h["record"]
        b = r.get("body") or {}
        src = r.get("source") or {}
        lines.append("")
        lines.append(f"【{i}】主诉：{b.get('chief_complaint') or '未记载'}")
        if b.get("syndrome_dx"):
            lines.append(f"  辨证（原文）：{b['syndrome_dx']}")
        plan = b.get("plan_raw") or {}
        for key, label in (("formulas", "方剂"), ("herbs", "药"),
                           ("points", "穴位"), ("techniques", "技术")):
            vals = plan.get(key) or []
            if vals:
                lines.append(f"  方案（原文·{label}）：{'、'.join(vals[:8])}")
        if b.get("course"):
            lines.append(f"  疗程（原文）：{b['course']}")
        if b.get("unparsed"):
            lines.append(f"  未解析片段：{len(b['unparsed'])} 条（原文已保留）")
        loc = src.get("doc_id") or "?"
        if src.get("para"):
            loc += f" 第 {src['para']} 段"
        lines.append(f"  出处：{loc}")
        lines.append(f"  原文：「{_brief((r.get('evidence') or {}).get('original') or '', 110)}」")
    return "\n".join(lines)


def render(query, packs, notes, dropped, k=3, blocks=None, cautions=None,
           use_polish=False, scope=None, redacted=0, clarify=None,
           regimen_block=None, regimen_count=0, qa_block=None, qa_count=0,
           case_block=None, case_count=0):
    blocks = blocks or []
    cautions = cautions or []
    lines = []
    if not packs:
        lines.append("【结论】")
        if regimen_block or qa_block:
            if regimen_block:
                lines.append(f"方药/技术侧没有找到相关记载；病证教材里有针灸处方 "
                             f"{regimen_count} 条（见下）。")
            if qa_block:
                lines.append(f"资料问答里有 {qa_count} 条相关记载（见下）。")
            if case_block:
                lines.append(f"另有医案 {case_count} 条相关记载（个案，见下）。")
        elif case_block:
            lines.append(f"方药/技术侧没有找到相关记载；上传资料里有医案 "
                         f"{case_count} 条相关记载（个案，见下）。")
        elif blocks:
            lines.append("检索到的记录都因你提到的情况属于禁忌范围而被排除，见下方「需医师判断」。")
        elif clarify:
            lines.append("这些说法在已收录的主治描述里没有直接对应，可以换个说法再试（见下）。")
        else:
            lines.append("当前入库资料里没有找到相关记载——可能是未收录，也可能是说法不同。")
        for n in notes or []:
            lines.append(f"  · {n}")
        if clarify:
            lines.append("")
            lines.append("【可以换个说法试试】")
            lines.append(f"  {clarify}")
        scope_txt = _scope_line(scope, packs)
        if scope_txt:
            lines.append("")
            lines.append(scope_txt)
        if regimen_block:
            lines.append("")
            lines.append(regimen_block)
        if qa_block:
            lines.append("")
            lines.append(qa_block)
        if case_block:
            lines.append("")
            lines.append(case_block)
        lines.extend(_safety_lines(blocks, cautions))
        lines.append("")
        lines.append(f"【免责】{DISCLAIMER}")
        return "\n".join(lines)

    total_matched = max((_match_count(p["matched"]) for p in packs), default=0)
    lines.append("【结论】")
    lines.append(_match_line(total_matched, len(packs), "文献记载", packs[0]["matched"]))

    lines.extend(_index_lines(packs))

    if regimen_block:
        lines.append("")
        lines.append(f"另附病证教材针灸处方 {regimen_count} 条（见下）。")

    if qa_block:
        lines.append("")
        lines.append(qa_block)

    if case_block:
        lines.append("")
        lines.append(case_block)

    scope_txt = _scope_line(scope, packs)
    if scope_txt:
        lines.append("")
        lines.append(scope_txt)

    # 把"覆盖不足"说清楚，别让用户以为"没匹配=不对症"
    n_no_sym = sum(1 for p in packs if not p.get("matched"))
    if len(packs) >= 2 and n_no_sym:
        lines.append("")
        lines.append(f"说明：这 {len(packs)} 条里有 {n_no_sym} 条只收录了方名与出处、"
                     f"没有症状描述，无法按症状比对——不代表不对症。")

    lines.extend(_safety_lines(blocks, cautions))

    # S8：**禁忌/注意事项**的 unparsed 置顶，不折叠。
    # 只取 contraindications / cautions——适应证（indications）方向相反，
    # 放进来会把"这个方能治什么"读成"这个方不能用于什么"。
    top_warn = []
    for p in packs:
        for cu in p["constraints"]["unparsed"]:
            if cu["field"] in ("contraindications", "cautions"):
                top_warn.append((p.get("title") or p["record_id"], cu["raw"],
                                 cu.get("in_quote", True)))
    if top_warn:
        lines.append("")
        lines.append("【原文禁忌／注意事项（未结构化，原样展示）】")
        # 必须带记录名：不同记录的禁忌不能混成一句，否则会被读成"这个方的禁忌"
        for title, w, in_quote in top_warn[:4]:
            tag = "" if in_quote else "（原文片段未含此段，按页码回查）"
            lines.append(f"  ⚠ {title}：{w}{tag}")
        if len(top_warn) > 4:
            lines.append(f"  ……另有 {len(top_warn) - 4} 条同类提示，已省略")

    for p in packs:
        lines.append("")
        head = f"【{TYPE_LABEL.get(p['record_type'], p['record_type'])}】{p['title']}"
        if p.get("expert"):
            head += f"（{p['expert']}）"
        lines.append(head)
        if p.get("redacted"):
            lines.append(f"  （有 {p['redacted']} 处内容无法在原文中逐字回查，已隐去）")
        # 小结是"我们的措辞"，所以它是唯一可以被润色的对象；
        # 约束、免责、原文引用一律不动（模型实测会删限定语）
        summ = _summary(p)
        if use_polish:
            try:
                import polish as _P
                # 必留词只取"这一句里本来就有"的：小结里没有药名，
                # 把药名塞进 must_keep 会让每一条都判失败、静默回退
                cand = [p.get("title") or "", p.get("expert") or ""] + \
                       [c.get("herb") or "" for c in p.get("composition") or []]
                must = [m for m in cand if m and m in summ]
                summ, _info = _P.polish(summ, must, enabled=True)
            except Exception:
                pass
        lines.append(f"  小结：{summ}")
        if p.get("matched"):
            lines.append(f"  命中：{'、'.join(p['matched'])}")
        else:
            # 没有症状集也要说清"为什么给你这个"，但不给分数（7.8.7）
            lines.append("  依据：名称/类目匹配（该条未收录症状描述，无法按症状比对）")
        if p.get("composition"):
            shown = "、".join(_fmt_comp(c) for c in p["composition"][:8])
            more = f" 等共 {len(p['composition'])} 味" if len(p["composition"]) > 8 else ""
            lines.append(f"  组成：{shown}{more}")
        if p.get("indications"):
            lines.append(f"  主治（原文）：{p['indications']}")
        if p.get("usage"):
            lines.append(f"  用法（原文）：{p['usage']}")
        if p.get("modification"):
            lines.append(f"  加减：{p['modification'][0][:60]}")
        if p.get("steps"):
            lines.append(f"  操作步骤：{p['steps']} 项（详见原文）")
        if p.get("points"):
            lines.append(f"  涉及穴位：{'、'.join(p['points'][:6])}")
        src = p.get("source") or {}
        loc = src.get("doc_id") or "?"
        if src.get("page"):
            loc += f" 第 {src['page']} 页"
        elif src.get("para"):
            loc += f" 第 {src['para']} 段"
        lines.append(f"  出处：{loc}")
        if p.get("see_also"):
            lines.append(f"  另见：{'；'.join(p['see_also'])}（同名方，未合并，出处各自独立）")
        lines.append(f"  原文：「{p['quote'][:110]}…」")
        if p.get("cases"):
            c0 = p["cases"][0]
            more = f"（另有 {len(p['cases']) - 1} 例）" if len(p["cases"]) > 1 else ""
            # 经验层标注不能省：个案有效不等于人人有效
            lines.append(f"  附医案（经验层·个案，不作为通例）："
                         f"{_brief(c0['text'], 56)}{more}")
        if not _contra_items(p):
            lines.append(f"  约束：{NO_CONTRA}")

    if regimen_block:
        lines.append("")
        lines.append(regimen_block)

    plain = _plain_note([t for p in packs for t in p["matched"]])
    if plain:
        lines.append("")
        lines.append("【大白话】通俗解释，非原文")
        for x in dict.fromkeys(plain):
            lines.append(f"  {x}")

    if dropped or redacted:
        lines.append("")
        msg = []
        if dropped:
            msg.append(f"{dropped} 条记录整条无法回查")
        if redacted:
            msg.append(f"{redacted} 条记录的部分内容无法回查")
        lines.append(f"【已隐去】{'；'.join(msg)}，按规矩不展示无出处的内容。")

    lines.append("")
    lines.append(f"【免责】{DISCLAIMER}")
    return "\n".join(lines)


def _search_layered(query, k, scope, types, layers):
    """按层检索。search() 本身不认识 layers，这里按层收窄数据集实现。"""
    # 空范围不等于全选：必须说清"一份都没选"，不能悄悄查全库
    if scope is not None and len(scope) == 0:
        return {"query": query, "normalized": [], "groups": {},
                "notes": ["未选择任何数据源"], "error": "empty_scope"}
    if not layers:
        return S.search(query, k, scope, types)
    lm = S._layer_map()
    allowed = {d for d, lay in lm.items() if lay in layers}
    scoped = sorted(allowed) if scope is None else sorted(set(scope) & allowed)
    if not scoped:
        return {"query": query, "normalized": [], "groups": {},
                "notes": ["所选数据集中没有符合该层的内容"]}
    return S.search(query, k, scoped, types)


def answer(query, k=3, scope=None, types=None, use_polish=False,
           layers=("input", "managed"),
           with_regimen=True, regimen_negated=None, regimen_k=2):
    """完整链路：安全闸门 → 检索 → 事实组装 → 闸门2 校验 → 展示

    with_regimen 是针灸处方块开关：默认开启，追加三章针灸处方块；
    关掉只关闭展示（方药/技术侧仍是 693 条），不改主检索与既有权重。
    """
    g = guard(query)
    if g:
        title, body = g
        return {"refused": "safety", "text": f"【结论】{title}\n{body}\n\n【免责】{DISCLAIMER}",
                "packs": [], "signatures": []}

    res = _search_layered(query, k, scope, types, layers)
    qa_hits = qa_lookup(query, scope)
    qa_txt = _qa_lines(qa_hits) if qa_hits else ""
    # 医案是经验层：走独立通道，不并入主 packs，展示时标注"个案不作通例"
    case_hits = (case_lookup(query, scope)
                 if not layers or "managed" in layers else [])
    case_txt = _case_lines(case_hits) if case_hits else ""
    regimen_txt, regimen_recs = "", []
    if with_regimen:
        regimen_txt, regimen_recs = _regimen_block(
            query, regimen_k, scope, layers, regimen_negated)
    # 主动安全扫描：在**全部**技术记录里查禁忌字段，不看是否命中检索
    techs = (S.load(scope, types, layers).get("technique") or [])
    retrieved = {rec["record_id"] for hits in res["groups"].values()
                 for _c, _r, rec in hits}
    blocks, cautions = safety_scan(query, techs, retrieved)
    blocked = {b["record"]["record_id"] for b in blocks}

    packs, sigs, dropped, redacted = [], [], 0, 0
    for rt, hits in res["groups"].items():
        for _cov, _raw, rec in hits:
            if rec["record_id"] in blocked:
                continue
            pack = build_fact_pack(rec, query)
            removed = redact_unverified(pack, rec)
            if removed < 0:
                dropped += 1
                continue
            if removed:
                pack["redacted"] = removed
                redacted += 1
            if pack.get("record_type") == "formula":
                key = _norm(pack.get("title") or "")
                others = [x for x in (_dup_index().get(key) or [])
                          if x[2] != rec["record_id"]]
                if others:
                    pack["see_also"] = [f"{d} 第{p}段" for d, p, _ in others[:3]]
            packs.append(pack)
            sigs.append(fact_signature(pack))
    # 双保险：检索层已按 layers 收窄，这里再按 doc 层过滤一次，
    # 避免缓存/旧库导致规范层漏进用户侧答案
    if layers:
        lm = _layer_map()
        packs = [x for x in packs
                 if lm.get((x.get("source") or {}).get("doc_id")) in layers]
        blocks = [b for b in blocks
                  if lm.get(((b.get("record") or {}).get("source") or {}).get("doc_id")) in layers]
        cautions = [c for c in cautions
                    if lm.get(((c.get("record") or {}).get("source") or {}).get("doc_id")) in layers]

    return {"refused": None,
            "text": render(query, packs, res.get("notes"), dropped, k, blocks, cautions,
                           use_polish, scope, redacted, res.get("clarify"),
                           regimen_block=regimen_txt or None,
                           regimen_count=len(regimen_recs),
                           qa_block=qa_txt or None,
                           qa_count=len(qa_hits),
                           case_block=case_txt or None,
                           case_count=len(case_hits)),
            "packs": packs, "signatures": sigs,
            "qa": [h["record"] for h in qa_hits],
            "case": [h["record"] for h in case_hits],
            "blocks": [b["title"] for b in blocks],
            "cautions": [c["title"] for c in cautions],
            "block_details": _safety_details(blocks),
            "caution_details": _safety_details(cautions),
            "regimen": regimen_recs}


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("queries", nargs="+")
    ap.add_argument("-k", type=int, default=3)
    ap.add_argument("--polish", action="store_true",
                    help="用本地模型润色小结句（默认关闭；失败自动回退模板）")
    ap.add_argument("--no-regimen", action="store_true",
                    help="关闭病证教材针灸处方块（默认开启）")
    ap.add_argument("--regimen", action="store_true",
                    help="兼容旧命令；现默认开启，无需再传")
    a = ap.parse_args()
    for q in a.queries:
        r = answer(q, a.k, use_polish=a.polish, with_regimen=not a.no_regimen)
        print("\n" + "=" * 66)
        print(r["text"])
        if r["signatures"]:
            print(f"\n[事实签名] {' '.join(r['signatures'])}")


if __name__ == "__main__":
    main()
