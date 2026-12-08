# -*- coding: utf-8 -*-
"""parse_tables.py —— 表格键值化（能结构化的结构化，不能的老实标出来）

pypdf 抽出来的表格是空格扁平化的，没有列分隔符。所以分两档：
  档 A：标签 + 一串数值/词条（针具规格、干支代数）→ 解析成 {label, values[]}
  档 B：多列文本（主治类，列宽不定）→ 不硬猜，标 parsed=None，保留 raw 供全文检索

另外两件事：
  - 剔除退化表（「表 1-11。」这类只有编号没有内容的）
  - 把表里出现的穴位名抽出来，挂到 points[]，让「耳中穴治什么」能反查到这张表
"""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TECH = ROOT / "data" / "03_cir" / "techniques.jsonl"
TERMS = ROOT / "data" / "04_terms" / "terms.jsonl"

# 一行 = 标签 + N 个值；值可以是数字、范围（0.22 ～ 0.35）、或短词条
ROW = re.compile(r"([\u4e00-\u9fff（）()A-Za-zΑ-Ωα-ω%％\s]{2,18}?)"
                 r"\s*[：:]?\s*((?:[\d.]+(?:\s*[～~\-]\s*[\d.]+)?\s*)+)")
WORDROW = re.compile(r"([\u4e00-\u9fff（）()]{2,10})\s+((?:[\u4e00-\u9fff]{1,6}\s*){2,})")

# 主治类多列表：列宽不定、每格是整句，扁平化后无法还原列边界。
# 这类不要伪装成键值表——错的结构比没有结构更糟。
CLINICAL_COLS = ("主治", "定位", "穴名", "分区", "针法", "穴数", "疾病",
                 "临床表现", "补法", "泻法", "处方", "操作", "备注")
NUM = re.compile(r"^[\d.]+(?:[～~\-][\d.]+)?$")


def _is_clinical(rows):
    return any(any(c in r["label"] for c in CLINICAL_COLS) for r in rows)


def parse_table(raw, title):
    body = raw
    # 去掉「表 1-1　标题」前缀
    body = re.sub(r"^表\s*\d+\s*[-–]\s*\d+[　 ]*[^\s]*\s*", "", body).strip()
    body = re.sub(r"[\s\u3000]+", " ", body)

    rows = []
    for m in ROW.finditer(body):
        label = m.group(1).strip(" ：:")
        vals = re.findall(r"[\d.]+(?:\s*[～~\-]\s*[\d.]+)?", m.group(2))
        if label and len(vals) >= 2:
            rows.append({"label": label, "values": [v.replace(" ", "") for v in vals]})
    # 规格表：标签短、值全是数字、行数有限
    if (1 <= len(rows) <= 6 and not _is_clinical(rows)
            and all(len(r["label"]) <= 12 for r in rows)
            and all(NUM.match(v) for r in rows for v in r["values"])):
        return {"mode": "label_values", "rows": rows}

    wrows = []
    for m in WORDROW.finditer(body):
        label, vals = m.group(1).strip(), m.group(2).split()
        if len(vals) >= 2:
            wrows.append({"label": label, "values": vals})
    # 干支/经脉这类：标签极短、值都是短词
    if (2 <= len(wrows) <= 8 and not _is_clinical(wrows)
            and all(len(r["label"]) <= 6 for r in wrows)
            and all(len(v) <= 6 for r in wrows for v in r["values"])):
        return {"mode": "label_words", "rows": wrows}

    return None


def main():
    terms = [json.loads(l) for l in TERMS.open(encoding="utf-8")]
    points = {t["canonical"]: t["term_id"] for t in terms if t["domain"] == "point"}
    recs = [json.loads(l) for l in TECH.open(encoding="utf-8")]

    kept, dropped, structured, flat = 0, 0, 0, 0
    for r in recs:
        newtabs = []
        seen = {}
        for t in r["extra"]["tables"]:
            raw = (t.get("raw") or "").strip()
            title = (t.get("title") or "").strip()
            # 退化表：标题只有标点或正文太短
            if len(raw) < 25 or not re.search(r"[\u4e00-\u9fff0-9]", title):
                dropped += 1
                continue
            key = t["id"]
            if key in seen:                      # 同 id 保留内容更长的那张
                if len(raw) <= len(seen[key]["raw"]):
                    dropped += 1
                    continue
            parsed = parse_table(raw, title)
            t["parsed"] = parsed
            t["note"] = None if parsed else "多列文本，未结构化；按 raw 全文检索"
            t["points"] = sorted({p: points[p] for p in points if p in raw}.items())
            t["points"] = [{"canonical": k, "term_id": v} for k, v in t["points"]]
            seen[key] = t
            newtabs.append(t)
            kept += 1
            if parsed:
                structured += 1
            else:
                flat += 1
        r["extra"]["tables"] = newtabs

    with TECH.open("w", encoding="utf-8") as f:
        for r in recs:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    print(f"保留 {kept} 张，剔除 {dropped} 张（退化/重复）")
    print(f"  档A 已结构化 {structured}，档B 仅原文 {flat}")
    for r in recs:
        for t in r["extra"]["tables"]:
            if t["parsed"]:
                print(f"\n  {t['id']} {t['title'][:24]}  ({t['parsed']['mode']})")
                for row in t["parsed"]["rows"][:3]:
                    print(f"     {row['label']}: {row['values'][:8]}")
                break
        else:
            continue
        break


if __name__ == "__main__":
    main()
