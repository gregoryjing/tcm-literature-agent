# -*- coding: utf-8 -*-
"""semantic_enrich.py —— 上传预览阶段的语义补链

只做一件事：把原文里"规则没链接上"的症状/病名/证型，用向量候选补到
clinical 字段里。硬边界：
  - 只加有原文 surface 依据的项；找不到原文就丢弃；
  - 不改组成、剂量、出处，不删除已有字段；
  - 高置信直接加；低置信只记录在 extra.semantic_candidates，不参与检索；
  - 先定域再匹配：症状/病名/证型各域独立取候选、独立配额（3/2/2），
    避免高分病名挤掉症状候选；
  - 单次上传最多处理 50 段文本 / 10 次 4B 复核。

启用：ZHENGLIU_MODEL_INGEST=1（一键启动器默认给 Web 进程打开）。
"""
import os
import re
import time

import semantic_index as SI

MAX_TEXTS = 50
MAX_MODEL = 10
MAX_PER_RECORD = 3
# 分域配额：每个域独立取候选、独立限额，避免高分病名挤掉症状候选。
# 实测依据：全域混排时「腹泻三天」→ 泄泻(病名) 0.762 会挤掉 0.69 级症状候选。
# disease 放到 4：主治常是病名清单（实测「急慢性支气管炎、支气管哮喘或轻度肺气肿」
# 三个病名，配额 2 会把「支气管哮喘」丢掉，口语「哮喘」就查不到）。
DOMAIN_QUOTA = {"symptom": 3, "disease": 4, "syndrome": 2}
TIME_BUDGET = 30.0


def enabled():
    return os.environ.get("ZHENGLIU_MODEL_INGEST", "0") == "1"


def _domain_hits(text):
    """先定域再匹配：各域独立排序、独立取 TOP，不做全域混排。"""
    out = []
    for dom, quota in DOMAIN_QUOTA.items():
        out.extend(SI.candidates(text, top_k=quota, threshold=SI.MIN_SCORE,
                                 force=True, domain=dom))
    return out


_SPLIT = re.compile(r"[、，,；;。\n]+|或")


def _phrases(text):
    """把主治/适应证切成实体级短语，逐短语匹配。

    整段向量会被多个实体稀释，实测「头痛、腹泻三天、睡眠不佳」整段
    只能召回病名「泄泻」0.626，症状全部低于阈值；切短语后「头痛」
    可召回 0.986。上限 12 段，避免超长主治拖垮时间预算。
    """
    out = []
    for p in _SPLIT.split(text or ""):
        p = p.strip()
        if len(p) >= 2:
            out.append(p[:40])
    return out[:12]


def _texts(record):
    """取这条记录里最值得补链的原文片段，最多两段。"""
    out = []
    c = record.get("constraints") or {}
    for item in c.get("indications") or []:
        raw = (item.get("raw") or "").strip()
        if raw:
            out.append(raw)
    b = record.get("body") or {}
    # chief_complaint / syndrome_dx 是自由文本 case 的字段（W4），
    # 不纳入的话 case 记录拿不到 clinical 链接，检索永远命中不了。
    for key in ("indications", "主治", "适应证", "symptoms",
                "chief_complaint", "syndrome_dx"):
        raw = b.get(key)
        if isinstance(raw, str) and raw.strip():
            out.append(raw.strip())
    ex = record.get("extra") or {}
    for key in ("主治", "适应证", "功效"):
        raw = ex.get(key)
        if isinstance(raw, str) and raw.strip():
            out.append(raw.strip())
    seen, uniq = set(), []
    for t in out:
        t = t[:600]
        if t not in seen:
            seen.add(t)
            uniq.append(t)
    return uniq[:2]


def _span(surface, text, gap=2):
    """原文里的说法：先精确，再允许中间夹 1–2 个虚字（头有点疼 → 头疼）。"""
    surface = (surface or "").strip()
    if len(surface) < 2 or not text:
        return ""
    if surface in text:
        return surface
    rx = (".{0,%d}" % gap).join(re.escape(ch) for ch in surface)
    m = re.search(rx, text)
    return m.group(0) if m else ""


def _surface(hit, text):
    """返回 (原文说法, 是否可信)。

    可信 = 说法来自术语表自己的规范名/别名/口语；
    只有模型给的 matched_surface、词表里没有的，降级为待确认，不直接入库。
    """
    best = ""
    for s in hit.get("surfaces") or []:
        span = _span(s, text)
        if span and len(span) > len(best):
            best = span
    if best:
        return best, True
    ms = hit.get("matched_surface")
    if ms:
        span = _span(ms, text, gap=1)
        if span:
            return span, False
    return "", False


def _title(record):
    b = record.get("body") or {}
    return (b.get("formula_name") or b.get("tech_name")
            or f"{record.get('disease') or ''}/{record.get('syndrome') or ''}".strip("/")
            or record.get("record_id") or "未命名")


def _add(record, hit, surf, low_conf=False):
    c = record.setdefault("clinical", {})
    dom = hit.get("domain")
    key = {"symptom": "symptoms", "disease": "disease",
           "syndrome": "syndrome"}.get(dom)
    if not key:
        return False
    ids = c.setdefault(key + "_low" if low_conf else key, [])
    if hit["term_id"] in ids:
        return False
    ids.append(hit["term_id"])
    if dom == "symptom":
        surfaces = c.setdefault("symptom_surfaces", [])
        if surf not in surfaces:
            surfaces.append(surf)
    elif dom == "disease" and "disease_term" in c:
        if surf not in c["disease_term"]:
            c["disease_term"].append(surf)
    ex = record.setdefault("extra", {})
    links = ex.setdefault("semantic_links", [])
    link = {"term_id": hit["term_id"], "canonical": hit["canonical"],
            "surface": surf, "score": hit["score"], "domain": dom,
            "field": key}
    if low_conf:
        link["low_confidence"] = True
    links.append(link)
    record.setdefault("provenance", {})["semantic_assist"] = True
    return True


def _pending(record, hit, surf):
    ex = record.setdefault("extra", {})
    cands = ex.setdefault("semantic_candidates", [])
    if len(cands) >= MAX_PER_RECORD:
        return False
    if any(c.get("term_id") == hit["term_id"] for c in cands):
        return False
    cands.append({"term_id": hit["term_id"], "canonical": hit["canonical"],
                  "surface": surf, "score": hit["score"],
                  "domain": hit.get("domain"), "status": "pending"})
    return True


def enrich(records):
    """就地补链，返回统计；任何异常都由调用方吞掉，不影响上传。"""
    stats = {"enabled": enabled(), "texts": 0, "links": 0, "links_low": 0,
             "records": 0, "model_checks": 0, "pending": 0, "skipped": 0,
             "samples": []}
    if not enabled():
        return stats
    if not SI.available():
        stats["error"] = "Ollama 不可用，跳过语义补链"
        return stats
    deadline = time.time() + TIME_BUDGET
    for r in records:
        if r.get("record_type") == "qa":
            continue
        n = 0
        used = {}
        quota = dict(DOMAIN_QUOTA)
        if r.get("record_type") == "case":
            # 医案主诉是一整段症状串，3 条症状配额会在前几个短语就耗尽，
            # 后面的「睡眠不佳 → 失眠」拿不到链接，case 就检索不到。
            quota["symptom"] = 8
        for text in _texts(r):
            for phrase in _phrases(text):
                if stats["texts"] >= MAX_TEXTS or time.time() > deadline:
                    stats["skipped"] += 1
                    continue
                stats["texts"] += 1
                try:
                    raw = _domain_hits(phrase)
                    raw_ids = {h["term_id"] for h in raw}
                    if stats["model_checks"] < MAX_MODEL:
                        hits, src = SI.review(phrase, raw)
                        if src == "model":
                            stats["model_checks"] += 1
                    else:
                        hits = raw[:1] if raw and raw[0]["score"] >= SI.KEEP_SCORE else []
                        src = "embedding"
                except Exception:
                    continue
                for h in hits:
                    dom = h.get("domain")
                    if used.get(dom, 0) >= quota.get(dom, 0):
                        continue
                    surf, trusted = _surface(h, phrase)
                    # 向量与 4B 同时指向同一个词，视为双源一致，可提升为可信
                    if not trusted and h["term_id"] in raw_ids:
                        trusted = True
                    if not surf:
                        continue
                    if not trusted:
                        # 阈值不做硬墙：模型复核通过且原文能定位到 surface，
                        # 即使向量不同意也录入留痕（clinical.<field>_low +
                        # low_confidence 标记），暂不参与主检索。
                        # 实测反例：模型曾把「腹坠流血」判成「便血」，
                        # 单源模型判定不足以直接进检索字段。
                        if src == "model" and surf and _add(r, h, surf, low_conf=True):
                            used[dom] = used.get(dom, 0) + 1
                            n += 1
                            stats["links_low"] += 1
                            continue
                        if _pending(r, h, surf):
                            stats["pending"] += 1
                        continue
                    if _add(r, h, surf):
                        used[dom] = used.get(dom, 0) + 1
                        n += 1
                        stats["links"] += 1
                        if len(stats["samples"]) < 5:
                            stats["samples"].append({
                                "title": _title(r), "canonical": h["canonical"],
                                "surface": surf, "score": h["score"],
                                "source": "model" if src == "model" else "embedding",
                            })
        if n:
            stats["records"] += 1
    return stats
