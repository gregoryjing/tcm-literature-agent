# -*- coding: utf-8 -*-
"""search.py —— 跨模态统一检索（方剂 + 技术）

这一层要解决的不是"谁分高"，而是三件在真实问诊里必须成立的事：
  1. **范围**：只在你勾选的数据集里查（doc_id 过滤），不是全库
  2. **分路**：按 record_type 分组返回，各出各的 Top-N
     —— 否则 20 条推拿会把 2 条方剂淹掉，用户会以为方剂库没用
  3. **诚实**：某一路零命中要显式说"该库无"，跟"全库都没有"分开

用法：
    python scripts/search.py "腰疼" --scope 中医医疗技术手册2026
    python scripts/search.py "心慌气短" -k 2
"""
import argparse
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from slots import extract as extract_slots  # noqa: E402
from normalize import build, normalize  # noqa: E402
import semantic_index  # noqa: E402
import records_index as RI  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
FILES = {
    "formula": ROOT / "data" / "03_cir" / "formulas_dedup.jsonl",
    "technique": ROOT / "data" / "03_cir" / "techniques_linked.jsonl",
}
TERMS = ROOT / "data" / "04_terms" / "terms.jsonl"
MANAGED = ROOT / "data" / "datasets"

TERM = [json.loads(l) for l in TERMS.open(encoding="utf-8")]
BY_ID = {t["term_id"]: t for t in TERM}
SURFACE, ORDER, _ = build()
BRIDGE_FILE = ROOT / "config" / "concept_bridge.json"

# 中医病名 ↔ 现代病名：只在检索时互相扩展，不合并术语
# 只连**病名域**：同形词在症状域另有一条（如「失眠」），
# 把症状 id 也拉进来会让桥接变成跨域污染（由不变量测试覆盖）
_CONCEPT2IDS = {}
for t in TERM:
    if t["domain"] != "disease":
        continue
    _CONCEPT2IDS.setdefault(t["canonical"], set()).add(t["term_id"])
BRIDGE = {}
if BRIDGE_FILE.exists():
    for p in json.loads(BRIDGE_FILE.read_text(encoding="utf-8"))["pairs"]:
        lhs = _CONCEPT2IDS.get(p["tcm"], set())
        rhs = set()
        for m in p["modern"]:
            rhs |= _CONCEPT2IDS.get(m, set())
        for a in lhs:
            BRIDGE.setdefault(a, set()).update(rhs)
        for b in rhs:
            BRIDGE.setdefault(b, set()).update(lhs)

# 同形词跨域：`水肿` 在病名域和症状域各有一条，id 不同。
# 记录可能把链接落到任意一个域，检索时必须把同形的另一条也认下，
# 否则「一按一个坑」→ 症状域水肿 → 命中不了病名域水肿的技术（实测漏召回）。
# 只限临床文本域，不含穴位/方名/药名（那些同形多是巧合）。
_NAME_GROUPS = {}
_clin = {}
for t in TERM:
    if t["domain"] in ("disease", "symptom", "tongue", "pulse"):
        _clin.setdefault(t["canonical"], set()).add(t["term_id"])
for ids in _clin.values():
    if len(ids) > 1:
        for i in ids:
            _NAME_GROUPS[i] = ids - {i}
SAME_NAME = _NAME_GROUPS

# 复合包含：查询是「神疲」，记录里写的是「神疲乏力」。
# 两者是不同 term（粒度不同），严格 id 匹配会漏。
# 反向包含（记录词是查询的一部分）已在 normalize 的复合展开里处理。
# 这里只做"查询 ⊂ 记录词"，且降权到 0.6——它比精确命中弱一档。
_COMPOSITE = None


def _composite():
    global _COMPOSITE
    if _COMPOSITE is not None:
        return _COMPOSITE
    clin = [(t["term_id"], t["canonical"]) for t in TERM
            if t["domain"] in ("disease", "symptom", "tongue", "pulse")]
    # 按首字分桶，避免 1000×1000 全量比
    buckets = {}
    for tid, c in clin:
        if 2 <= len(c) <= 10:
            buckets.setdefault(c[0], []).append((tid, c))
    comp = {}
    for tid, c in clin:
        if len(c) < 2:
            continue
        for tid2, c2 in buckets.get(c[0], []):
            if tid2 != tid and c in c2:
                comp.setdefault(tid, set()).add(tid2)
    _COMPOSITE = comp
    return comp


# 穴位通道：单独扫，不混进 normalize 的默认域
# （「太阳」既是穴位也是日常词，放进默认域会误触发；但用户问「合谷能做什么」
#   时必须能认出来——首跑按穴位问 0%，就是漏了这条通道）
POINT_SURF = {}
for t in TERM:
    if t["domain"] != "point":
        continue
    for s in [t["canonical"]] + t.get("aliases", []):
        s = (s or "").strip()
        if len(s) >= 2:
            POINT_SURF.setdefault(s, t["term_id"])
POINT_ORDER = sorted(POINT_SURF, key=len, reverse=True)

# 通用说法 → 技术大类（「艾灸」不指向某一项技术，而是一整类）
MODALITY = {}
if BRIDGE_FILE.exists():
    MODALITY = json.loads(BRIDGE_FILE.read_text(encoding="utf-8")).get(
        "modality_to_category", {}).get("map", {})
MODALITY_ORDER = sorted(MODALITY, key=len, reverse=True)

# 类目核心词不能直接进查询扫描的：这些词在问句里太常见，
# 会把无关查询整类拖进来（「其他类技术」core=「其他」）
_CAT_CORE_BLOCK = {"其他", "一般"}


def modality_terms(q):
    """从查询串里直接扫类目说法（「艾灸能治什么」里的「艾灸」）。

    为什么不能只靠归一：类目词不在归一通道的 surface 里（「艾灸」
    归一不出概念），纯词查询（「拔罐」）命中靠 token 恰好是类目
    子串（"拔罐" in "拔罐类技术"）——纯属巧合。查询带上「能治什么」
    这类口语尾巴后 token 变成整串，通道即废。真实用户几乎不会
    只打两个字（「艾灸能治什么」这类查询会零结果）。
    """
    buf = q or ""
    hits = []
    for s in MODALITY_ORDER:
        if s in buf:
            hits.append(s)
            buf = buf.replace(s, "\u0000" * len(s))
    return hits


def point_ids(q):
    buf = q or ""
    hits = []
    for s in POINT_ORDER:
        if s in buf:
            hits.append(POINT_SURF[s])
            buf = buf.replace(s, "\u0000")
    return hits


def _scope_ids(scope):
    """把勾选解析成 doc_id 集合：支持 provider（登记表存在时）。

    登记表缺失时回退成旧的字符串集合——不能因为一个新功能没建库，
    整个检索就不可用。
    """
    if isinstance(scope, str):
        # 单个 doc_id 传成字符串时，set("abc") 会拆成字符——静默查不到东西。
        # 这种"能跑但结果为空"的错最难发现，必须在入口就归一。
        scope = [scope]
    try:
        import docs_db
        got = docs_db.resolve_scope(scope)
        if got is not None:
            return got
    except Exception:
        pass
    return set(scope)


_LAYER = None


def _layer_map():
    """doc_id -> layer（spec 规范 / input 录入）。缺库返回空，不影响检索。"""
    global _LAYER
    if _LAYER is None:
        try:
            import docs_db
            _LAYER = {d["doc_id"]: d.get("layer") for d in docs_db.doc_summary()}
        except Exception:
            _LAYER = {}
    return _LAYER


def load(scope=None, types=None, layers=None):
    """按类型、按 doc 加载。分片的意义就在这里：没选的不读进内存。

    W6：优先读 SQLite 读索引；索引缺失/损坏/构建失败时自动回退 jsonl，
    保证检索可用性，且对外返回结构完全不变。
    """
    con = None
    try:
        import records_index as RI
        con = RI.ready()
        if con is not None:
            return _load_indexed(con, scope, types, layers)
    except Exception:
        pass
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass
    return _load_legacy(scope, types, layers)


def _load_indexed(con, scope=None, types=None, layers=None):
    import records_index as RI
    out = {}
    allowed = _scope_ids(scope) if scope else None
    layer_map = _layer_map() if layers else None
    for rt, p in FILES.items():
        if types and rt not in types:
            continue
        if not p.exists():
            continue
        out[rt] = RI.fetch_builtin(con, rt, allowed, layers, layer_map)
    # 上传数据：只在显式 scope 内加载；scope=None 时排除，保护闭卷基线
    if scope is not None and (not layers or "managed" in layers):
        # A 方案第三步：优先读主存库；ZHENGLIU_STORE_READ=0 或库不可用时回退索引
        _rows = None
        if _store_read_enabled():
            try:
                import store_db
                _rows = store_db.load_managed(set(scope), types)
            except Exception:
                _rows = None
        if _rows is not None:
            for rt, rws in _rows.items():
                out.setdefault(rt, []).extend(rws)
        else:
            try:
                for rt, rows in RI.fetch_managed(con, set(scope), types).items():
                    out.setdefault(rt, []).extend(rows)
            except Exception:
                pass
    return out


def _store_read_enabled():
    import os
    return os.environ.get("ZHENGLIU_STORE_READ", "1") != "0"


def _load_legacy(scope=None, types=None, layers=None):
    out = {}
    allowed = _scope_ids(scope) if scope else None
    for rt, p in FILES.items():
        if types and rt not in types:
            continue
        if not p.exists():
            continue
        rows = [json.loads(l) for l in p.open(encoding="utf-8")]
        rows = [r for r in rows if not r.get("variant_of")]      # 只用主记录
        if layers:
            lm = _layer_map()
            rows = [r for r in rows if lm.get(r["source"]["doc_id"]) in layers]
        if allowed is not None:
            rows = [r for r in rows if r["source"]["doc_id"] in allowed]
        out[rt] = rows
    # 上传数据：只在显式 scope 内加载；scope=None 时排除，保护闭卷基线
    if scope is not None and (not layers or "managed" in layers):
        try:
            import data_admin
            for rt, rows in data_admin.managed_records(scope, types).items():
                out.setdefault(rt, []).extend(rows)
        except Exception:
            pass
    return out


def _name(r):
    b = r.get("body", {})
    return (b.get("formula_name") or b.get("tech_name")
            or b.get("chief_complaint") or r.get("record_id"))


STOP_WORDS = {"技术", "疗法", "方法", "治疗", "什么", "怎么", "哪些", "可以", "能治"}


def _name_core(name):
    """去掉括号补充说明：「拔罐（留罐、闪罐、走罐）技术」→「拔罐技术」"""
    if not name:
        return name
    return re.sub(r"[（(][^）)]*[）)]", "", name).strip()


def _name_score(tokens, name):
    """名字直查：两个方向都认，但要求覆盖度够。

    - name 出现在 query 里：「益肾通窍汤治什么」→ 命中「益肾通窍汤」
    - query 出现在 name 里：「针刀」→ 命中「针刀技术」（覆盖 2/4）

    第二个方向早期被禁掉了，理由是破坏幂等；实际根因是**用原始字符串比**。
    改成按归一后的 token 比之后，「颈椎病」和「颈椎病,颈椎病」的 token 集合
    一样，幂等自然成立。

    覆盖度阈值 0.5：低于一半说明只是字面偶然重叠（「拔罐」对
    「拔罐（留罐、闪罐、走罐）技术」只有 2/14，不该算名字命中，
    它应该走类目通道）。
    """
    if not name or len(name) < 2:
        return 0.0
    core = _name_core(name)
    best = 0.0
    for tk in tokens:
        if not tk or tk in STOP_WORDS or len(tk) < 2:
            continue
        # 精确相等（含去括号后相等）> 名字出现在问句里 > 问句是名字的一部分
        if tk == name or tk == core:
            return 1.2
        if name in tk:
            best = max(best, 1.0)
        elif tk in name and len(tk) >= max(2, len(name) * 0.5):
            best = max(best, 1.0)
    return best


def _variants(q):
    """查询的形态变体：剥掉「技术/疗法/治疗」这类后缀。

    「拔罐技术」和「拔罐」是同一个意思，但字面不同：
    前者既不在名字里（名字是「拔罐（留罐…）技术」），也不在类目里。
    """
    out = [(q or "").strip()]
    for suf in ("技术", "疗法", "治疗", "方法", "操作"):
        base = out[0]
        if base.endswith(suf) and len(base) > len(suf) + 1:
            out.append(base[: -len(suf)])
            break
    return [x for x in out if x]


def _cat_core(category):
    """「拔罐类技术」→「拔罐」：类目核心词，直接在查询里扫。

    覆盖 MODALITY 表没收的说法（「拔罐」不在表里，只有「火罐」「拔火罐」，
    但「拔罐怎么操作」必须能命中拔罐类）。
    """
    if not category:
        return ""
    core = category[:-3] if category.endswith("类技术") else category
    return core if len(core) >= 2 and core not in _CAT_CORE_BLOCK else ""


def _category_hit(q, tokens, category):
    """类目命中：「拔罐」「推拿」这类词说的是整类技术，不是某一项。

    单独一路，分数低于名字命中——用户说「推拿」时，他要的是那一类，
    不是某一项具体技术排第一。

    三种命中方式（任一即可）：
    - 类目核心词出现在查询里：「拔罐怎么操作」→ core「拔罐」
    - MODALITY 映射值（经 cat_tokens 带入）：「艾灸」→「灸类技术」
    - token 是类目子串（纯词巧合路径，保留兼容）：「拔罐」in「拔罐类技术」
    """
    if not category:
        return False
    core = _cat_core(category)
    if core and core in (q or ""):
        return True
    for tk in tokens:
        if not tk or tk in STOP_WORDS or len(tk) < 2:
            continue
        if tk in category:
            return True
    return False


def _profile(r):
    """这条记录支持哪些检索维度——不支持就不能假装查过"""
    c = r.get("clinical", {})
    dims = []
    if c.get("disease"):
        dims.append("disease")
    if c.get("symptoms"):
        dims.append("symptom")
    if c.get("syndrome"):
        dims.append("syndrome")
    if c.get("points"):
        dims.append("point")
    if r["record_type"] == "formula" and r["body"].get("composition"):
        dims.append("herb")
    return dims


# ── IDF：区分"命中泛词"和"命中专词" ────────────────────────────────
# 「中风偏瘫」拆出「中风」和「中风偏瘫」两个概念，若等权，只命中「中风」的
# 记录会和命中「中风偏瘫」的记录同分，具体的那条被挤出 Top-K（闭卷首跑踩到）。
_DF = None


def _idf(idset_pool=None):
    global _DF
    if _DF is not None:
        return _DF
    # W6：IDF 也走索引；索引不可用时回退下面的 jsonl 扫描
    try:
        import records_index as RI
        got = RI.idf()
        if got is not None:
            _DF = got
            return _DF
    except Exception:
        pass
    df = {}
    n = 0
    for rt, p in FILES.items():
        if not p.exists():
            continue
        for line in p.open(encoding="utf-8"):
            r = json.loads(line)
            if r.get("variant_of"):
                continue
            n += 1
            c = r.get("clinical", {})
            seen = set(c.get("disease") or []) | set(c.get("symptoms") or []) \
                | set(c.get("syndrome") or []) | set(c.get("points") or [])
            for i in seen:
                df[i] = df.get(i, 0) + 1
    _DF = (df, max(1, n))
    return _DF


def _w(tid):
    import math
    df, n = _idf()
    return math.log((n + 1) / (df.get(tid, 1) + 1)) + 1.0


def _loc(r):
    """出处：docx 没有页码，用段落号；PDF 用正文页 + PDF 页"""
    s = r.get("source") or {}
    doc = s.get("doc_id") or "?"
    if s.get("page"):
        return f"{doc} p{s['page']}" + (f"（PDF {s['pdf_page']}）" if s.get("pdf_page") else "")
    if s.get("para"):
        return f"{doc} 第{s['para']}段"
    return f"{doc}（无定位）"


def _snippet(r):
    b = r.get("body", {})
    if r["record_type"] == "formula":
        comp = "、".join(f"{c.get('herb_raw','')}{c.get('dose') or ''}{c.get('unit') or ''}"
                        for c in (b.get("composition") or [])[:4])
        # expert 在外壳上，不在 body 里——取 body.expert 会一律显示「佚名」
        return f"{r.get('expert') or '佚名'}｜{comp}"
    if r["record_type"] == "case":
        plan = b.get("plan_raw") or {}
        n = sum(len(v or []) for v in plan.values())
        return f"{r.get('expert') or '佚名'}｜{b.get('syndrome_dx') or '未辨证'}｜方案 {n} 项"
    return f"{b.get('category','')}｜步骤 {len(b.get('steps') or [])} 项"


def expand_ids(base_ids):
    """把一组 term_id 扩展成"检索上等价"的集合（桥接 + 同形 + 复合包含）。

    评测集要用同一个扩展，否则「正确答案集」和「检索结果」口径不一致，
    会互相误判。所以抽出来共用。
    """
    exp = set(base_ids)
    factor = {i: 1.0 for i in base_ids}
    for i in base_ids:
        for j in BRIDGE.get(i, set()) | SAME_NAME.get(i, set()):
            exp.add(j)
            factor[j] = max(factor.get(j, 0.0), 0.9)
        for j in _composite().get(i, set()):
            exp.add(j)
            factor[j] = max(factor.get(j, 0.0), 0.6)
    return exp, factor


def _is_uploaded(r):
    """上传资料（managed/input）才做规范词近邻补召回，内置手册维持精确匹配。"""
    doc = (r.get("source") or {}).get("doc_id")
    return bool(doc) and _layer_map().get(doc) in ("managed", "input")


def _band(score):
    """分数分档：对外只给 high/middle/low，不暴露小数。"""
    if score >= 0.80:
        return "high"
    if score >= 0.65:
        return "middle"
    return "low"


def _near_misses(q, base_ids):
    """零命中时的解释材料：规范库接近哪些词、为什么没有命中。

    两类来源：
      1) 规则已经归一出的规范词——规范库有，但所选资料里没有对应实体；
      2) 语义候选（阈值降到 0.5 仅用于解释）——与描述接近但没达到匹配阈值。
    只用于展示，不参与检索打分。
    """
    out, seen = [], set()
    for i in base_ids:
        t = BY_ID.get(i)
        if not t or t["canonical"] in seen:
            continue
        seen.add(t["canonical"])
        out.append({"canonical": t["canonical"], "domain": t.get("domain"),
                    "band": "high",
                    "reason": "规范库有此词，但所选范围内没有对应记载"})
        if len(out) >= 2:
            break
    try:
        raw = semantic_index.candidates(q, top_k=5, threshold=0.5)
    except Exception:
        raw = []
    for h in raw:
        name = h.get("canonical")
        if not name or name in seen:
            continue
        seen.add(name)
        out.append({"canonical": name, "domain": h.get("domain"),
                    "band": _band(h.get("score") or 0),
                    "reason": ("与描述接近，但未达到匹配阈值"
                               if (h.get("score") or 0) < semantic_index.MIN_SCORE
                               else "规范库有此词，但所选范围内没有对应记载")})
        if len(out) >= 3:
            break
    return out[:3]


def search(q, k=3, scope=None, types=None):
    # k 必须显式钳制。Python 里 hits[:-1] 会把 -1 变成"去掉最后一条"，
    # 传 -1 时静默返回 39 条——这种"看起来有结果"的错误最难发现。
    if not isinstance(k, int) or k < 0:
        raise ValueError(f"k 必须是非负整数，收到 {k!r}")
    # scope=[] 表示"一份都没选"，不等于"不限制"。
    # 早期实现用 if scope: 判断，空列表走了"不限制"分支，用户取消全选反而看到全库结果。
    if scope is not None and len(scope) == 0:
        return {"query": q, "normalized": [], "groups": {},
                "notes": ["未选择任何数据源"], "error": "empty_scope"}

    data = load(scope, types)
    # 集合级收窄：默认关闭（ZHENGLIU_ROUTE_SCOPE=1 开启）；
    # 收窄后为空会原样回退，保证不会因为路由误差丢结果。
    try:
        import route_scope as RS
        data = RS.filter_records(data, q, scope)
    except Exception:
        pass
    # 槽位抽取（含否定作用域）：「不头疼就是头晕」的正向集合只有头晕。
    # 否定的概念不进 base_ids，就不会拿到任何正向加分——这正是
    # 不变量「否定保留」的落点。
    ids, _neg, _trace = extract_slots(q, SURFACE, ORDER, BY_ID)
    base_ids = set(ids) | set(point_ids(q))
    # 语义召回：规则一个词都没抽出来时，用术语向量补候选。
    # 规则已命中时不扩散，避免把「乏力」悄悄扩成「神疲乏力」改变原有排序；
    # 规则命中但还有口语片段的，由 dialogue 层先把语义候选并入查询。
    sem_hits, sem_src = [], "none"
    if semantic_index.enabled() and not base_ids:
        try:
            raw_sem = semantic_index.candidates(
                q, top_k=5, threshold=semantic_index.MIN_SCORE)
            sem_hits, sem_src = semantic_index.rerank(q, raw_sem)
        except Exception:
            sem_hits, sem_src = [], "none"
    sem_ids = {h["term_id"] for h in sem_hits} - set(_neg) - base_ids
    # 桥接扩展：问「腰疼」也要能命中写「腰痹」的记录
    exp_ids, factor = expand_ids(base_ids)
    for sid in sem_ids:
        exp_ids.add(sid)
        factor[sid] = max(factor.get(sid, 0.0), 0.7)
    idset = exp_ids
    q_concepts = {BY_ID[i]["canonical"] for i in base_ids if i in BY_ID}
    q_concepts |= {h["canonical"] for h in sem_hits if h["term_id"] in sem_ids}
    canon = sorted(q_concepts)
    groups, notes = {}, []

    # ① 名称直查（「柴胡解毒汤治什么」不需要语义）
    # 权重用名字长度：「抑激止泻汤治什么」同时命中「抑激止泻汤」和「止泻汤」，
    # 等权时短名会靠 record_id 侥幸排前面，问的明明是长名
    tokens = [BY_ID[i]["canonical"] for i in base_ids if i in BY_ID] + _variants(q)
    named = set()
    for rt, rows in data.items():
        if rt == "qa":
            continue
        for r in rows:
            nm = _name(r)
            sc = _name_score(tokens, nm)
            if sc:
                groups.setdefault(rt, []).append((sc, len(nm), r))
                named.add(r["record_id"])

    # ①b 类目通道：「拔罐」「推拿」「艾灸」问的是一整类，不是某一项。
    # 类目词不走归一（「艾灸」归一不出概念），必须从查询串里直接扫
    # MODALITY key；否则查询带上「能治什么」尾巴后通道整体失效（实测）。
    mod_hits = modality_terms(q)
    cat_tokens = list(tokens) + [MODALITY[t] for t in set(mod_hits)
                                 | {t for t in tokens if t in MODALITY}]
    for rt, rows in data.items():
        if rt == "qa":
            continue
        for r in rows:
            if r["record_id"] in named:
                continue
            cat = r["body"].get("category")
            if _category_hit(q, cat_tokens, cat):
                groups.setdefault(rt, []).append((0.85, 1, r))

    # ② 字段匹配：病名 / 症状 / 穴位
    # record_terms 预筛：只遍历含任一查询实体的记录；索引不可用时退回遍历全集
    pre_ok = None
    if os.environ.get("ZHENGLIU_TERM_INDEX", "1") not in ("0", "false", "False"):
        # 预筛必须包含规范词近邻，否则「支气管炎」会在预筛阶段
        # 就把只写了「慢性支气管炎」的记录排掉，邻域补召回永远走不到。
        # 只对查询真实抽到/语义召回的词扩展，不含复合扩展词——否则
        # 「纳呆」扩出「纳呆多痰」会把只写「痰多」的记录误放进来。
        pre_ids = set(idset)
        for i in (base_ids | sem_ids):
            for h in semantic_index.neighbors(i):
                pre_ids.add(h["term_id"])
        pre_ok = RI.records_with_terms(pre_ids)
    for rt, rows in data.items():
        if rt == "qa":
            continue
        for r in rows:
            if pre_ok is not None and r["record_id"] not in pre_ok:
                continue
            c = r.get("clinical", {})
            hit_dis = set(c.get("disease") or []) & idset
            hit_sym = set(c.get("symptoms") or []) & idset
            hit_syn = set(c.get("syndrome") or []) & idset
            hit_pt = set(c.get("points") or []) & idset
            # 规范词近邻补召回：查询与记录各自归一到了不同词（如
            # 食欲不振 / 不思饮食 0.871、哮喘 / 支气管哮喘 0.913）。
            # 只在精确命中为空时启用，不改变已命中记录的分数与排序。
            nbr = set()
            if not (hit_dis or hit_sym or hit_syn or hit_pt) and _is_uploaded(r):
                focus = base_ids | sem_ids
                for key in ("disease", "symptoms", "syndrome", "points"):
                    for rid in (c.get(key) or []):
                        for h in semantic_index.neighbors(rid):
                            if h["term_id"] in focus:
                                nbr.add(h["term_id"])
            if not (hit_dis or hit_sym or hit_syn or hit_pt or nbr):
                continue
            dims = _profile(r)          # 记录本来支持的维度
            weighted = 0
            if "disease" in dims and hit_dis:
                weighted += 2 * len(hit_dis)
            if "symptom" in dims and hit_sym:
                weighted += 1 * len(hit_sym)
            if "syndrome" in dims and hit_syn:
                weighted += 1 * len(hit_syn)
            if "point" in dims and hit_pt:
                weighted += 1 * len(hit_pt)
            if nbr:
                weighted += len(nbr)
            if not weighted:
                continue
            matched = {BY_ID[i]["canonical"]
                       for i in (hit_dis | hit_sym | hit_syn | hit_pt | nbr)
                       if i in BY_ID}
            # IDF 加权：命中「中风偏瘫」比命中「中风」更有信息量
            # 低置信补链（模型裁决、原文可定位但向量不同意）按 0.6 降权，
            # 保证它能被检索到，但排在双源一致的记录之后。
            low_ids = {x.get("term_id")
                       for x in ((r.get("extra") or {}).get("semantic_links") or [])
                       if x.get("low_confidence")}
            w_hit = sum(_w(i) * (0.6 if i in low_ids else factor.get(i, 1.0))
                        for i in (hit_dis | hit_sym | hit_syn | hit_pt))
            # 近邻命中按 0.7 降权：它是"说法不同"，不是原文一模一样
            w_hit += 0.7 * sum(_w(i) for i in nbr)
            w_all = (sum(_w(i) for i in base_ids)
                     + 0.7 * sum(_w(i) for i in sem_ids)) or 1.0
            cov = min(1.0, w_hit / w_all)
            groups.setdefault(rt, []).append((cov, weighted, r))

    # 去重 + 组内排序（覆盖率 → 命中数 → record_id，平局可复现）
    out = {}
    for rt, hits in groups.items():
        seen, uniq = set(), []
        for h in hits:
            rid = h[2]["record_id"]
            if rid in seen:
                continue
            seen.add(rid)
            uniq.append(h)
        uniq.sort(key=lambda x: (-x[0], -x[1], x[2]["record_id"]))
        top = uniq[:k]
        if top:                      # k=0 时不要留一个空组，前端会画空卡片
            out[rt] = top

    # ③ 该有的组没命中，要显式说明
    for rt in FILES:
        if types and rt not in types:
            continue
        if rt not in out:
            n_in_scope = len(data.get(rt, []))
            notes.append(f"{rt}：本范围内 {n_in_scope} 条，无匹配"
                         if n_in_scope else f"{rt}：范围内未加载任何记录")
    # 零命中且查询里有可细分概念时，给一句"更具体是哪一种"——
    # 不硬猜，也不只说"没找到"（5.3 的最小落地）
    clarify = None
    if not out:
        try:
            import slots as _SL
            clarify = _SL.clarify_question(q, ids, BY_ID)
        except Exception:
            clarify = None
    res = {"query": q, "normalized": canon, "groups": out, "notes": notes}
    if not out:
        res["near_misses"] = _near_misses(q, base_ids)
    if sem_hits:
        res["semantic"] = [h for h in sem_hits if h["term_id"] in sem_ids]
        res["semantic_source"] = sem_src
    if clarify:
        res["clarify"] = clarify
    return res


def render(res, k=3):
    print(f"\n问：「{res['query']}」")
    if res["normalized"]:
        print(f"归一：{'、'.join(dict.fromkeys(res['normalized']))}")
    if not res["groups"]:
        for n in res["notes"]:
            print(f"  · {n}")
        if res.get("clarify"):
            print(f"  → {res['clarify']}")
        print("  ❌ 无结果")
        return
    label = {"formula": "方药", "technique": "外治技术"}
    for rt, hits in res["groups"].items():
        print(f"\n  【{label.get(rt, rt)}】{len(hits)} 条")
        for cov, raw, r in hits:
            print(f"    {cov:.2f}  {_name(r)[:24]:24s} {_snippet(r)[:44]}")
            print(f"          出处：{_loc(r)}")
    for n in res["notes"]:
        print(f"\n  · {n}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("queries", nargs="+")
    ap.add_argument("-k", type=int, default=3)
    ap.add_argument("--scope", nargs="*", default=None,
                    help="只在这些 doc_id 里查（对应 UI 勾选）")
    a = ap.parse_args()
    for q in a.queries:
        render(search(q, a.k, a.scope), a.k)


if __name__ == "__main__":
    main()
