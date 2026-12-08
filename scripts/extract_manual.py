# -*- coding: utf-8 -*-
"""extract_manual.py —— 从手册 PDF 抽 technique（128 项）

处理 6 个已知坑：
  1) 一级标题 3 变体（常用器具及基本操作方法 / 、穴线及 / 、穴位及）→ 按「编号+关键词」
  2) 步骤二级嵌套（进针法 5 种、补泻手法 8 种）→ children
  3) 表格（14 张）→ 单独抽成 raw_table，不当正文
  4) 图（46 张）→ 只留图注
  5) 页眉页脚 → 每页首行纯数字即页码，剔除；目录页的「目 录」行剔除
  6) 个别字丢失 → 记录可疑处（连续空格、孤立符号）

用法：python scripts/extract_manual.py [--out path]
"""
import argparse
import json
import os
import re
from pathlib import Path

try:
    from pypdf import PdfReader
except ImportError:  # 只有重抽手册才需要它，其余环节零依赖
    PdfReader = None

ROOT = Path(__file__).resolve().parents[1]
# 手册 PDF 不随仓库分发（639 页）；仅在需要重抽时通过参数指定路径。
# 用 --pdf 或环境变量 ZHENGLIU_MANUAL_PDF 指定，不写死源机器路径。
PDF = Path(os.environ.get("ZHENGLIU_MANUAL_PDF",
                          ROOT / "docs" / "中医医疗技术手册2026版.pdf"))

CN = "一二三四五六七八九十"
SEC_RX = re.compile(rf"^第([{CN}]+)节[　 ]*(\S.*?)\s*$")
CH_RX = re.compile(rf"^第([{CN}]+)章[　 ]*(\S.*?)\s*$")
TOC_TITLE = "中医医疗技术手册"
BODY_OFFSET = 7          # 实测：PDF 页 = 正文页 + 7

# 一级小标题：编号只用来定位，**角色必须靠关键词判定**
# 教训：按序号硬映射会把「二、临床应用举例」当成「二、主要适应证」（骨折整复技术）
ORD_RX = re.compile(r"^([一二三四五六七八九十]+)[、.]\s*(.*)$")
# 二级括号编号也可能承载角色：中药腐蚀技术用「（二）主要适应证」
ORD2_RX = re.compile(r"^[（(]([一二三四五六七八九十]+)[）)]\s*(.*)$")
# 三级数字编号也可能承载角色：牵引技术的子技术里写「2. 适应证」
NUM_RX = re.compile(r"^(\d{1,2})\s*[.．、]\s*(.*)$")


def _role_of(text):
    """把标题文字映射到段角色；认不出返回 None（≠ 猜一个默认值）"""
    for k, rx in ROLE_RX:
        if rx.search(text):
            return k
    return None
ROLE_RX = [
    ("indications",       re.compile(r"适应证")),
    ("contraindications", re.compile(r"禁忌")),
    ("precautions",       re.compile(r"注意事项|注意事")),
    ("examples",          re.compile(r"临床应用举例|临床举例|应用举例|病案举例")),
    ("intro_tools",       re.compile(r"常用器具|基本操作方法|操作方法|器具")),
]
BLOCK_KEYS = ["intro_tools", "indications", "contraindications", "precautions",
              "examples", "subtopic"]
STEP1 = re.compile(r"^(\d{1,2})\s*[.．、]\s*(.*)$")
STEP2 = re.compile(r"^[（(](\d{1,2})[）)]\s*(.*)$")
TABLE_RX = re.compile(r"^表\s*(\d+)\s*[-–]\s*(\d+)[　 ]*(.*)$")
# 表格块遇到这些小标题就要停，否则会把下一小节吞进去
TABLE_STOP = re.compile(r"^[（(][一二三四五六七八九十][）)]")
FIG_RX = re.compile(r"^图\s*(\d+)\s*[-–]\s*(\d+)[　 ]*(.*)$")
WRITER_RX = re.compile(r"^[（(]撰写人[：:]\s*(.+?)[）)]$")
# 实测缺字修复：PDF 的 ToUnicode 有个别洞
TITLE_FIX = {"针技术": "鍉针技术"}


def page_texts(pdf):
    r = PdfReader(str(pdf))
    out = []
    for p in r.pages:
        lines = (p.extract_text() or "").split("\n")
        # 剔除首行纯数字页码 与 目录页的「目 录」
        if lines and re.fullmatch(r"\d{1,4}", lines[0].strip()):
            lines = lines[1:]
        lines = [l for l in lines if not re.fullmatch(r"目\s*录", l.strip())]
        out.append(lines)
    return out


def parse_toc(pages):
    """返回 [(章名, 节名, 正文起始页)] 与 {章: 章名}"""
    toc = "\n".join("\n".join(pages[i]) for i in range(4, 10))
    # 目录里长节名会折行：本行不以页码结尾则与下一行合并
    raw = toc.split("\n")
    merged = []
    i = 0
    while i < len(raw):
        line = raw[i]
        if re.match(rf"^第[{CN}]+[章节]", line.strip()) and not re.search(r"\d{1,3}\s*$", line):
            nxt = raw[i + 1].strip() if i + 1 < len(raw) else ""
            if nxt and not re.match(rf"^第[{CN}]+[章节]", nxt):
                line = line.rstrip() + nxt
                i += 1
        merged.append(line)
        i += 1
    chs, secs = {}, []
    cur_ch = None
    for line in merged:
        m = CH_RX.match(line.replace("...", " "))
        if m:
            cur_ch = re.sub(r"[\s.]+\d{1,3}\s*$", "", m.group(2)).strip(" .")
            chs[m.group(1)] = cur_ch
            continue
        m = SEC_RX.match(line.replace("...", " "))
        if m and cur_ch:
            body = m.group(2)
            pm = re.search(r"(\d{1,3})\s*$", body)
            if pm:
                title = re.sub(r"[.\s]+\d{1,3}\s*$", "", body).strip(" .")
                title = TITLE_FIX.get(title, title)
                secs.append((cur_ch, title, int(pm.group(1))))
    return chs, secs


def slice_pages(pages, start_body, end_body):
    """按正文页范围取行（含两端）"""
    lo = start_body + BODY_OFFSET - 1
    hi = end_body + BODY_OFFSET - 1
    lines = []
    for i in range(max(0, lo), min(len(pages), hi + 1)):
        lines.extend(pages[i])
    return lines


def parse_steps(lines):
    """解析 1./（1） 两级步骤"""
    steps, cur, sub = [], None, None
    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        m2 = STEP2.match(s)
        if m2:
            body2 = m2.group(2).strip()
            # 「指切进针法　又称…」：全角空格前是标题
            msp = re.match(r"^(\S{2,10})[\u3000]+(.+)$", body2)
            if msp:
                body2, child_detail = msp.group(1), msp.group(2)
            else:
                child_detail = ""
            child = {"seq": int(m2.group(1)), "action": body2,
                     "detail": child_detail, "children": []}
            if cur is None:
                cur = {"seq": len(steps) + 1, "action": "", "children": []}
                steps.append(cur)
            cur["children"].append(child)
            sub = child
            continue
        m1 = STEP1.match(s)
        if m1:
            cur = {"seq": int(m1.group(1)), "action": m1.group(2).strip(),
                   "detail": "", "children": []}
            steps.append(cur)
            sub = None
            continue
        # 续行进 detail，不污染 action（标题与正文要分开）
        if sub is not None:
            sub["detail"] = (sub.get("detail", "") + s).strip()
        elif cur is not None:
            cur["detail"] = (cur.get("detail", "") + s).strip()
    return steps


def extract_embedded_formulas(lines):
    """从技术正文里摘出内嵌方药（中药外治类常见）。

    锚点不是「方名像不像药」，而是**有没有【参考方药】这类组成标签**。
    早期版本用「名字里含膏/散/汤」当判据，把「石膏托」「扫散法」误抓成方剂。
    返回 (formulas, 剩余行)。
    """
    COMP = {"参考方药", "药物组成", "处方", "方药", "方剂组成"}
    TAG = re.compile(r"^【([^】]{2,10})】\s*(.*)$")
    TAGMAP = {"参考方药": "composition_raw", "药物组成": "composition_raw",
              "处方": "composition_raw", "方药": "composition_raw",
              "方剂组成": "composition_raw", "用法": "usage", "功效": "effect",
              "主治": "indication", "制剂制备": "preparation", "制备": "preparation",
              "制备方法": "preparation", "方解": "rationale"}
    FNAME = re.compile(r"^\d{1,2}\s*[.．、]\s*([\u4e00-\u9fff（）()·]{2,14}?)\s*"
                       r"(?:（出自《([^》]{2,24})》）)?\s*$")

    def has_comp(seq):
        for x in seq:
            mt = TAG.match(x)
            if mt and mt.group(1) in COMP:
                return True
        return False

    if not any(has_comp([l.strip()]) for l in lines):
        return [], lines

    def split_inline(f):
        """组成里内联的「功效：…」「用法：…」要拆出来"""
        txt = f["composition_raw"]
        for key, pat in (("effect", r"功效[：:]"), ("indication", r"主治[：:]"),
                         ("usage", r"用法[：:]")):
            m = re.search(pat, txt)
            if m:
                head, tail = txt[:m.start()], txt[m.start():]
                f["composition_raw"] = head.strip()
                if not f.get(key):
                    f[key] = re.sub(pat, "", tail).strip()
                break
        return f

    formulas, rest = [], []
    i = 0
    while i < len(lines):
        s0 = lines[i].strip()
        m = FNAME.match(s0)
        nxt = [x.strip() for x in lines[i + 1:i + 3]]
        if m and has_comp(nxt):
            f = {"formula_name": m.group(1).strip(),
                 "source_text": (m.group(2) or "").strip(),
                 "composition_raw": "", "usage": "", "effect": "",
                 "indication": "", "preparation": "", "anonymous": False}
            field = None
            i += 1
            while i < len(lines):
                t = lines[i].strip()
                if not t:
                    i += 1
                    continue
                m2 = FNAME.match(t)
                if m2 and has_comp([x.strip() for x in lines[i + 1:i + 3]]):
                    break
                if ORD_RX.match(t) or (ORD2_RX.match(t) and _role_of(ORD2_RX.match(t).group(2))):
                    break
                mt = TAG.match(t)
                if mt:
                    key = TAGMAP.get(mt.group(1))
                    if not key:
                        break                    # 别的标签，本条到此为止
                    field = key
                    f[field] = (f.get(field, "") + mt.group(2)).strip()
                    i += 1
                    continue
                if field:
                    f[field] = (f[field] + t).strip()
                else:
                    f["composition_raw"] = (f["composition_raw"] + t).strip()
                i += 1
            formulas.append(split_inline(f))
            continue
        # 只有组成标签、没有方名：匿名处方（中药敷贴技术常见），也要留
        mt = TAG.match(s0)
        if mt and mt.group(1) in COMP:
            f = {"formula_name": "", "source_text": "", "composition_raw": mt.group(2),
                 "usage": "", "effect": "", "indication": "",
                 "preparation": "", "anonymous": True}
            field = "composition_raw"
            i += 1
            while i < len(lines):
                t = lines[i].strip()
                if not t:
                    i += 1
                    continue
                if ORD_RX.match(t) or FNAME.match(t) or (TAG.match(t) and TAG.match(t).group(1) not in TAGMAP):
                    break
                mt2 = TAG.match(t)
                if mt2:
                    key = TAGMAP.get(mt2.group(1))
                    if key:
                        field = key
                        f[key] = (f.get(key, "") + mt2.group(2)).strip()
                        i += 1
                        continue
                f[field] = (f[field] + t).strip()
                i += 1
            formulas.append(split_inline(f))
            continue
        rest.append(s0)
        i += 1
    return formulas, rest


def split_numbered(lines):
    """把「1. xxx 2. yyy」拆成条目列表。

    逐行处理：一个子技术的适应证只有一条时没有编号，若整段 join 再拆
    会把两个子技术的适应证粘成一条（中药腐蚀技术踩过）。
    """
    HEAD = re.compile(r"^(?:[（(][一二三四五六七八九十]+[）)]|\d{1,2}\s*[.．、])?\s*"
                      r"(?:主要)?(?:适应证|禁忌证|注意事项)\s*$")
    # 先修复折行：上一行没有句末标点、「本行也不是新条目」→ 属于同一个词
    # （「…荨麻疹、软」+「组织损伤、腰肌劳损」曾经被切成两条）
    merged = []
    for ln in lines:
        t = re.sub(r"[\s\u3000]+", " ", ln.strip())
        if not t:
            continue
        starts_new = bool(re.match(r"^(?:\d{1,2}\s*[.．、]|[（(][一二三四五六七八九十]+[）)])", t))
        if merged and not starts_new and not re.search(r"[。！？；：:]\s*$", merged[-1]):
            merged[-1] += t
        else:
            merged.append(t)
    items = []
    for t in merged:
        if not t or HEAD.match(t):
            continue
        parts = re.split(r"(?:^|\s)(\d{1,2})\s*[.．、]\s*(?=[\u4e00-\u9fff（(])", t)
        if len(parts) == 1:
            items.append(t)
        else:
            if parts[0].strip():
                items.append(parts[0].strip())
            for i in range(1, len(parts) - 1, 2):
                if parts[i + 1].strip():
                    items.append(parts[i + 1].strip())
    return [{"raw": it, "parse_status": "unparsed"} for it in items if len(it) >= 4]


def _clean_blocks(lines):
    """拼接段内容，去掉残留的小标题（「（二）主要适应证」「2. 适应证」）"""
    HEAD = re.compile(r"^(?:[（(][一二三四五六七八九十]+[）)]|\d{1,2}\s*[.．、])?\s*"
                      r"(?:主要)?(?:适应证|禁忌证|注意事项)\s*$")
    out = []
    for l in lines:
        t = l.strip()
        if not t or HEAD.match(t):
            continue
        out.append(t)
    return " ".join(out).strip()


def parse_section(lines):
    """按一级小标题切段。角色由关键词决定，编号仅用于定位。

    返回 (blocks, order)。order 记录实际出现的标题序列，用于判定结构变异：
    - 标准 6 段：一=器具+操作 二=适应证 三=禁忌 四=注意 五=举例
    - 缺段型：只有一部分（骨折整复技术没有适应证/禁忌/注意）
    - 并列子技术型：一、二、三是平行子技术（牵引技术 = 皮肤/骨/布托牵引）
    """
    blocks = {k: [] for k in BLOCK_KEYS}
    order, cur = [], None
    for ln in lines:
        s = ln.strip()
        if not s:
            continue
        m = ORD_RX.match(s)
        if m:
            rest = m.group(2).strip()
            role = _role_of(rest)
            if role is None:
                role = "subtopic"        # 平行子技术，如「一、皮肤牵引」
            cur = role
            order.append((role, rest))
            LABELS = {"常用器具及基本操作方法", "主要适应证", "禁忌证", "注意事项",
                      "临床应用举例", "常用器具、穴位及基本操作方法",
                      "常用器具、穴线及基本操作方法"}
            if role == "subtopic":
                blocks[cur].append(f"【{rest}】")   # 保留子技术边界标记
            elif rest and rest not in LABELS:
                blocks[cur].append(rest)
            continue
        # 二/三级小标题只在**命中角色关键词**时才改角色，否则视为普通小标题
        # （「（三）鹿戏第一式」这类不能改，否则气功的功式会被当段落）
        m2 = ORD2_RX.match(s)
        if m2 and _role_of(m2.group(2)):
            cur = _role_of(m2.group(2))
            order.append((cur, m2.group(2).strip()))
            blocks[cur].append(s)          # 保留「（二）」标记，供器具/操作切分
            continue
        m3 = NUM_RX.match(s)
        if m3 and _role_of(m3.group(2)):
            cur = _role_of(m3.group(2))
            order.append((cur, m3.group(2).strip()))
            blocks[cur].append(s)          # 保留编号：它就是步骤序号
            continue
        if cur:
            blocks[cur].append(s)
    return blocks, order


def split_tables(block_lines):
    """把表格/图注从正文里分离"""
    text, tables, figs = [], [], []
    i = 0
    while i < len(block_lines):
        s = block_lines[i]
        mt = TABLE_RX.match(s)
        mf = FIG_RX.match(s)
        if mt:
            rows = [s]
            i += 1
            while i < len(block_lines) and not (
                    STEP1.match(block_lines[i]) or
                    TABLE_RX.match(block_lines[i]) or
                    FIG_RX.match(block_lines[i]) or
                    TABLE_STOP.match(block_lines[i]) or
                    ORD_RX.match(block_lines[i])):
                rows.append(block_lines[i])
                i += 1
                if len(rows) > 30:
                    break
            tables.append({"id": f"{mt.group(1)}-{mt.group(2)}", "title": mt.group(3),
                           "raw": " ".join(rows)})
            continue
        if mf:
            figs.append({"id": f"{mf.group(1)}-{mf.group(2)}", "caption": mf.group(3)})
            i += 1
            continue
        text.append(s.strip())
        i += 1
    return text, tables, figs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "data" / "03_cir" / "techniques.jsonl"))
    ap.add_argument("--pdf", default=str(PDF), help="手册 PDF 路径（默认取 ZHENGLIU_MANUAL_PDF）")
    a = ap.parse_args()

    pdf = Path(a.pdf)
    if PdfReader is None:
        print("缺少 pypdf，无法抽手册 PDF。安装：pip install pypdf")
        print("已有 techniques.jsonl 时不必跑这一步。")
        return 2
    if not pdf.exists():
        print(f"找不到手册 PDF：{pdf}")
        print("重抽技术侧才需要它；已有 techniques.jsonl 时不必跑这一步。")
        print("指定方式：--pdf <路径>，或设环境变量 ZHENGLIU_MANUAL_PDF")
        return 2

    pages = page_texts(pdf)
    chs, secs = parse_toc(pages)
    print(f"目录解析：{len(chs)} 章，{len(secs)} 节")

    # 节结束页 = 下一节起始页 - 1（按章顺序）
    recs, warn = [], []
    for idx, (ch, title, start) in enumerate(secs):
        end = secs[idx + 1][2] - 1 if idx + 1 < len(secs) else 639 - BODY_OFFSET
        lines = slice_pages(pages, start, end)

        # 节可能从页中间开始：从本节标题行之后切，避免吃进上一节尾巴
        cut = None
        for i, l in enumerate(lines):
            m = SEC_RX.match(l.strip())
            if m and m.group(2).strip().startswith(title[:4]):
                cut = i + 1
                break
        if cut is None:
            for i, l in enumerate(lines):
                if SEC_RX.match(l.strip()):
                    cut = i + 1
                    break
        if cut:
            lines = lines[cut:]
        else:
            warn.append(f"{title}(未找到节标题)")

        # 去掉残留的章/节标题行
        body = [l for l in lines if not SEC_RX.match(l.strip()) and not CH_RX.match(l.strip())]
        # 撰写人
        writer = None
        for l in body:
            m = WRITER_RX.match(l.strip())
            if m:
                writer = m.group(1).strip()
        body = [l for l in body if not WRITER_RX.match(l.strip())]

        # 先摘内嵌方药，否则处方会被当成步骤/器具（中药外治类 12 项、37 首方）
        emb_formulas, body = extract_embedded_formulas(body)

        blocks, order = parse_section(body)
        intro_lines = []
        # 首段（第一个一级小标题之前）是简介
        pre = []
        for l in body:
            if ORD_RX.match(l.strip()):
                break
            pre.append(l)
        intro_lines = pre

        # 并列子技术型（如一、皮肤牵引/二、骨牵引）：操作内容在 subtopic 里
        struct_variant = None
        steps_src_key = "intro_tools"
        if not blocks["intro_tools"] and blocks["subtopic"]:
            steps_src_key = "subtopic"
            struct_variant = "subtopic_organized"
        elif blocks["subtopic"]:
            # 一节下含平行子技术（外固定、中药腐蚀）：子技术内容也要进操作
            struct_variant = struct_variant or "subtopic_organized"
        if not any(k == "indications" for k, _ in order):
            struct_variant = struct_variant or "missing_sections"

        tool_lines, tables, figs = split_tables(blocks[steps_src_key])

        # 器具段与操作段可能在同一个 block 里，按「（二）」或「基本操作方法」再分
        # 注意排除「（一）常用器具及基本操作方法」这种把两者写在一行的标题
        def _is_oper_start(l):
            t = l.strip()
            if re.match(r"^[（(]二[）)]|^二、", t):
                return True
            return bool(re.search(r"基本操作方法|操作方法", t)) and not re.search(
                r"常用器具|常用物品|器具", t)

        oper_idx = next((i for i, l in enumerate(tool_lines) if _is_oper_start(l)),
                        len(tool_lines))
        tools_part = tool_lines[:oper_idx]
        steps_part = tool_lines[oper_idx:]
        # 子技术型：主操作在前半段时，把子技术内容也接上
        if steps_src_key == "intro_tools" and blocks["subtopic"] and not steps_part:
            steps_part = blocks["subtopic"]

        # 器具：取「（一）常用器具」之后到（二）之前，去掉小标题
        tool_desc = []
        for l in tools_part:
            t = l.strip()
            if re.match(r"^[（(][一二][）)]", t):
                continue
            if t:
                tool_desc.append(t)
        tools = ([{"name": "常用器具", "spec": None,
                   "raw": "".join(tool_desc)}] if tool_desc else [])
        steps = parse_steps(steps_part)
        if not steps:
            # 有些技术用散文描述操作、无编号步骤（如温针灸、刺络拔罐），不能丢
            prose = "".join(x.strip() for x in steps_part
                            if x.strip() and not re.match(r"^[（(][一二][）)]", x.strip()))
            if prose:
                steps = [{"seq": 1, "action": "操作流程（原文无编号）",
                          "detail": prose, "children": []}]

        cons = [{"raw": s, "parse_status": "unparsed"} for s in blocks["contraindications"] if s]
        prec = [{"raw": s, "parse_status": "unparsed"} for s in blocks["precautions"] if s]
        # 适应证按编号拆条，供实体链接逐条对齐；ind_raw 与条目同源，避免两处不一致
        ind_items = split_numbered(blocks["indications"])
        ind_raw = "；".join(i["raw"] for i in ind_items)

        # 缺什么要显式记，不能静默为空
        missing = {}
        if not ind_raw:
            missing["indications"] = ("原文无「主要适应证」小节"
                                      if struct_variant else "抽取为空")
        if not cons:
            missing["contraindications"] = ("原文无「禁忌证」小节"
                                            if struct_variant else "抽取为空")
        if not prec:
            missing["precautions"] = ("原文无「注意事项」小节"
                                      if struct_variant else "抽取为空")

        # 可疑：连续空格 / 孤立符号（缺字痕迹）
        allt = "".join(body)
        if re.search(r"[\u3000]{2,}|\s\s+", allt):
            warn.append(title)

        recs.append({
            "record_id": f"rec-T{idx+1:03d}",
            "record_type": "technique",
            "source": {"doc_id": "中医医疗技术手册2026", "page": start,
                       "pdf_page": start + BODY_OFFSET, "para": None},
            "provenance": {"extractor": "rule", "confidence": 0.9, "human_decision": None},
            "expert": writer,
            "clinical": {"disease": [], "syndrome": [], "symptoms": [],
                         "tongue": [], "pulse": []},
            "constraints": {"indications": ind_items, "contraindications": cons,
                            "cautions": prec, "unparsed": []},
            "evidence": {"original": " ".join(body)[:3000]},
            "plain": {"summary": "", "terms": []},
            "rationale": "",
            "extra": {"chapter": ch, "tables": tables, "figures": figs,
                      "structure_variant": struct_variant,
                      "section_order": [r for r, _ in order]},
            "missing_reasons": missing,
            "body": {
                "tech_name": title,
                "category": ch,
                "intro": " ".join(x.strip() for x in intro_lines if x.strip()),
                "tools": tools,
                "steps": steps,
                "indications": ind_raw,
                "contraindications": [c["raw"] for c in cons],
                "precautions": [p["raw"] for p in prec],
                "examples": blocks["examples"],
                "formulas": emb_formulas,
            },
        })

    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as f:
        for r in recs:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")

    # 统计
    def filled(r, k):
        v = r["body"].get(k)
        return bool(v) and (len(v) > 0 if isinstance(v, (list, str)) else True)

    print(f"抽出 {len(recs)} 项技术 -> {out.name}")
    for k in ["intro", "tools", "steps", "indications", "contraindications", "precautions", "examples"]:
        n = sum(1 for r in recs if filled(r, k))
        print(f"  {k:18s} {n:>3}/{len(recs)}  {n/len(recs)*100:5.1f}%")
    tb = sum(len(r["extra"]["tables"]) for r in recs)
    fg = sum(len(r["extra"]["figures"]) for r in recs)
    nest = sum(1 for r in recs if any(s["children"] for s in r["body"]["steps"]))
    print(f"  表格 {tb} 张 / 图 {fg} 个 / 有嵌套步骤的节 {nest}")
    if warn:
        print(f"  可疑缺字段落 {len(warn)} 项: {warn[:6]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
