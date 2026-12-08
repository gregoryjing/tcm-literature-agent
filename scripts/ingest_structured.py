# -*- coding: utf-8 -*-
"""ingest_structured.py —— 结构化录入：先判体例，再分层抽取

解析思路：
  1. 判体例：看文档长什么样（编号方名+组成 / 病证教材 / 技术条目），
     不同体例走不同解析器——不再用一套方名正则硬套所有数据。
  2. 分层：病名 → 证型 → 症状与舌脉 → 治法 → 主方/辅方穴位 → 出处。
  3. 产出统一外壳（record_type=regimen），每个字段都可回查原文。

当前实现：病证教材体例（《心系肝胆病证…》）。其他体例后续按同一接口加解析器。

解析器需要处理的八类格式变体（均以原文段落为准）：
  1. 证型标题三种写法：`1、心气虚弱` / `1心气虚弱`(p74，无顿号) / `（一）心脾两虚型`
  2. 锚点两种位置：`（1）症状和体征<同行>` / `1.症状与体征<下一段>`
     且 `（3.）治则` 的小数点在括号内(p461)，编号正则要允许连续标点
  3. 症状多行：主症/兼症/舌象/脉象 分四段(p1875-1877)，只取首行会丢舌脉
  4. 处方块有边界：只在「天一处方组成」到「临床操作标准/方解」之间采穴，
     否则方解里的「百会、水沟为醒脑要穴」会被当处方
  5. 穴位块标题变体：`主方`/`辅方：`/`补心气主方`/`上肢主方`
     /`上肢心、心包督脉主泻方`(p976)/`左心升--右肾降 ，补心阳主方`(p1396)
  6. 穴位行变体：`左神门`/`左右百会、四神聪`/`左、右百会`(p465)/`百会 中脘 天枢…`
     /`…肝俞穴 肾俞穴 太溪穴`(p2228)
  7. 无证据的标题不算证型：`3、虚实辨别`/`4、舌脉辨证`/`5、标本缓急` 是辨证要点。
     这些标题不是证型，`3.治则` 也不能当作证型名。
  8. 无标签编号治则：`3.健脾益气…`（p1966）/`3、疏肝理气…`（p2022）。
     只在「证候分析」之后识别，正文必须带标点，避免把编号标题当治则。

验收口径：三章 36 条 / 36 个证型 / 每条穴位可逐字回查 / 假记录 0 / 36 条全部有治则。

用法：
    python scripts/ingest_structured.py <docx> [--out data/03_cir/regimens.jsonl]
    python scripts/ingest_structured.py <docx> --audit      # 只打印审计，不落盘
"""
import argparse
import json
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

BAD_SYN = ("概述", "病因", "病机", "症状", "体征", "治则", "治法", "治疗", "原则",
           "方解", "鉴别", "预后", "调养", "操作", "组成", "分析", "病位", "辨病",
           "西医", "并发症", "对应", "体系", "诊断", "分型", "施治", "论治",
           "转归", "预防", "护理", "临床表现", "中医认识", "简述", "特点")

CHAP_RX = re.compile(r"^第[一二三四五六七八九十]+章")
SEC_RX = re.compile(r"^第[一二三四五六七八九十]+节\s*(.+)$")
TREAT_ANCHORS = ("辨证施治", "辨证治疗", "辩证治疗", "辨证论治", "辨证分型", "中医辨证分型")

SYN_A = re.compile(r"^(\d{1,2})\s*[、.．]?\s*([\u4e00-\u9fff]{2,10})$")
SYN_B = re.compile(r"^[（(]\s*[一二三四五六七八九十]{1,3}\s*[）)]\s*([\u4e00-\u9fff]{2,10})$")

NUM = r"[（(]?\s*\d{1,2}\s*[）).、．]*"
SYM_RX = re.compile(r"^" + NUM + r"?\s*(症状和体征|症状与体征|临床症状|主要症状|症状表现|症状)\s*[:：]?\s*(.*)$")
TREAT_RX = re.compile(r"^" + NUM + r"?\s*(治则|治疗原则|治法)\s*[:：]?\s*(.*)$")
ANAL_RX = re.compile(r"^" + NUM + r"?\s*(证候分析|病因病机|辨证分析|病机分析)\s*[:：]?")
# 无标签编号治则：`3.健脾益气，化湿祛痰…` / `3、疏肝理气，祛湿化痰`
# 只在「证候分析」之后启用，且正文必须带标点，避免把编号标题当治则。
BARE_TREAT_RX = re.compile(r"^\d{1,2}\s*[、.．]\s*(.+[，,。；;].*)$")
BARE_TREAT_BAD = ("症状", "体征", "证候分析", "病因", "病机", "处方", "临床操作", "天一", "针刺")
RX_START = re.compile(r"(天一处方组成|天一针法处方组成|处方组成)")
RX_END = re.compile(r"临床操作标准|方解|预后|调养|辨证|鉴别|转归|预防|护理|临床实践|针刺")

NOT_POINT = {"主方", "辅方", "主方穴位", "辅方穴位", "穴位", "处方", "组成"}
TOKEN = re.compile(r"^([左右](、[左右])?)?[\u4e00-\u9fff]{2,5}穴?$")
SIDE = re.compile(r"^([左右](?:、[左右])?)(.+)$")


def docx_paragraphs(path):
    with zipfile.ZipFile(path) as z:
        xml = z.read("word/document.xml").decode("utf-8", "ignore")
    out = []
    for p in re.findall(r"<w:p[ >].*?</w:p>", xml, re.S):
        t = "".join(re.findall(r"<w:t(?:\s[^>]*)?>(.*?)</w:t>", p, re.S))
        t = (t.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">"))
        out.append(re.sub(r"[\s\u3000]+", " ", t).strip())
    return out


def detect(paras):
    """判体例：病证教材有「辨证施治/证型/处方组成」，验方集有大量「组成」。"""
    text = "\n".join(paras)
    score = {
        "regimen": len(re.findall(r"辨证施治|辨证治疗|天一处方|处方组成", text)),
        "formula": len(re.findall(r"〔组成〕|【组成】", text)),
        "manual": len(re.findall(r"一、常用器具|操作步骤", text)),
    }
    return max(score, key=score.get), score


def point_heading(t):
    """穴位块标题 → '主方' / '辅方' / None（覆盖 主泻方、补X主方、上肢主方 等变体）"""
    x = t.strip().rstrip("：:")
    if not (2 <= len(x) <= 30):
        return None
    if any(k in x for k in ("操作", "标准", "方解", "针刺")):
        return None
    if "主泻方" in x or x.endswith("主方"):
        return "主方"
    if "辅泻方" in x or x.endswith("辅方"):
        return "辅方"
    return None


def parse_point_line(t):
    """把一行穴位原文切成 token（保留原文前缀，保证可逐字回查）"""
    if not t or len(t) > 90:
        return None
    if "。" in t or "；" in t or "：" in t or "(" in t or "（" in t:
        return None
    units = [x for x in re.split(r"[ ，,]+", t) if x]
    if not (1 <= len(units) <= 20):
        return None
    toks = []
    for u in units:
        m = SIDE.match(u)
        prefix, rest = (m.group(1), m.group(2)) if m else ("", u)
        for k, part in enumerate([x for x in rest.split("、") if x]):
            toks.append((prefix if k == 0 else "") + part)
    for x in toks:
        if x in NOT_POINT or not TOKEN.fullmatch(x):
            return None
        if any(k in SIDE.sub(r"\2", x) for k in ("操作", "标准", "针刺", "法", "经", "效")):
            return None
    return toks


def parse_with_audit(paras, doc_id):
    """返回 (records, dropped, bad_tokens)

    dropped    —— 有标题但无证据（无症状也无穴位）的块，只报告不落盘，不静默删
    bad_tokens —— 穴位 token 在本块原文里逐字找不到的位置（应当恒为空）
    """
    recs, dropped = [], []
    disease = chapter = cur = None
    in_treat = in_rx = False
    which = mode = None

    def flush():
        nonlocal cur
        if cur and cur["syndrome"]:
            p = cur["points"]
            if cur["symptoms"] or p["主方"] or p["辅方"] or p["处方"]:
                cur["record_id"] = f"reg-{len(recs) + 1:05d}"
                cur["record_type"] = "regimen"
                lo, hi = cur.pop("_para"), cur.pop("_para_end")
                cur["source"] = {"doc_id": doc_id, "para": lo, "para_end": hi}
                cur["evidence"] = {"original": " ".join(paras[lo:hi + 1]).strip()}
                cur["layer"] = "input"
                recs.append(cur)
            else:
                # 只有「治则」不算证型：`5、标本缓急` 后面紧跟 `6、治疗原则`，
                # 单凭治则会把它误判成证型
                dropped.append({"disease": cur["disease"], "syndrome": cur["syndrome"],
                                "para": cur["_para"]})
        cur = None

    def new_syn(name, i):
        nonlocal cur, in_rx, which, mode
        flush()
        cur = {"chapter": chapter, "disease": disease, "syndrome": name,
               "symptoms": "", "tongue_pulse": "", "treatment": "",
               "points": {"主方": [], "辅方": [], "处方": []},
               "points_detail": [], "_para": i, "_para_end": i}
        in_rx, which, mode = False, None, None

    for i, raw in enumerate(paras):
        t = raw.strip()
        if not t:
            continue
        if CHAP_RX.match(t) and len(t) < 40:
            flush()
            chapter, disease, in_treat = t, None, False
            continue
        m = SEC_RX.match(t)
        if m and len(t) < 40:
            flush()
            disease, in_treat = m.group(1).strip(), False
            continue
        if disease is None:
            continue
        if any(a in t for a in TREAT_ANCHORS) and len(t) < 20:
            flush()
            in_treat = True
            continue

        name = None
        if in_treat and not in_rx:
            ma, mb = SYN_A.match(t), SYN_B.match(t)
            name = ma.group(2) if ma else (mb.group(1) if mb else None)
            if name and any(b in name for b in BAD_SYN):
                name = None
        if name:
            new_syn(name, i)
            continue
        if cur is None:
            continue

        if RX_START.search(t):
            in_rx, which, mode = True, "处方", "points"
            cur["_para_end"] = i
            continue
        if in_rx and RX_END.search(t):
            in_rx, which, mode = False, None, None
            cur["_para_end"] = i
            continue

        m = SYM_RX.match(t)
        if m:
            mode = "symptoms"
            if m.group(2).strip():
                cur["symptoms"] = m.group(2).strip()
            cur["_para_end"] = i
            continue

        m = TREAT_RX.match(t)
        if m:
            if m.group(2).strip():
                cur["treatment"] = m.group(2).strip()
                mode = None
            else:
                mode = "treat"
            cur["_para_end"] = i
            continue

        if ANAL_RX.match(t):
            mode = "analysis"
            cur["_para_end"] = i
            continue

        if mode == "symptoms":
            if ANAL_RX.match(t) or re.match(r"^[（(]?\d", t) or RX_START.search(t):
                mode = None
            else:
                cur["symptoms"] = (cur["symptoms"] + " " + t).strip()
                cur["_para_end"] = i
                continue

        if mode == "analysis":
            m = BARE_TREAT_RX.match(t)
            if m and not any(k in t for k in BARE_TREAT_BAD):
                cur["treatment"] = m.group(1).strip()
                mode = None
                cur["_para_end"] = i
                continue

        if mode == "treat":
            cur["treatment"] = t
            mode = None
            cur["_para_end"] = i
            continue

        if in_rx:
            w = point_heading(t)
            if w:
                which = w
                cur["points_detail"].append({"label": t.strip().rstrip("：:"), "which": w, "points": []})
                cur["_para_end"] = i
                continue
            toks = parse_point_line(t)
            if toks:
                cur["points"][which].extend(toks)
                if not cur["points_detail"]:
                    cur["points_detail"].append({"label": "（原文未标主辅）", "which": which, "points": []})
                cur["points_detail"][-1]["points"].extend(toks)
                cur["_para_end"] = i
                continue

        cur["_para_end"] = i

    flush()

    # 舌脉：从症状里截连续子串（不删原文，保证可逐字回查）
    for r in recs:
        m = re.search(r"(舌.{0,50}?脉[^，。；]{0,30})", r["symptoms"])
        if m:
            r["tongue_pulse"] = m.group(1).strip()

    bad_tokens = []
    for r in recs:
        block = r["evidence"]["original"]
        for grp in ("主方", "辅方", "处方"):
            for pt in r["points"][grp]:
                if pt not in block:
                    bad_tokens.append(f"{r['disease']}/{r['syndrome']}:{pt}@{r['source']['para']}")
    return recs, dropped, bad_tokens


def parse_regimen(paras, doc_id):
    """兼容旧接口：只返回 records"""
    return parse_with_audit(paras, doc_id)[0]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("docx")
    ap.add_argument("--out", default=None)
    ap.add_argument("--audit", action="store_true", help="只打印审计，不落盘")
    a = ap.parse_args()
    src = Path(a.docx)
    paras = docx_paragraphs(src)
    kind, score = detect(paras)
    print(f"体例判定: {kind}  {score}")
    if kind != "regimen":
        print("当前只实现了 regimen 解析器；其他体例走既有 extract_formula/extract_manual")
        return 1
    recs, dropped, bad = parse_with_audit(paras, src.stem)
    print(f"抽出 {len(recs)} 条证型处方；无证据标题排除 {len(dropped)} 条；"
          f"穴位回查失败 {len(bad)} 处")
    for d in dropped:
        print(f"  排除: {d['disease']}/{d['syndrome']} @p{d['para']}")
    for b in bad[:10]:
        print(f"  回查失败: {b}")
    for r in recs[:5]:
        p = r["points"]
        print(f"  {r['disease']} / {r['syndrome']} | 症状: {r['symptoms'][:24]} | "
              f"穴 {len(p['主方'])}+{len(p['辅方'])}+{len(p['处方'])}")
    if a.out and not a.audit:
        out = Path(a.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        with out.open("w", encoding="utf-8") as fh:
            for r in recs:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        print("输出 ->", out)
    return 0 if not bad else 3


if __name__ == "__main__":
    raise SystemExit(main())
