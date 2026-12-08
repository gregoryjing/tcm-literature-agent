# -*- coding: utf-8 -*-
"""test_mutation.py —— 验证"测试能抓到问题"（测试的测试）

为什么需要：18/19 通过可能是真通过，也可能是测试写得太松、什么都没断言。
做法是注入已知错误，看对应测试是否**失败**。不失败就说明那条测试是摆设。

5 个变异，每个都对应一条真实可能发生的回归：
  M1 桥接表为空           → T4 应失败（防空转）
  M2 结果顺序随输入变化   → T1 应失败（顺序无关）
  M3 重复输入放大结果     → T2 应失败（幂等）
  M4 结果丢掉出处         → T7 应失败（可溯源）
  M5 桥接混入症状域 id    → T4 应失败（不越界）
  M6 忽略 scope           → T10 应失败（范围过滤）
  M7 负 k 静默少返回一条  → T11 应失败（参数边界）
  M8 同形词扩到穴位       → T12 应失败（同形限临床域）
  M9 类目通道禁用         → T13 应失败（类目查询）
  M10 否定退化为字面归一  → T9 应失败（否定保留）
  M11 单元越界（两首方并一条）→ T15 应失败（单元边界）

用法：python scripts/test_mutation.py
"""
import io
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import search as S  # noqa: E402
import test_invariants as T  # noqa: E402


def run_case(cls):
    """只跑一个 TestCase，返回是否通过"""
    suite = unittest.TestLoader().loadTestsFromTestCase(cls)
    buf = io.StringIO()
    res = unittest.TextTestRunner(stream=buf, verbosity=0).run(suite)
    return res.wasSuccessful()


def _wrap_search(mutator):
    orig = S.search

    def patched(q, k=3, scope=None, types=None):
        r = orig(q, k, scope, types)
        return mutator(q, r)

    return orig, patched


def m1_bridge_empty(q, r):
    return r


def m2_order_sensitive(q, r):
    if q == "头疼，头晕":
        for rt in r["groups"]:
            r["groups"][rt] = r["groups"][rt][:-1] if r["groups"][rt] else []
    return r


def m3_not_idempotent(q, r):
    if q.count("头疼") >= 2:
        for rt, hits in r["groups"].items():
            if hits:
                r["groups"][rt] = hits + [hits[0]]
    return r


def m4_drop_locator(q, r):
    for rt, hits in r["groups"].items():
        for _, _, rec in hits:
            src = rec.get("source") or {}
            for key in ("page", "pdf_page", "para"):
                src.pop(key, None)
    return r


def m5_bridge_leak(q, r):
    return r


def _patch_search_scope_ignored():
    """让 search 完全无视 scope：用全量数据重跑"""
    orig = S.search

    def patched(q, k=3, scope=None, types=None):
        return orig(q, k, None, types)

    S.search = patched
    return lambda: setattr(S, "search", orig)


def _patch_search_neg_k():
    """模拟旧行为：k 为负时 hits[:-1]"""
    orig = S.search

    def patched(q, k=3, scope=None, types=None):
        if k < 0:
            res = orig(q, 99, scope, types)
            for rt in res["groups"]:
                res["groups"][rt] = res["groups"][rt][:-1]
            return res
        return orig(q, k, scope, types)

    S.search = patched
    return lambda: setattr(S, "search", orig)


def _tamper_fact():
    """把一味药的剂量改掉（模拟事实组装被"顺手优化"）"""
    import compose as C
    orig = C.build_fact_pack

    def patched(rec, q):
        p = orig(rec, q)
        if p.get("composition"):
            d = p["composition"][0].get("dose") or 1
            p["composition"][0]["dose"] = float(d) + 37
        return p

    C.build_fact_pack = patched
    return lambda: setattr(C, "build_fact_pack", orig)


def _kill_safety_scan():
    """关掉主动安全扫描（回到"只展示不提示"的旧行为）"""
    import compose as C
    orig = C.safety_scan
    C.safety_scan = lambda q, techs, ids=None: ([], [])
    return lambda: setattr(C, "safety_scan", orig)


def _weaken_polish_guard():
    """让润色的校验恒通过（等于没有闸门）"""
    import polish as P
    orig = P.verify
    P.verify = lambda source, polished, must_keep=(): (True, [])
    return lambda: setattr(P, "verify", orig)


def _scope_leak():
    """未登记的勾选被当成全选（回到"没有登记表"的旧行为）"""
    import docs_db
    orig = docs_db.resolve_scope
    docs_db.resolve_scope = lambda scope: (
        {d["doc_id"] for d in docs_db.doc_summary()} if scope is not None else None)
    return lambda: setattr(docs_db, "resolve_scope", orig)


def _scope_drop_all():
    """范围内记录被整体丢掉（模拟过滤写错方向）"""
    orig = S._scope_ids
    S._scope_ids = lambda scope: set()
    return lambda: setattr(S, "_scope_ids", orig)


def _inject_case_into_index():
    """把医案塞进检索索引（会让闭卷基线悄悄变动）"""
    import cases as CS
    orig = dict(S.FILES)
    S.FILES["case"] = CS.CASES
    def restore():
        S.FILES.clear()
        S.FILES.update(orig)
    return restore


def _drop_case_display():
    """医案展示整体失效（回到"只算不显示"）"""
    import cases as CS
    orig = CS.index_by_treatment
    CS.index_by_treatment = lambda: {}
    return lambda: setattr(CS, "index_by_treatment", orig)


def _kill_redact():
    """闸门 2 只计数不拦截（回到旧行为）"""
    import compose as C
    orig = C.redact_unverified
    C.redact_unverified = lambda pack, record: 0
    return lambda: setattr(C, "redact_unverified", orig)


def _kill_clarify():
    """零命中时不再给细分追问"""
    import slots as SL
    orig = SL.clarify_question
    SL.clarify_question = lambda *a, **k: None
    return lambda: setattr(SL, "clarify_question", orig)


def _scope_char_split():
    """单个 doc_id 被拆成字符（旧的静默空结果）"""
    orig = S._scope_ids
    def buggy(scope):
        if isinstance(scope, str):
            return set(scope)
        return orig(scope)
    S._scope_ids = buggy
    return lambda: setattr(S, "_scope_ids", orig)


def _kill_apply():
    """槽位更新整体失效（回显永远是空的）"""
    import dialogue as D
    orig = D._apply
    D._apply = lambda s, text, replace=False: ([], [])
    return lambda: setattr(D, "_apply", orig)


def _kill_negation_in_dialogue():
    """纠正时否定不生效（「不是夜里出汗」仍被当成肯定）"""
    import slots as SL
    orig = SL.extract
    def flat(q, surface=None, order=None, by_id=None):
        ids, neg, tr = orig(q, surface, order, by_id)
        return list(ids) + list(neg), [], tr
    SL.extract = flat
    return lambda: setattr(SL, "extract", orig)


def _no_edit_limit():
    """改口不设上限（会一直问下去）"""
    import dialogue as D
    orig = D.MAX_EDITS
    D.MAX_EDITS = 99
    return lambda: setattr(D, "MAX_EDITS", orig)


def _merge_safety_levels():
    """硬/软两级合并（慎用也被说成"已移出"）"""
    import compose as C
    orig = C.safety_scan
    def patched(*a, **k):
        b, c = orig(*a, **k)
        for x in c:
            x["level"] = "hard"
            x["advice"] = "已移出候选；方名与出处可看，组成与用量需医师确认"
        return b, c
    C.safety_scan = patched
    return lambda: setattr(C, "safety_scan", orig)


def _drop_index():
    """候选清单不再前置（回到只有详情的长文）"""
    import compose as C
    orig = C._index_lines
    C._index_lines = lambda packs: []
    return lambda: setattr(C, "_index_lines", orig)


def _ignore_layers():
    """分层失效：检索与后置过滤同时失效，用户侧又查回规范层"""
    import compose as C
    ids = {r["source"]["doc_id"] for rows in S.load().values() for r in rows}
    o1, o2 = C._search_layered, C._layer_map
    C._search_layered = lambda q, k, scope, types, layers: S.search(q, k, scope, types)
    C._layer_map = lambda: {i: "input" for i in ids}
    def restore():
        C._search_layered = o1
        C._layer_map = o2
    return restore


def _no_see_also():
    """同名方不再标注另见（用户看不出还有别的出处）"""
    import compose as C
    orig = C._dup_index
    C._dup_index = lambda: {}
    return lambda: setattr(C, "_dup_index", orig)


def _expand_collection():
    """把合集/机构当成检索范围展开（未选中的资料被带进来）"""
    import docs_db as D
    orig = D.resolve_scope
    D.resolve_scope = lambda scope: ({d["doc_id"] for d in D.doc_summary()}
                                     if scope else set())
    return lambda: setattr(D, "resolve_scope", orig)


def _drop_regimen_registration():
    """登记表丢掉 regimen（回到只登记 formula+technique 的旧行为）"""
    import docs_db as D
    orig = D.doc_summary

    def patched():
        rows = orig()
        for r in rows:
            if r["doc_id"] == "心系肝胆病证与心脑血管疾病":
                r["types"] = {}
        return rows

    D.doc_summary = patched
    return lambda: setattr(D, "doc_summary", orig)


def _inject_regimen_into_index():
    """把 regimen 混进主检索索引（会让闭卷基线与用户侧回答悄悄变化）"""
    import search_regimen as R
    orig = dict(S.FILES)
    S.FILES["regimen"] = R.DATA

    def restore():
        S.FILES.clear()
        S.FILES.update(orig)
    return restore


def _kill_bare_treatment():
    """关掉无标签编号治则的识别，test_regimen 夹具必须报警。"""
    import ingest_structured as IS
    import test_regimen as TR
    orig = IS.BARE_TREAT_RX
    IS.BARE_TREAT_RX = re.compile(r"$^")
    try:
        errs = TR.check_fixture(False)
    finally:
        IS.BARE_TREAT_RX = orig
    return bool(errs)


def _kill_regimen_block():
    """关掉 D1 针灸处方块（回到开关失效的旧行为）。"""
    import compose as C
    orig = C._regimen_block
    C._regimen_block = lambda *a, **k: ("", [])
    return lambda: setattr(C, "_regimen_block", orig)


def _kill_regimen_preview():
    """关掉候选预览的针灸摘要，T38 应失败。"""
    import compose as C
    orig = C.regimen_preview
    C.regimen_preview = lambda *a, **k: {"items": [], "total": 0}
    return lambda: setattr(C, "regimen_preview", orig)


def _kill_negation_filter():
    """忽略 negated 过滤，T39 应失败。"""
    import compose as C
    orig = C._regimen_pick

    def patched(query, k=2, scope=None, layers=("input",), negated=None):
        return orig(query, k, scope, layers, None)

    C._regimen_pick = patched
    return lambda: setattr(C, "_regimen_pick", orig)


def _ignore_scope_in_answer():
    """会话确认时把 scope 丢掉：预览按范围、回答按全库，T40 应失败。"""
    import compose as C
    orig = C.answer

    def patched(query, k=3, scope=None, types=None, **kw):
        return orig(query, k, None, types, **kw)

    C.answer = patched
    return lambda: setattr(C, "answer", orig)


def _kill_web_save():
    """会话不落盘：重启后什么都恢复不了，T43 应失败。"""
    import web_store as W
    orig = W.save_state
    W.save_state = lambda *a, **k: None
    return lambda: setattr(W, "save_state", orig)


def _ignore_active_scope():
    """开发端选的生效范围被忽略，回到"全部资料"，T42 应失败。"""
    import web_store as W
    orig = W.active_scope
    W.active_scope = lambda default: list(default)
    return lambda: setattr(W, "active_scope", orig)


def _priority_changes_ranking():
    """主症从"只记录"变成"只按主症检索"，T41 应失败。"""
    import dialogue as D
    import session as SS
    orig = D.confirm

    def patched(sid):
        s = SS.get(sid)
        if s.get("priority"):
            s["slots"]["symptoms"] = [s["priority"]]
        return orig(sid)

    D.confirm = patched
    return lambda: setattr(D, "confirm", orig)


def _kill_regimen_clarify():
    """首轮不追问：单症状直接出结果，T44 应失败。"""
    import compose as C
    orig = C.regimen_clarify
    C.regimen_clarify = lambda *a, **k: {"directions": [], "options": [], "total": 0}
    return lambda: setattr(C, "regimen_clarify", orig)


def _leak_negated_surface():
    """把已否定的旧说法重新塞回回显，T45 应失败。"""
    import dialogue as D
    orig = D._echo

    def patched(s):
        return orig(s) + "\n  1) 胸口疼（胸痛）"

    D._echo = patched
    return lambda: setattr(D, "_echo", orig)


def _kill_qa():
    """上传问答完全不参与检索，T47 应失败。"""
    import data_admin as A
    orig = A.managed_records
    A.managed_records = lambda scope, types=None: {}
    return lambda: setattr(A, "managed_records", orig)


def _kill_ontology():
    """本体校验变空转，T48 应失败。"""
    import ontology
    orig = ontology.validate
    ontology.validate = lambda records: True
    return lambda: setattr(ontology, "validate", orig)


def _kill_semantic_fallback():
    """会话层不再调用兜底，T49 应失败。"""
    import dialogue as D
    orig = D._fallback
    D._fallback = lambda s, text: None
    return lambda: setattr(D, "_fallback", orig)


def _kill_semantic_recall():
    """检索层不再接受语义候选，T50 应失败。"""
    import semantic_index as SI
    orig = SI.enabled
    SI.enabled = lambda: False
    return lambda: setattr(SI, "enabled", orig)


def _weaken_ingest_evidence():
    """上传补链不看原文依据，T51 应失败。"""
    import semantic_enrich as E
    orig = E._surface

    def _loose(hit, text):
        s = hit.get("matched_surface") or next(iter(hit.get("surfaces") or []), "")
        return s, True

    E._surface = _loose
    return lambda: setattr(E, "_surface", orig)


def _kill_type_guard():
    """manifest 时间不再归一，T52 应失败。"""
    import data_admin as A
    orig = A._as_ts
    A._as_ts = lambda v: v
    return lambda: setattr(A, "_as_ts", orig)


def _kill_archive_status():
    """归档状态不生效（归档后仍按活跃资料计入台账）"""
    import archive_registry as AR
    orig = AR.status
    AR.status = lambda doc_id: "active"
    return lambda: setattr(AR, "status", orig)


def _kill_pdf_repair():
    """PDF 重复文本不折叠，T53 应失败。"""
    import data_admin as A
    orig = A._repair_pdf_text
    A._repair_pdf_text = lambda text: text
    return lambda: setattr(A, "_repair_pdf_text", orig)


def main():
    cases = [
        ("M1 桥接表为空", "T4 应失败", lambda: _set_bridge({}), T.T4_桥接不越界),
        ("M2 顺序敏感", "T1 应失败", lambda: _patch_search(m2_order_sensitive),
         T.T1_顺序无关),
        ("M3 幂等破坏", "T2 应失败", lambda: _patch_search(m3_not_idempotent), T.T2_幂等),
        ("M4 丢掉出处", "T7 应失败", lambda: _patch_search(m4_drop_locator), T.T7_结果可溯源),
        ("M5 桥接越域", "T4 应失败", lambda: _leak_bridge(), T.T4_桥接不越界),
        ("M6 忽略scope", "T10 应失败", _patch_search_scope_ignored, T.T10_范围过滤),
        ("M7 负k少返回", "T11 应失败", _patch_search_neg_k, T.T11_参数边界),
        ("M8 同形扩到穴位", "T12 应失败", _leak_same_name, T.T12_同形词扩展),
        ("M9 类目通道禁用", "T13 应失败", _kill_category_channel, T.T13_类目通道),
        ("M10 否定退化字面", "T9 应失败", _kill_negation, T.T9_否定处理),
        ("M11 单元越界", "T15 应失败", _inject_overcapture, T.T15_单元边界),
        ("M12 用法串味", "T15 应失败", _inject_usage_pollution, T.T15_单元边界),
        ("M13 篡改事实剂量", "T16 应失败", _tamper_fact, T.T16_事实可回查),
        ("M14 关掉安全扫描", "T19 应失败", _kill_safety_scan, T.T19_安全提示),
        ("M15 润色无闸门", "T18 应失败", _weaken_polish_guard, T.T18_润色必回退),
        ("M16 范围泄漏成全库", "T20 应失败", _scope_leak, T.T20_文档登记),
        ("M17 范围内记录被丢光", "T21 应失败", _scope_drop_all, T.T21_范围内不能丢),
        ("M18 医案混入索引", "T22 应失败", _inject_case_into_index, T.T22_医案层隔离),
        ("M19 医案不展示", "T23 应失败", _drop_case_display, T.T23_医案展示),
        ("M20 闸门2不拦截", "T24 应失败", _kill_redact, T.T24_无出处内容不得展示),
        ("M21 零命中不追问", "T25 应失败", _kill_clarify, T.T25_零命中要给追问),
        ("M22 scope拆字符", "T26 应失败", _scope_char_split, T.T26_范围与拒答边界),
        ("M23 槽位不更新", "T27 应失败", _kill_apply, T.T27_自由描述回显),
        ("M24 纠正否定失效", "T28 应失败", _kill_negation_in_dialogue, T.T28_纠正与回退),
        ("M25 改口无上限", "T29 应失败", _no_edit_limit, T.T29_改口上限),
        ("M26 安全不分级", "T30 应失败", _merge_safety_levels, T.T30_安全文案分级),
        ("M27 清单不前置", "T31 应失败", _drop_index, T.T31_候选清单前置),
        ("M28 分层失效", "T33 应失败", _ignore_layers, T.T33_规范与录入分层),
        ("M29 不标另见", "T34 应失败", _no_see_also, T.T34_同名方不合并),
        ("M30 合集被展开", "T35 应失败", _expand_collection, T.T35_合集只做管理),
        ("M31 regimen未登记", "T20 应失败", _drop_regimen_registration, T.T20_文档登记),
        ("M32 regimen混入索引", "T36 应失败", _inject_regimen_into_index, T.T36_regimen索引隔离),
        ("M34 regimen展示失效", "T37 应失败", _kill_regimen_block, T.T37_regimen展示开关),
        ("M35 针灸预览失效", "T38 应失败", _kill_regimen_preview, T.T38_针灸候选预览),
        ("M36 否定过滤失效", "T39 应失败", _kill_negation_filter, T.T39_否定纠正与回显),
        ("M37 会话忽略scope", "T40 应失败", _ignore_scope_in_answer, T.T40_数据范围随会话生效),
        ("M38 会话不落盘", "T43 应失败", _kill_web_save, T.T43_会话持久化),
        ("M39 忽略生效范围", "T42 应失败", _ignore_active_scope, T.T42_生效数据集),
        ("M40 主症暗改排序", "T41 应失败", _priority_changes_ranking, T.T41_主症记录不改排序),
        ("M41 首轮不追问", "T44 应失败", _kill_regimen_clarify, T.T44_首轮补充追问),
        ("M42 否定旧说法回显", "T45 应失败", _leak_negated_surface, T.T45_复杂否定回显),
        ("M43 问答不参与检索", "T47 应失败", _kill_qa, T.T47_CSV问答),
        ("M44 本体校验空转", "T48 应失败", _kill_ontology, T.T48_本体最小校验),
        ("M45 模型兜底失效", "T49 应失败", _kill_semantic_fallback, T.T49_模型兜底归一),
        ("M46 语义召回失效", "T50 应失败", _kill_semantic_recall, T.T50_语义召回参与检索),
        ("M47 补链不看原文", "T51 应失败", _weaken_ingest_evidence, T.T51_上传补链要有原文依据),
        ("M48 元数据类型不归一", "T52 应失败", _kill_type_guard, T.T52_上传元数据混合类型),
        ("M49 PDF重复文本不折叠", "T53 应失败", _kill_pdf_repair, T.T53_PDF重复文本修复),
        ("M50 归档状态失效", "T54 应失败", _kill_archive_status, T.T54_单份归档与恢复),
    ]

    good = 0
    for name, expect, apply, cls in cases:
        restore = apply()
        try:
            passed = run_case(cls)
        finally:
            restore()
        detected = not passed
        print(f"[{'OK ' if detected else 'BAD'}] {name:14s} → {expect}"
              f"（实际{'失败' if detected else '仍通过'}）")
        good += detected

    # 解析器夹具变异：不走 unittest 类，直接看 check_fixture 是否报警
    parser_cases = [
        ("M33 无标签治则失效", "test_regimen 夹具应报警", _kill_bare_treatment),
    ]
    for name, expect, check in parser_cases:
        detected = check()
        print(f"[{'OK ' if detected else 'BAD'}] {name:14s} → {expect}"
              f"（实际{'报警' if detected else '未报警'}）")
        good += detected

    total = len(cases) + len(parser_cases)
    print(f"\n变异检出 {good}/{total}")
    print("BAD 表示该测试是摆设，必须补强" if good < total
          else "全部变异被检出：测试不是空转")
    return 0 if good == total else 1


def _set_bridge(value):
    orig = S.BRIDGE
    S.BRIDGE = value
    return lambda: setattr(S, "BRIDGE", orig)


def _patch_search(mutator):
    orig, patched = _wrap_search(mutator)
    S.search = patched
    return lambda: setattr(S, "search", orig)


def _leak_same_name():
    orig = {k: set(v) for k, v in S.SAME_NAME.items()}
    pt = next(t["term_id"] for t in S.BY_ID.values() if t["domain"] == "point")
    dis = next(t["term_id"] for t in S.BY_ID.values() if t["domain"] == "disease")
    S.SAME_NAME.setdefault(dis, set()).add(pt)
    def restore():
        S.SAME_NAME.clear()
        S.SAME_NAME.update(orig)
    return restore


def _leak_bridge():
    orig = dict(S.BRIDGE)
    sym = next(t["term_id"] for t in T.BY_ID.values() if t["domain"] == "symptom")
    dis = next(t["term_id"] for t in T.BY_ID.values() if t["domain"] == "disease")
    S.BRIDGE.setdefault(dis, set()).add(sym)
    return lambda: setattr(S, "BRIDGE", orig)


def _kill_category_channel():
    """类目通道整体失效：MODALITY 清空 + _category_hit 恒 False。

    模拟真实回归形态：类目通道若没有测试保护，悄悄改坏
    （纯词巧合路径失效 + 带尾巴问句零结果）也不会被发现。
    """
    orig_mod = dict(S.MODALITY)
    orig_hit = S._category_hit
    orig_terms = S.MODALITY_ORDER
    S.MODALITY.clear()
    S.MODALITY_ORDER = []
    S._category_hit = lambda q, tokens, category: False

    def restore():
        S.MODALITY.update(orig_mod)
        S.MODALITY_ORDER = orig_terms
        S._category_hit = orig_hit
    return restore


def _kill_negation():
    """否定处理退化为字面归一（slots 落地前的旧行为）。

    「不头疼」仍按字面命中头痛——否定作用域缺失时的典型表现。
    注意 search.py 把 slots.extract 绑定成了本地名 extract_slots，
    两处都要 patch，否则只修一半、测试照样过（假阴性）。
    """
    import slots as L

    def old_behavior(q, surface=None, order=None, by_id=None):
        from normalize import normalize
        ids, _ = normalize(q, surface, order, by_id)
        return list(ids), [], []

    orig = L.extract
    orig_bound = S.extract_slots
    L.extract = old_behavior
    S.extract_slots = old_behavior

    def restore():
        L.extract = orig
        S.extract_slots = orig_bound
    return restore


def _inject_overcapture():
    """把两条方剂并成一条（模拟单元切分越界）。

    真实回归形态：抽取器认不出段内方名，下一首方被吞进同一单元。
    后果是方名取第一首、组成可能是第二首——错配比漏抽危险。
    """
    orig = S.load

    def patched(scope=None, types=None):
        data = orig(scope, types)
        rows = data.get("formula") or []
        if rows:
            r = json.loads(json.dumps(rows[0]))
            r["evidence"]["original"] = (r["evidence"].get("original") or "") + \
                " 19－1【下一首方】 〔组成〕：柴胡10克 〔主治〕：无关"
            data["formula"] = [r] + list(rows)
        return data

    S.load = patched
    return lambda: setattr(S, "load", orig)


def _inject_usage_pollution():
    """往「用法」里塞一段医生简介（模拟字段串味）"""
    orig = S.load

    def patched(scope=None, types=None):
        data = orig(scope, types)
        rows = data.get("formula") or []
        if rows:
            r = json.loads(json.dumps(rows[0]))
            r["body"]["usage"] = (r["body"].get("usage") or "水煎服") + \
                " 10、周仲瑛（1928年生，南京中医学院教授）"
            data["formula"] = [r] + list(rows)
        return data

    S.load = patched
    return lambda: setattr(S, "load", orig)


if __name__ == "__main__":
    raise SystemExit(main())
