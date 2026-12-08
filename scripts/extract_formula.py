# -*- coding: utf-8 -*-
"""extract_formula.py —— v0 规则抽取器（只为验证 schema，不做生产）

支持三种结构（见 docs/数据形态盘点表.md §2）：
  A 厚·方括号型  〔方名〕 + 〔组成〕〔主治〕〔用法〕〔加减〕
  B 薄·病名型    病名： + 验方治疗：专家经验方—方名 + 裸行组成
  C 混合型       N）病：方名 + 「方剂组成：」在段尾

输出：data/03_cir/formulas.jsonl + 统计
用法：python scripts/extract_formula.py <目录> [--out path] [--dump N]
"""
import argparse
import json
import re
import sys
import zipfile
from pathlib import Path

FIELD_WORDS = {"组成", "主治", "用法", "功效", "功能", "加减", "备注", "方解",
               "方义", "典型病例", "典型案例", "案例", "病案", "按语", "经验方",
               "病名", "方药", "处方", "组成】", "服法", "饮法", "注意", "禁忌"}

BRACKET = r"[〔﹝【\[]"
BRACKET_END = r"[〕﹞】\]]"

UNIT_PATTERNS = {
    "A": re.compile(rf"^[\d\s\-－—、.．]*{BRACKET}\s*([^〔﹝【\]]{{2,24}}?)\s*{BRACKET_END}\s*$"),
    "B": re.compile(r"^病名\s*[:：]\s*(.+)$"),
    "C": re.compile(r"^\d+\s*[）)]\s*(.+)$"),
}

# 段内方名标记：「19－1【止咳定喘汤】」「21－1〔麻杏射胆汤〕」
# 真实文稿里医生简介与下一首方的名字常挤在同一段，整段匹配认不出这个起点，
# 两首方就被塞进同一个单元——方名取第一首、组成取到第二首（实测 3 条）。
# 不加 ^：既要在段首 match，也要在段中 search 找切点。
INLINE_FORMULA = re.compile(
    rf"\d{{1,3}}\s*[－\-—]\s*\d{{1,3}}\s*[、.]?\s*{BRACKET}\s*([^〔﹝【\]]{{2,24}}?)\s*{BRACKET_END}")

# 无编号的方名紧跟「组成」：「〔加味散偏汤〕国宝级名老中医验方大全 〔组成〕」
# 有编号的走上面那条；这条只认「方名 + 短尾巴 + 组成」的形态，避免把正文里的
# 〔备注〕〔用法〕也当成起点。
NAME_THEN_COMP = re.compile(
    rf"{BRACKET}\s*([^〔﹝【\]]{{2,24}}?)\s*{BRACKET_END}[^〔﹝【\]]{{0,30}}?{BRACKET}\s*组成")

# 圆括号写方名：「2－1（加味五金汤）」——只有带编号时才认，
# 否则正文里每一个（…）都会变成起点
INLINE_PAREN = re.compile(r"\d{1,3}\s*[－\-—]\s*\d{1,3}\s*[、.]?\s*[（(]\s*([\u4e00-\u9fff]{2,14})\s*[）)]")

# 独立成行的方名 + 短尾巴：「〔加味散偏汤〕国宝级名老中医验方大全」
# 尾巴里不能再有括号（有括号就是正文）。字段词（组成/主治/…）一律排除，
# 否则每一段〔组成〕都会变成新单元的起点。
NAME_LINE = re.compile(rf"^\s*{BRACKET}\s*([^〔﹝【\]]{{2,24}}?)\s*{BRACKET_END}\s*(.{{0,20}})$")

DOCTOR_PATTERNS = [
    re.compile(r"^[一二三四五六七八九十]+、\s*(\S{2,10})$"),
    re.compile(r"^\d+、\s*(\S{2,10}?)\s*[（(]"),
]

# 药味：药名 + 可选炮制 + 剂量区间 + 单位
HERB_RE = re.compile(
    r"(?P<name>[\u4e00-\u9fff]{1,8})"
    r"(?:[（(](?P<prep1>[^）)]{0,8})[）)])?"
    r"\s*(?P<d1>\d+(?:\.\d+)?)"
    r"(?:\s*[-–~～—－]\s*(?P<d2>\d+(?:\.\d+)?))?"
    r"\s*(?P<unit>克|g|G|钱|两|㎎|mg|毫升|ml)"
)
# 「升麻克」这类有单位无数字
HERB_NODOES_RE = re.compile(r"(?P<name>[\u4e00-\u9fff]{2,6})(?P<unit>克|钱|两)(?![\d])")
SPLIT_RE = re.compile(r"[，,、；;]")
NUM_PREFIX = re.compile(r"^(?:\d+\s*[.。、]|[（(]\s*\d+\s*[）)]|[①-⑳])\s*")


def docx_paragraphs(path):
    with zipfile.ZipFile(path) as z:
        xml = z.read("word/document.xml").decode("utf-8", "ignore")
    out = []
    for p in re.findall(r"<w:p[ >].*?</w:p>", xml, re.S):
        t = "".join(re.findall(r"<w:t(?:\s[^>]*)?>(.*?)</w:t>", p, re.S))
        t = (t.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">"))
        t = re.sub(r"[\s\u3000]+", " ", t).strip()
        out.append(t)
    return out


def detect_type(paras):
    body = [p for p in paras if p]
    score = {}
    for k, pat in UNIT_PATTERNS.items():
        score[k] = sum(1 for p in body if pat.match(p))
    # 去掉「〔组成〕」这类误命中
    best = max(score, key=lambda k: score[k])
    return best, score


FORMULA_MARKS = (INLINE_FORMULA, INLINE_PAREN, NAME_THEN_COMP)


def _next_formula_mark(text):
    """返回下一个方名起点（段内编号式 / 圆括号式 / 无编号式），没有则 None"""
    cands = [m for rx in FORMULA_MARKS for m in rx.finditer(text)]
    return min(cands, key=lambda m: m.start()) if cands else None


def _split_points(text):
    """段内除起点之外的所有方名位置（0 是它自己，不算切点）"""
    pts = sorted({m.start() for rx in FORMULA_MARKS for m in rx.finditer(text)
                  if m.start() > 0})
    return [p for i, p in enumerate(pts) if i == 0 or p - pts[i - 1] > 12]


def _presplit_inline(body):
    """把「医生简介 + 下一首方名」挤在同一段的段落，从方名处拆开。

    为什么要 >0 才算切点：段首那个标记是这一首方自己的名字，
    在它那里切会把整段原样留下、永远找不到第二首（第一版就栽在这）。
    """
    out = []
    for ln, t in body:
        pts = _split_points(t)
        if not pts:
            out.append((ln, t))
            continue
        prev = 0
        for p in pts:
            seg = t[prev:p].strip()
            if seg:
                out.append((ln, seg))
            prev = p
        tail = t[prev:].strip()
        if tail:
            out.append((ln, tail))
    return [(ln, t) for ln, t in out if t]


def split_units(paras, kind):
    """按类型切分单元，返回 [(起始段号, 医生名, 原文段落列表)]"""
    body = [(i + 1, p) for i, p in enumerate(paras) if p]
    if kind == "A":
        body = _presplit_inline(body)
    pat = UNIT_PATTERNS[kind]

    def is_start(p):
        if pat.match(p):
            return True
        if kind != "A":
            return False
        m = _next_formula_mark(p)
        if m is not None and m.start() == 0:
            return True
        nl = NAME_LINE.match(p)
        if not nl or nl.group(1) in FIELD_WORDS:
            return False
        tail = nl.group(2).strip()
        return not any(c in tail for c in "〔﹝【[]")

    starts = [i for i, (ln, p) in enumerate(body) if is_start(p)]
    if not starts:
        return []
    units = []
    for idx, s in enumerate(starts):
        e = starts[idx + 1] if idx + 1 < len(starts) else len(body)
        # 医生行：本单元之前最多 3 段内
        doctor = None
        for back in range(1, 4):
            if s - back < 0:
                break
            txt = body[s - back][1]
            for dp in DOCTOR_PATTERNS:
                m = dp.match(txt)
                if m:
                    doctor = m.group(1).strip()
                    break
            if doctor:
                break
        units.append((body[s][0], doctor, body[s:e]))
    if kind == "B":
        units = _split_multi_formula_units(units)
    return units


def _split_multi_formula_units(units):
    """B 型一个单元里常有「验方治疗1 / 2 / 3」多首方。

    不拆开就会方名取第一首、组成取第二首——数据错配，比漏抽更糟。
    拆的时候要把单元开头的「病名：X」补给每一段，否则后续段落认不出病名。
    """
    out = []
    for ln, doctor, rows in units:
        text = " ".join(t for _, t in rows)
        n = len(re.findall(r"验方治疗\s*\d*\s*[:：]", text))
        if n < 2:
            out.append((ln, doctor, rows))
            continue
        m_dz = re.search(r"病名\s*[:：]\s*(.+?)\s*验方治疗", text)
        dz = m_dz.group(1).strip() if m_dz else None
        segs = re.split(r"(?=验方治疗\s*\d*\s*[:：])", text)
        for sg in segs:
            sg = sg.strip()
            if not sg or not re.search(r"(?:经验方|家传方|秘方|》方|》)\s*[—\-－]", sg):
                continue
            prefix = f"病名：{dz} " if dz else ""
            out.append((ln, doctor, [(rows[0][0], prefix + sg)]))
    return out


def _cut_composition(text):
    """组成段截到第一个句号——但编号式（1。2。3。）不能用句号截。

    「1。柴胡10克 2。黄芩10克」把句号当编号分隔符，按句号截只剩「1」，
    整条组成丢失（实测 3 条）。判据：出现 ≥2 个「数字+。」才认定为编号式。
    注意「4。5克」是小数（句号当小数点），不能算编号。
    """
    if len(re.findall(r"\d{1,2}\s*。(?!\d)", text)) >= 2:
        return text
    return re.split(r"[。]", text)[0]


def parse_composition(text):
    """返回 (药味列表, 未解析片段)"""
    items, leftovers = [], []
    # 句号当小数点（「净蝉衣4。5克」）先还原，否则整味药丢
    text = re.sub(r"(\d)\s*。\s*(\d)", r"\1.\2", text)
    # 编号式「1。柴胡」再转顿号；带负向前查，避免把小数的残余当编号
    text = re.sub(r"\d{1,2}\s*。(?!\d)", "、", text)
    # 先按数字编号或标点粗切成 token，保留「各15克」的语义
    raw_tokens = SPLIT_RE.split(text)
    tokens = []
    for t in raw_tokens:
        t = NUM_PREFIX.sub("", t.strip())
        if t:
            tokens.append(t)

    pending = []  # 无剂量的药名，等待「各X克」
    for tok in tokens:
        # 「A、B、C各15克」场景：token 里带「各」
        m_each = re.search(r"(?P<name>[\u4e00-\u9fff]{1,8})\s*各\s*(?P<d>\d+(?:\.\d+)?)\s*(?P<u>克|g|钱|两|㎎)", tok)
        if m_each:
            dose = float(m_each.group("d"))
            unit = m_each.group("u")
            for name in pending:
                items.append({"herb_raw": name, "dose": dose, "unit": unit,
                              "unit_original": unit, "prep": None, "raw": name + tok})
            pending.clear()
            items.append({"herb_raw": m_each.group("name"), "dose": dose, "unit": unit,
                          "unit_original": unit, "prep": None, "raw": tok})
            continue

        found = False
        for m in HERB_RE.finditer(tok):
            prep = m.group("prep1") or ""
            items.append({
                "herb_raw": m.group("name"),
                "dose": float(m.group("d1")),
                "dose_max": float(m.group("d2")) if m.group("d2") else None,
                "unit": m.group("unit"),
                "unit_original": m.group("unit"),
                "prep": prep or None,
                "raw": m.group(0),
            })
            found = True
            if pending:
                pending.clear()  # 上一组无剂量药名无法归属，丢弃并计数
        if found:
            continue

        m2 = HERB_NODOES_RE.search(tok)
        if m2:  # 有单位无数字，如「升麻克」
            items.append({"herb_raw": m2.group("name"), "dose": None, "unit": m2.group("unit"),
                          "unit_original": m2.group("unit"), "prep": None, "raw": tok})
            continue

        # 纯药名（无剂量），进 pending，等下个「各」
        if re.fullmatch(r"[\u4e00-\u9fff]{2,5}", tok):
            pending.append(tok)
        else:
            leftovers.append(tok)

    if pending:
        for name in pending:
            items.append({"herb_raw": name, "dose": None, "unit": None,
                          "unit_original": None, "prep": None, "raw": name})
        leftovers.extend(pending)
    return items, leftovers


def fields_from_text(text):
    """从单元全文抽字段。标记可能在行首或行尾，统一处理。"""
    pat = re.compile(
        r"[〔﹝【\[]?\s*(组成|主治|用法|服法|饮法|功效|功能|加减|备注|方解|方义|典型病例|注意)\s*[〕﹞】\]]?\s*[:：]?"
    )
    parts = list(pat.finditer(text))
    out = {}
    for i, m in enumerate(parts):
        key = m.group(1)
        key = {"服法": "用法", "饮法": "用法", "功能": "功效", "方义": "方解"}.get(key, key)
        end = parts[i + 1].start() if i + 1 < len(parts) else len(text)
        val = text[m.end():end].strip(" 。；;，,")
        if val:
            out.setdefault(key, []).append(val)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("root", nargs="+")
    ap.add_argument("--out", default=None)
    ap.add_argument("--dump", type=int, default=0, help="打印前 N 条样本")
    a = ap.parse_args()

    files = []
    for r in a.root:
        files += [f for f in sorted(Path(r).glob("*.docx")) if not f.name.startswith("~$")]
    out_path = Path(a.out) if a.out else Path(__file__).resolve().parents[1] / "data" / "03_cir" / "formulas.jsonl"
    out_path.parent.mkdir(parents=True, exist_ok=True)

    all_recs, stats = [], []
    seq = 0
    for f in files:
        paras = docx_paragraphs(f)
        kind, score = detect_type(paras)
        units = split_units(paras, kind)
        recs = []
        comp_total = comp_ok = 0
        for start_line, doctor, rows in units:
            text = " ".join(p for _, p in rows)
            fields = fields_from_text(text)
            dz = None
            name = None
            m = UNIT_PATTERNS[kind].match(rows[0][1])
            if m:
                name = m.group(1).strip()
            elif kind == "A":
                # 段内起点（「19－1【止咳定喘汤】﹝组成﹞…」）整段匹配不了，单独兜底
                mi = _next_formula_mark(rows[0][1])
                if mi and mi.start() == 0:
                    name = mi.group(1).strip()
                else:
                    nl = NAME_LINE.match(rows[0][1])
                    if nl and nl.group(1) not in FIELD_WORDS:
                        name = nl.group(1).strip()
            if kind == "B":
                mt = re.search(r"验方治疗\s*\d*\s*[:：]\s*(.+?)\s*—\s*(.+)$", rows[0][1] if False else " ".join(p for _, p in rows[:3]))
                if mt:
                    doctor = doctor or mt.group(1).replace("经验方", "").strip()
                    name = mt.group(2).strip()
            if kind == "C" and name and "：" in name:
                dz_c, name = name.split("：", 1)
                dz = dz_c.strip()
                name = name.strip()
            if kind == "C":
                m_exp = re.search(r"推荐专家\s*([\u4e00-\u9fff]{2,4})", text)
                if m_exp:
                    doctor = m_exp.group(1)
            if not name or name in FIELD_WORDS:
                continue
            comp_raw = " ".join(fields.get("组成", []))
            comp_raw = _cut_composition(comp_raw) if comp_raw else comp_raw
            if kind == "B":
                # B 型整个单元常压成一段，直接在全文上正则拆
                m_full = re.search(
                    r"病名\s*[:：]\s*(?P<dz>.+?)\s*验方治疗\s*\d*\s*[:：]\s*"
                    r"(?P<exp>[^—\-－]{0,24}?)(?:经验方|家传方|秘方|》方|》)\s*[—\-－]\s*(?P<fn>.+?)\s+"
                    r"(?P<comp>[^病名]*?)(?=病名\s*[:：]|$)", text)
                if m_full:
                    doctor = (m_full.group("exp").strip().lstrip("《") or doctor)
                    name = m_full.group("fn").strip()
                    comp_raw = m_full.group("comp").strip()
                    dz = m_full.group("dz").strip()
                else:
                    # B 型第二种写法：古籍方「方名 组成……」没有「验方治疗」
                    m_dz = re.match(r"病名\s*[:：]\s*(.+?)(?=\s|$)", text)
                    dz = m_dz.group(1).strip() if m_dz else None
                    rest = text[m_dz.end():].strip() if m_dz else text
                    m_nc = re.match(r"([\u4e00-\u9fff（）()·]{2,14})\s+(.+)", rest)
                    if m_nc:
                        name = m_nc.group(1).strip()
                        comp_raw = m_nc.group(2).strip()
                        comp_raw = re.split(r"(?:功效|主治|用法|注)", comp_raw)[0]
            if False:
                # B 型无标记：取「验方治疗」行之后的第一个非空行
                for i, (_, p) in enumerate(rows):
                    if re.search(r"验方治疗", p):
                        for _, nxt in rows[i + 1:]:
                            if re.search(r"\d\s*(克|g|钱|两|㎎)", nxt):
                                comp_raw = nxt
                                break
                        break
            items, leftovers = parse_composition(comp_raw) if comp_raw else ([], [])
            comp_total += 1
            if items:
                comp_ok += 1
            seq += 1
            recs.append({
                "record_id": f"rec-{seq:05d}",
                "record_type": "formula",
                "source": {"doc_id": f.stem, "page": None,
                           "block": None, "para": start_line},
                "provenance": {"extractor": "rule", "confidence": 0.9,
                               "human_decision": None},
                "expert": doctor,
                "clinical": {"disease": ([dz] if dz else []),
                             "syndrome": [], "symptoms": [],
                             "tongue": [], "pulse": []},
                "constraints": {"indications": [], "contraindications": [],
                                "cautions": [], "unparsed": []},
                "evidence": {"original": " ".join(p for _, p in rows)[:2000]},
                "plain": {"summary": "", "terms": []},
                "rationale": fields.get("方解", [""])[0] if fields.get("方解") else "",
                "extra": {"主治": " ".join(fields.get("主治", [])),
                          "用法": " ".join(fields.get("用法", [])),
                          "功效": " ".join(fields.get("功效", [])),
                          "未解析片段": leftovers[:5]},
                "missing_reasons": {},
                "body": {
                    "formula_name": name,
                    "composition": items,
                    "indications": " ".join(fields.get("主治", [])),
                    "usage": " ".join(fields.get("用法", [])),
                    "modification": fields.get("加减", []),
                    "case_refs": [{"label": "典型病例", "text": c[:800]}
                                  for c in fields.get("典型病例", []) if c.strip()],
                },
            })
        all_recs.extend(recs)
        stats.append({"file": f.name, "kind": kind, "units": len(units),
                      "records": len(recs), "comp": comp_total,
                      "comp_ok": comp_ok,
                      "bracket_hits": score})

    with out_path.open("w", encoding="utf-8") as fh:
        for r in all_recs:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")

    print(f"{'文件':34s}{'型':>3}{'单元':>5}{'记录':>5}{'有组成':>7}{'解析成功':>8}{'成功率':>7}")
    for s in stats:
        rate = (s["comp_ok"] / s["comp"] * 100) if s["comp"] else 0
        print(f"{s['file'][:34]:34s}{s['kind']:>3}{s['units']:>5}{s['records']:>5}"
              f"{s['comp']:>7}{s['comp_ok']:>8}{rate:>6.0f}%")
    tot_c = sum(s["comp"] for s in stats)
    tot_ok = sum(s["comp_ok"] for s in stats)
    print(f"\n合计 {len(all_recs)} 条记录；组成解析 {(tot_ok/tot_c*100 if tot_c else 0):.0f}% "
          f"({tot_ok}/{tot_c})")
    print(f"输出 -> {out_path}")

    if a.dump:
        print("\n=== 样本 ===")
        for r in all_recs[:a.dump]:
            b = r["body"]
            print(f"\n[{r['record_id']}] {b['formula_name']}  专家={r['expert']}")
            print(f"  病名={r['clinical']['disease']}")
            print(f"  药味 {len(b['composition'])}: " +
                  "、".join(f"{c['herb_raw']}{c['dose'] or '?'}{c['unit'] or ''}"
                            for c in b["composition"][:8]))
            print(f"  主治: {b['indications'][:50]}")
            print(f"  用法: {b['usage'][:40]}")
            if b["modification"]:
                print(f"  加减 {len(b['modification'])} 条: {b['modification'][0][:40]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
