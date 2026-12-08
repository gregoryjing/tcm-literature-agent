# -*- coding: utf-8 -*-
"""test_regimen.py —— regimen 录入解析的门槛（第 4 道）

为什么需要它：gate 的不变量测试不覆盖 ingest_structured.py。解析器曾把
`3.治则` 当证型名，凭空造出 11 条记录，而门槛全绿——没有测试看着它。

两道检查：
  A 夹具（永远跑）：把真实原文里出现过的 11 类格式变体压成夹具段落，
    断言解析器仍然认得出。防止「为了修 A 变体而弄坏 B 变体」。
  B 真文档（原件在就跑）：docs/01_converted_docx/心系肝胆病证与心脑血管疾病.docx
    断言 36 条 / 假记录 0 / 第一章 19 / 穴位 617 且逐字可回查 / 36 条全部有治则。
    这条是「合成用例通过 ≠ 真实文档跑通」的分界，所以两条都留。
  C 穴位名：与术语表比对，只标不改。
  D 分章：19/9/8 + 病名不串章 + 第一章 chapter=None 的原文原因。

用法：
    python scripts/test_regimen.py            # 两道都跑（原件缺失时 B 标 SKIP）
    python scripts/test_regimen.py --verbose
"""
import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import ingest_structured as IS  # noqa: E402

DOC = ROOT / "docs" / "01_converted_docx" / "心系肝胆病证与心脑血管疾病.docx"
OUT = ROOT / "data" / "03_cir" / "regimens.jsonl"
TERMS = ROOT / "data" / "04_terms" / "terms.jsonl"

CH1 = {"心悸", "不寐", "健忘", "胸痹", "癫狂"}
CH2 = {"头风", "中风"}
CH3 = {"高脂血症", "原发性高血压"}

# A 夹具：段落逐字取自真实文档（只截短），覆盖 11 类变体
FIXTURE = [
    "第二节 心悸",
    "一、 概述",
    "二、 辨证施治",
    "3、虚实辨别",                       # 无证据 → 必须进 excluded，不能成记录
    "虚证：心气虚、心血虚。",
    "1心气虚弱",                         # 变体：编号后无顿号（真实 p74）
    "（1）症状和体征患者表现为心悸气短。舌质淡胖；脉象细缓。",
    "（3）治疗原则以补益心气、宁心安神。",
    "A 天一处方组成",
    "主方",
    "左神门",
    "右巨阙",
    "辅方：",
    "左足三里",
    "B 临床操作标准",
    "针刺左神门以安神。",
    "2、心血亏虚",                       # 变体：数字+顿号
    "1.症状与体征",                      # 变体：内容在下一段
    "患者表现为心悸怔忡，面色苍白。舌质淡，脉细弱。",
    "2.证候分析",
    "久病失养，心神不宁。",
    "（3.）治则养血安神。",               # 变体：小数点在括号内（真实 p461）
    "（1）处方组成",                     # 变体：无「天一」二字（真实 p1395）
    "上肢主方",                          # 变体：带前缀的主方
    "左右百会、四神聪",                   # 变体：顿号 + 左右
    "左、右少海",                        # 变体：左右被顿号拆开（真实 p465）
    "（2）临床操作标准",
    "（一）痰浊扰心",                     # 变体：中文括号编号
    "1.症状与体征",
    "主症：头重如裹。",
    "舌象：舌淡胖，苔白腻。",
    "脉象：滑。",
    "3.治则",
    "健脾化痰。",
    "（1）天一处方组成",
    "上肢心、心包督脉主泻方",             # 变体：主泻方（真实 p976）
    "百会 中脘 天枢 足三里 丰隆",         # 变体：空格分隔、无左右
    "（2）临床操作标准",
    "（二）肝阳上亢",
    "1.症状与体征",
    "头痛多为胀痛。舌红，苔薄黄。",
    "3.治则",
    "平肝潜阳。",
    "天一处方组成",                      # 变体：无主辅标题，整行处方
    "太冲 百会 风池 太阳 合谷",
    "临床操作标准",
    "（三）气虚血瘀",
    "1.症状与体征",
    "胸闷刺痛，痛有定处。舌暗，脉涩。",
    "2.证候分析",
    "气虚推动无力，血行不畅。",
    "3.益气活血，通络止痛。",             # 变体：编号直接接治则正文（真实 p1966/p2022）
    "（1）处方组成",
    "左膻中 右心俞 左膈俞",
    "（2）临床操作标准",
]
BAD_SYNDROMES = {"治则", "治法", "治疗原则", "症状和体征", "症状与体征", "证候分析",
                 "方解", "临床操作标准", "概述", "病因", "病机分析"}


def check_fixture(v):
    recs, dropped, bad = IS.parse_with_audit(FIXTURE, "fixture")
    errs = []
    names = [r["syndrome"] for r in recs]
    if names != ["心气虚弱", "心血亏虚", "痰浊扰心", "肝阳上亢", "气虚血瘀"]:
        errs.append(f"证型抽取不对：{names}")
    if [d["syndrome"] for d in dropped] != ["虚实辨别"]:
        errs.append(f"无证据标题没有被排除：{[d['syndrome'] for d in dropped]}")
    if bad:
        errs.append(f"穴位回查失败：{bad}")
    by = {r["syndrome"]: r for r in recs}
    a = by.get("心气虚弱", {})
    if len(a.get("points", {}).get("主方", [])) != 2 or len(a.get("points", {}).get("辅方", [])) != 1:
        errs.append(f"主/辅方切分不对：{a.get('points')}")
    if "心悸气短" not in a.get("symptoms", ""):
        errs.append("症状没有接住同行内容")
    b = by.get("心血亏虚", {})
    if b.get("treatment") != "养血安神。":
        errs.append(f"（3.）治则没认出来：{b.get('treatment')!r}")
    if len(b.get("points", {}).get("主方", [])) != 3:
        errs.append(f"左右/X、Y 写法切分不对：{b.get('points', {}).get('主方')}")
    c = by.get("痰浊扰心", {})
    if len(c.get("points", {}).get("主方", [])) != 5:
        errs.append(f"主泻方标题下的穴位没进主方：{c.get('points')}")
    if "脉象" not in c.get("tongue_pulse", ""):
        errs.append(f"多行舌脉没合并：{c.get('tongue_pulse')!r}")
    d = by.get("肝阳上亢", {})
    if len(d.get("points", {}).get("处方", [])) != 5:
        errs.append(f"无主辅标题的整行处方没进「处方」：{d.get('points')}")
    e = by.get("气虚血瘀", {})
    if e.get("treatment") != "益气活血，通络止痛。":
        errs.append(f"无标签编号治则没认出来：{e.get('treatment')!r}")
    if v:
        for r in recs:
            print(f"    [夹具] {r['syndrome']} 主{len(r['points']['主方'])} "
                  f"辅{len(r['points']['辅方'])} 处方{len(r['points']['处方'])} "
                  f"舌脉={r['tongue_pulse'][:16]!r}")
    return errs


def check_real(v):
    if not DOC.exists():
        print(f"  [SKIP] 原件不在：{DOC.relative_to(ROOT)}")
        return [], True
    recs, dropped, bad = IS.parse_with_audit(IS.docx_paragraphs(DOC), DOC.stem)
    errs = []
    if len(recs) != 36:
        errs.append(f"应有 36 条，实际 {len(recs)}")
    fake = [r["syndrome"] for r in recs if r["syndrome"] in BAD_SYNDROMES]
    if fake:
        errs.append(f"出现假证型：{fake}")
    ch1 = [r for r in recs if r["disease"] in ("心悸", "不寐", "健忘", "胸痹", "癫狂")]
    if len(ch1) != 19:
        errs.append(f"第一章应有 19 个证型，实际 {len(ch1)}")
    total = sum(sum(len(x) for x in r["points"].values()) for r in recs)
    if total != 617:
        errs.append(f"穴位总数应为 617，实际 {total}")
    if bad:
        errs.append(f"穴位逐字回查失败 {len(bad)} 处：{bad[:3]}")
    if not all(r["symptoms"] for r in recs):
        errs.append("有记录没有症状")
    no_treat = [f"{r['disease']}/{r['syndrome']}" for r in recs if not r["treatment"]]
    if no_treat:
        errs.append(f"有记录缺治则：{no_treat}")
    if [d["syndrome"] for d in dropped] != ["虚实辨别", "舌脉辨证", "标本缓急"]:
        errs.append(f"被排除的标题不对：{[d['syndrome'] for d in dropped]}")
    # 落盘与重解析一致（防「改了代码没重跑数据」）
    # treatment 也进签名：解析器补了字段但没重跑数据，必须被抓到。
    if OUT.exists():
        old = [json.loads(l) for l in OUT.open(encoding="utf-8")]
        sig = lambda rs: [(r["disease"], r["syndrome"], r["source"]["para"],
                           r["treatment"],
                           {k: len(x) for k, x in r["points"].items()}) for r in rs]
        if sig(old) != sig(recs):
            errs.append(f"regimens.jsonl 与重解析不一致（落盘 {len(old)} 条 / "
                        f"重解析 {len(recs)} 条；检查是否改了代码没重跑数据）")
    else:
        errs.append("regimens.jsonl 不存在")
    if v:
        print(f"    [真文档] {len(recs)} 条 / 第一章 {len(ch1)} / 穴位 {total} / "
              f"排除 {[d['syndrome'] for d in dropped]}")
    return errs, False


def check_point_names(v):
    """穴位名对术语表只标不改：这里只做「已知错字清单」的快照，防止悄悄变化"""
    known = set()
    for line in TERMS.open(encoding="utf-8"):
        d = json.loads(line)
        if d.get("domain") == "point":
            known.add(d["canonical"])
            known.update(d.get("aliases") or [])
    recs = [json.loads(l) for l in OUT.open(encoding="utf-8")]
    side = re.compile(r"^(?:左右|左|右)(?:、[左右])?")
    unknown = {}
    for r in recs:
        for grp in r["points"].values():
            for tok in grp:
                name = side.sub("", tok)
                if name not in known:
                    unknown[name] = unknown.get(name, 0) + 1
    # C3 后：4 个缺条已补、6 个形近错字已走别名（偏离→偏历，推断级）；
    # 剩余 3 处是「穴」后缀写法（原文如此，不改）。
    expect = {"肝俞穴": 1, "肾俞穴": 1, "太溪穴": 1}
    errs = []
    if unknown != expect:
        errs.append(f"穴位名清单变了（原文错字或术语表有变动）：{unknown}")
    if v:
        print(f"    [穴位] 表内 {len(known)} 名，对不上 {sum(unknown.values())} 处 / "
              f"{sum(sum(len(x) for x in r['points'].values()) for r in recs)} 个 token")
    return errs


def check_chapters(v):
    """C1 分章验收：19/9/8 + 病名不串章。

    注意：第一章原文没有「第一章」标题（直接以「第一节」开始），
    所以 19 条的 chapter 字段实际是 None——None=第一章（v1 遗留，未回填章标），
    不是数据缺陷；第二、三章有章标题，chapter 有值。
    """
    recs = [json.loads(l) for l in OUT.open(encoding="utf-8")]
    errs = []
    groups = (("第一章", CH1), ("第二章", CH2), ("第三章", CH3))
    counts = {name: sum(1 for r in recs if r["disease"] in ds) for name, ds in groups}
    if counts != {"第一章": 19, "第二章": 9, "第三章": 8}:
        errs.append(f"分章计数不对：{counts}")
    for d in set(r["disease"] for r in recs):
        n = sum(1 for _, ds in groups if d in ds)
        if n != 1:
            errs.append(f"病名跨章或未归章：{d}")
    bad_ch1 = [r["record_id"] for r in recs
               if r["disease"] in CH1 and r.get("chapter") is not None]
    if bad_ch1:
        errs.append(f"第一章 chapter 应为 None（原文无章标题）：{bad_ch1}")
    for name, ds in (("第二章", CH2), ("第三章", CH3)):
        bad = [r["record_id"] for r in recs
               if r["disease"] in ds and name not in (r.get("chapter") or "")]
        if bad:
            errs.append(f"{name} chapter 缺失：{bad}")
    if any(r["disease"] == "低血压" for r in recs):
        errs.append("低血压不应有记录（原文只有标题，无正文）")
    if v:
        print("    [分章] 第一章 19（chapter=None，原文无章标题）/ 第二章 9 / 第三章 8；"
              "低血压 0（原文如此）")
    return errs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--verbose", action="store_true")
    a = ap.parse_args()
    results = []
    print("[A 夹具] 11 类格式变体")
    e1 = check_fixture(a.verbose)
    results.append(("夹具", e1))
    print("[B 真文档] 36 条 / 假记录 0 / 穴位可回查")
    e2, skipped = check_real(a.verbose)
    if not skipped:
        results.append(("真文档", e2))
    print("[C 穴位名] 与术语表比对（只标不改）")
    e3 = check_point_names(a.verbose)
    results.append(("穴位名", e3))
    print("[D 分章] 19/9/8 + 病名不串章")
    e4 = check_chapters(a.verbose)
    results.append(("分章", e4))

    bad = [(n, e) for n, e in results if e]
    for n, e in bad:
        for x in e:
            print(f"  [FAIL] {n}: {x}")
    if bad:
        print(f"录入解析门槛未过（{len(bad)} 组失败）")
        return 1
    print(f"录入解析通过：{len(results)} 组检查全过" + ("（真文档 SKIP）" if skipped else ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
