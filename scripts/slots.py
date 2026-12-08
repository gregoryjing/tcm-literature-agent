# -*- coding: utf-8 -*-
"""slots.py —— 槽位抽取（5.1）+ 否定作用域（7.8.2 句法层）+ 细分追问建议

这是用户侧的第一块代码，负责把否定表达从字面归一里分离出来：

  1. **长词正面匹配先行**：「没力气」「不寐」「不想吃饭」「无汗」
     这些以否定字开头的说法本身是正面症状口语——必须先被整体
     匹配吃掉，否定字才不会被误判为否定词（术语表实测 20+ 条）。
  2. **否定作用域**：否定词 + 紧随其后的独立症状短语。
     「不头疼」→ negated:{头痛}；「不失眠就是多梦」→ negated:{失眠}
     positive:{多梦}——「就是」是衔接虚字，作用域只吞失眠不吃多梦。
  3. **否定全局剔除**：negated 的 term_id 一律从 positive 集合剔除。
     医疗保守方向：宁可少召回，不能把否定的症状当正向证据。
  4. **细分追问（5.3 最小版）**：「出汗异常」归一出过细概念
     （自汗盗汗，disease 域）但记录侧没链接 → 检索空。此时不该硬
     匹配也不该静默拒答，而是给同族更具体概念的口语问句
     （「夜里出汗」还是「一动就出汗」）。

用法：
    python scripts/slots.py "不头疼就是头晕" "没力气" "出汗异常"
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from normalize import build, split_pair  # noqa: E402

# 否定词，长词优先（「没有」先于「没」，避免半匹配）
NEG_WORDS = ["没有明显", "未见明显", "无明显", "没明显", "没有", "未见",
             "不爱", "不太", "不怎么", "没怎么", "不是", "不宜",
             "不", "没", "无"]
# 否定词与症状短语之间允许出现的衔接虚字（最多 2 个）
# 「不【太】怕冷」「不【是就】……」；注意不含「但」——
# 「感冒没好但咳嗽」里的「没」修饰的是感冒好转，不该吞掉咳嗽
BRIDGE_CHARS = "是就太会能很挺蛮"


_ADVERBS = ("老是", "总是", "有点", "一直", "特别", "非常", "稍微",
            "也", "还", "都", "又")


def strip_adverbs(text):
    """剥离口语插入副词，仅用于补充匹配；不改变用户原文。"""
    out = text or ""
    for w in _ADVERBS:
        out = out.replace(w, "")
    return out


def extract(q, surface=None, order=None, by_id=None):
    """原文匹配优先；剥离副词后再补一次，只增不减。

    「头也疼」「这两天都拉肚子」这类插入副词会让表面匹配失效，
    剥离后补扫能找回症状，同时不改变无副词文本的结果。
    """
    pos, neg, trace = _extract_core(q, surface, order, by_id)
    stripped = strip_adverbs(q)
    if stripped and stripped != (q or ""):
        p2, n2, t2 = _extract_core(stripped, surface, order, by_id)
        seen = set(pos)
        for tid in p2:
            if tid not in seen:
                pos.append(tid)
                seen.add(tid)
        for tid in n2:
            if tid not in neg:
                neg.append(tid)
        known = {repr(item) for item in trace}
        for item in t2:
            key = repr(item)
            if key not in known:
                trace.append(item)
                known.add(key)
    return pos, neg, trace


def _extract_core(q, surface=None, order=None, by_id=None):
    """返回 (positive_ids, negated_ids, trace)。

    positive_ids：去重保序，可直接替代 normalize() 的输出喂给检索；
    negated_ids：被否定的 term_id，调用方应从正向打分中剔除；
    trace：[(kind, surface, canonicals, negated)]
    """
    if surface is None:
        surface, order, by_id = build()
    buf = q or ""
    if not buf.strip():
        return [], [], []

    # ── 1. 长词优先正面扫描，记录 span ──────────────────────────
    # 与 normalize() 同一套逻辑（长词优先 + 复合拆分 + 遮蔽），
    # 区别是记录每个命中的位置，供否定作用域判定。
    hits = []            # (start, end, surface, tids)
    used = [False] * len(buf)
    for s in order:
        if not s:
            continue
        pos = 0
        while True:
            i = buf.find(s, pos)
            if i < 0:
                break
            span = range(i, i + len(s))
            if not any(used[j] for j in span):
                tids = list(surface[s])
                pair = split_pair(s, surface) if len(s) >= 4 else None
                if pair:
                    for part in pair:
                        tids += list(surface[part])
                hits.append((i, i + len(s), s, tids))
                for j in span:
                    used[j] = True
            pos = i + 1
    hits.sort(key=lambda h: (h[0], -h[1]))

    # ── 2. 否定作用域：命中 span 左侧（跳过≤2个衔接字）是否否定词 ──
    neg_spans = set()

    def _find_neg(end):
        """从 end 往左匹配否定词（长词优先），返回 (start, word)。"""
        for w in NEG_WORDS:
            j = end - len(w) + 1
            if j >= 0 and buf[j:end + 1] == w:
                return j, w
        return None

    def _has_neg_before(start):
        """否定词左侧是否还有纯否定，用于识别「不是不疼」这类双重否定。"""
        k = start - 1
        skipped = 0
        while k >= 0 and buf[k] in BRIDGE_CHARS and skipped < 2:
            k -= 1
            skipped += 1
        hit = _find_neg(k)
        return bool(hit and hit[1] in ("不", "没", "无", "没有", "从未", "从没", "未见"))

    for idx, (start, end, s, tids) in enumerate(hits):
        i = start - 1
        skipped = 0
        while i >= 0 and buf[i] in BRIDGE_CHARS and skipped < 2:
            i -= 1
            skipped += 1
        if i < 0:
            continue
        found = _find_neg(i)
        if not found:
            continue
        # 双重否定还原为肯定：「不是不疼」实际是疼
        if found[1] in ("不", "没", "无", "没有") and _has_neg_before(found[0]):
            continue
        neg_spans.add(idx)

    # ── 3. 汇总：negated 的 tid 从 positive 全局剔除 ──────────────
    # 剔除两遍：先按 tid，再按复合污染——「不失眠但多梦」里
    # 「失眠多梦」复合概念含被否定的失眠，也一并剔除（医疗保守：
    # 复合概念一半被否定就整个不算正向证据）。
    positive, negated, trace = [], [], []
    neg_tids = set()
    neg_canons = set()
    for idx, (start, end, s, tids) in enumerate(hits):
        if idx in neg_spans:
            neg_tids.update(tids)
            neg_canons.update(by_id[t]["canonical"] for t in tids if t in by_id)

    def _polluted(tid):
        if tid in neg_tids:
            return True
        c = by_id[tid]["canonical"] if tid in by_id else ""
        return bool(c) and any(nc in c and nc != c for nc in neg_canons)

    seen = set()
    for idx, (start, end, s, tids) in enumerate(hits):
        kind = "整体" if idx in neg_spans else "正向"
        canon = [by_id[t]["canonical"] for t in tids if t in by_id]
        trace.append((kind, s, canon))
        for t in tids:
            if _polluted(t):
                if t not in seen:
                    negated.append(t)
                    seen.add(t)
                continue
            if t not in seen:
                positive.append(t)
                seen.add(t)
    return positive, negated, trace


# ── 细分追问（模糊主诉的出口） ────────────────────────────────────
# 「出汗异常」→ 自汗盗汗（过细，记录没链接）→ 检索空 → 追问。
# 这不是失败态：细分概念（自汗/盗汗）各有口语映射（夜里出汗/
# 一动就出汗），一问就能落到可检索的具体概念上。
# 调用时机：检索零命中且归一出概念时。归一都归不出的走正常拒答。


def _lcs2(a, b):
    """两词的最长公共子串长度（同族判据用，词都短，暴力即可）"""
    best = 0
    for i in range(len(a)):
        for j in range(i + 1, len(a) + 1):
            if a[i:j] in b:
                best = max(best, j - i)
    return best


_CLINICAL = ("disease", "symptom", "tongue", "pulse")


def refine_options(tid, by_id, surface=None):
    """给一个检索不到的概念找同族更具体的细分选项。

    返回 [{term, colloquial}]：concept 可被口语问出的兄弟概念。
    空列表 = 没有好选项，调用方走正常拒答。
    同族判据：临床四域内（「出汗异常」在 disease 域，细分「自汗」
    「盗汗」在 symptom 域——限同域会找不到），且最长公共子串 ≥2
    ——单字共享太宽（「恶寒」与「恶心」共享「恶」会被误拉成同族）。
    """
    t = by_id.get(tid)
    if not t or t["domain"] not in _CLINICAL:
        return []
    if surface is None:
        surface, _, _ = build()
    out, seen = [], {tid}
    for other in by_id.values():
        if other["term_id"] in seen or other["term_id"] in (o["term"]["term_id"] for o in out):
            continue
        if other["domain"] in _CLINICAL and _lcs2(t["canonical"], other["canonical"]) >= 2:
            col = other.get("colloquial") or []
            if col:
                out.append({"term": other, "colloquial": col})
    return out[:3]


def clarify_question(q, positive_ids, by_id, surface=None):
    """检索零命中时的细分追问建议。返回问句字符串或 None。"""
    if not positive_ids:
        return None
    opts = []
    for tid in positive_ids[:2]:
        for o in refine_options(tid, by_id, surface):
            if o["term"]["term_id"] not in [x["term"]["term_id"] for x in opts]:
                opts.append(o)
    if len(opts) < 2:
        return None      # 单选项没有追问价值，直接拒答更诚实
    # 文案纪律（用户视角评审）：不把"没找到"说成"你没说清"。
    # 这里给的是"可以直接试的说法"，不是要用户回答的问卷。
    opts_txt = "、".join(
        f"{o['term']['canonical']}（{o['colloquial'][0]}）" if o["colloquial"]
        else o["term"]["canonical"] for o in opts[:3])
    return (f"「{q}」在已收录的主治描述里没有直接对应。"
            f"可以换成更常见的说法再试：{opts_txt}——直接输入其中一个就行。")


def main():
    surface, order, by_id = build()
    for q in (sys.argv[1:] or ["不头疼就是头晕", "没力气", "不怕冷",
                               "不失眠但多梦", "出汗异常"]):
        pos, neg, trace = extract(q, surface, order, by_id)
        print(f"\n「{q}」")
        for kind, s, canon in trace:
            print(f"   {kind}  {s:8s} -> {canon}")
        print(f"   正向: {[by_id[i]['canonical'] for i in pos]}")
        print(f"   否定: {[by_id[i]['canonical'] for i in neg]}")
        # 演示细分追问：真实触发条件是「检索零命中」（模糊主诉）。
        # 延迟 import 避免循环依赖（search 也要用本模块）。
        import search as S
        if pos or neg:
            res = S.search(q, k=3)
            if not res["groups"] and pos:
                cq = clarify_question(q, pos, by_id, surface)
                if cq:
                    print(f"   追问: {cq}")


if __name__ == "__main__":
    main()
