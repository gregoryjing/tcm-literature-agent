# -*- coding: utf-8 -*-
"""survey_fields.py —— 数据形态盘点：字段标记出现率与重复度统计

用途：给「数据形态盘点表」提供量化依据，不抽字段、不改原文。
统计口径：以"标记出现次数"为单位，不是"记录数"（记录切分规则尚未定）。
"""
import re
import sys
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

# 字段标记：名称 -> 正则（容忍全角/半角、不同括号种类）
MARKERS = {
    "病名": r"病名\s*[:：]",
    "验方治疗": r"验方治疗\s*\d*\s*[:：]",
    "组成": r"[〔﹝【\[]\s*组成\s*[〕﹞】\]]|组成\s*[:：]",
    "主治": r"[〔﹝【\[]\s*主治\s*[〕﹞】\]]|主治\s*[:：]",
    "用法": r"[〔﹝【\[]\s*(用法|服法|饮法)\s*[〕﹞】\]]|(用法|服法|饮法)\s*[:：]",
    "功效": r"[〔﹝【\[]\s*(功效|功能|功用)\s*[〕﹞】\]]|(功效|功能|功用)\s*[:：]",
    "加减": r"[〔﹝【\[]\s*加减\s*[〕﹞】\]]|加减\s*[:：]",
    "备注": r"[〔﹝【\[]\s*备注\s*[〕﹞】\]]",
    "禁忌": r"注意\s*[:：]|禁忌|慎用|不宜|忌用|禁用",
    "方解": r"[〔﹝【\[]\s*(方解|方义)\s*[〕﹞】\]]|(方解|方义)\s*[:：]",
    "病例": r"[〔﹝【\[]\s*典型病例\s*[〕﹞】\]]|复诊\s*[:：]|医案",
    "剂量换算": r"1\s*钱\s*=\s*[\d.]+\s*[gG克]",
    "专家署名": r"推荐专家|经验方|名老中医|主任医师|教授",
}

# 方名标记：各种括号包起来的短语，用于估算条目数与跨文件重复
BRACKETED = re.compile(r"[〔﹝【\[（(]([^〕﹞】\]）)\n]{3,20})[〕﹞】\]）)]")
BAD_BRACKET_WORDS = {"组成", "主治", "用法", "功效", "功能", "加减", "备注", "方解",
                     "方义", "典型病例", "经验方", "病名", "方药", "处方"}


def paragraphs(path):
    with zipfile.ZipFile(path) as z:
        xml = z.read("word/document.xml").decode("utf-8", "ignore")
    out = []
    for p in re.findall(r"<w:p[ >].*?</w:p>", xml, re.S):
        t = "".join(re.findall(r"<w:t(?:\s[^>]*)?>(.*?)</w:t>", p, re.S))
        t = re.sub(r"[\s\u3000]+", " ", t).strip()
        out.append(t)
    return out


def main():
    roots = [Path(a) for a in sys.argv[1:]]
    if not roots:
        print("用法: python survey_fields.py <目录1> [目录2 ...]", file=sys.stderr)
        return 1

    rows = []
    all_formulas = defaultdict(set)  # 方名 -> 出现的文件集合
    for root in roots:
        for f in sorted(root.glob("*.docx")):
            if f.name.startswith("~$"):
                continue
            try:
                paras = paragraphs(f)
            except Exception as e:  # noqa: BLE001
                print(f"读取失败 {f.name}: {e}", file=sys.stderr)
                continue
            text = "\n".join(paras)
            cnt = Counter()
            for name, pat in MARKERS.items():
                cnt[name] = len(re.findall(pat, text))
            # 方名：括号短语里排除字段名
            names = [m for m in BRACKETED.findall(text) if m.strip() not in BAD_BRACKET_WORDS]
            for n in names:
                all_formulas[n.strip()].add(f.name)
            rows.append({
                "file": f.name,
                "paras": len([p for p in paras if p]),
                "chars": len(text),
                "bracket_names": len(names),
                **cnt,
            })

    cols = ["file", "paras", "chars", "bracket_names"] + list(MARKERS)
    print("\t".join(cols))
    for r in rows:
        print("\t".join(str(r.get(c, 0)) for c in cols))

    print("\n=== 跨文件重复（同一方名出现在 ≥2 个文件）===")
    dup = {k: v for k, v in all_formulas.items() if len(v) >= 2}
    print(f"不同方名总数: {len(all_formulas)}；重复方名数: {len(dup)}")
    for k, v in sorted(dup.items(), key=lambda x: -len(x[1]))[:15]:
        print(f"  {k}: {len(v)} 个文件 -> {', '.join(sorted(v))[:80]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
