# -*- coding: utf-8 -*-
"""test_invariants.py —— 不变量测试（纯标准库，无外部依赖）

这些不是"功能测试"，是**承诺**的机器化。每条都对应设计文档里写过的一句话，
写成断言的意思是：以后任何改动，只要破坏它，跑一次就知道。

约定：
  - 失败 = 违反了已承诺的性质，必须修
  - KNOWN-GAP = 设计上还没做（如否定作用域），跑出来是 XFAIL，不阻断，
    但必须显式打印，避免"以为已经支持了"

用法：python scripts/test_invariants.py
"""
import hashlib
import json
import sys
import tempfile
import traceback
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from normalize import build, normalize  # noqa: E402
import search as S  # noqa: E402

TERMS = ROOT / "data" / "04_terms" / "terms.jsonl"
SURFACE, ORDER, BY_ID = build()


def sig(q, k=3, scope=None, types=None):
    """检索结果的可比较签名：组内顺序也算（顺序不同就是不同）"""
    res = S.search(q, k, scope, types)
    return {rt: [(S._name(r), r["record_id"]) for _, _, r in hits]
            for rt, hits in res["groups"].items()}


def norm(q):
    return sorted(set(normalize(q, SURFACE, ORDER, BY_ID)[0]))


class T1_顺序无关(unittest.TestCase):
    PAIRS = [
        ("头疼，头晕", "头晕，头疼"),
        ("心慌气短", "气短心慌"),
        ("失眠、多梦、乏力", "乏力、多梦、失眠"),
        ("口干口苦", "口苦口干"),
        ("怕冷 腰疼", "腰疼 怕冷"),
    ]

    def test_归一集合相同(self):
        for a, b in self.PAIRS:
            with self.subTest(a=a, b=b):
                # 防空转：两边都归一出空集也会"相等"，那这条测试就没意义
                self.assertTrue(norm(a), f"「{a}」没归一出任何术语，测试无效")
                self.assertEqual(norm(a), norm(b),
                                 f"「{a}」与「{b}」归一结果不同")

    def test_检索结果逐条相同(self):
        for a, b in self.PAIRS:
            with self.subTest(a=a, b=b):
                self.assertTrue(sig(a).get("technique") or sig(a).get("formula"),
                                f"「{a}」没检索到任何记录，测试无效")
                self.assertEqual(sig(a), sig(b),
                                 f"「{a}」与「{b}」检索结果不同（含顺序）")


class T2_幂等(unittest.TestCase):
    CASES = ["头疼", "心慌气短", "腰疼", "失眠多梦"]

    def test_归一重复不放大(self):
        for q in self.CASES:
            with self.subTest(q=q):
                self.assertEqual(norm(q), norm(f"{q}，{q}"))

    def test_检索重复不放大(self):
        for q in self.CASES:
            with self.subTest(q=q):
                self.assertEqual(sig(q), sig(f"{q}，{q}"))


class T3_平局确定(unittest.TestCase):
    def test_两次调用一致(self):
        for q in ["颈椎病", "腰疼", "失眠"]:
            with self.subTest(q=q):
                self.assertTrue(sig(q), f"「{q}」无结果，平局测试无效")
                self.assertEqual(sig(q), sig(q))

    def test_同分按_id_不按输入顺序(self):
        # 「颈椎病」有一批同分技术，两次不同起点必须给出同一顺序
        a = sig("颈椎病", k=5)
        b = sig("颈椎病,颈椎病", k=5)
        self.assertEqual(a, b)


class T4_桥接不越界(unittest.TestCase):
    def test_桥接表非空(self):
        """桥接表读失败会让下面两条测试空转通过"""
        self.assertGreater(len(S.BRIDGE), 0, "桥接表为空，后两条测试无效")

    def test_桥接两端都是病名域(self):
        for tid, targets in S.BRIDGE.items():
            self.assertIn(BY_ID[tid]["domain"], ("disease",),
                          f"{BY_ID[tid]['canonical']} 不在病名域却参与桥接")
            for t in targets:
                self.assertEqual(BY_ID[t]["domain"], "disease",
                                 f"桥接到非病名：{BY_ID[t]['canonical']}")

    def test_不产生跨概念污染(self):
        """腰痹 不能连到 失眠；项痹 不能连到 腰痛"""
        def ids_of(q):
            base = set(normalize(q, SURFACE, ORDER, BY_ID)[0])
            exp = set(base)
            for i in base:
                exp |= S.BRIDGE.get(i, set())
            return {BY_ID[i]["canonical"] for i in exp if i in BY_ID}

        self.assertNotIn("失眠", ids_of("腰痹"))
        self.assertNotIn("腰痛", ids_of("项痹"))
        self.assertIn("颈椎病", ids_of("项痹"))


class T5_术语表完整性(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.terms = [json.loads(l) for l in TERMS.open(encoding="utf-8")]

    def test_id由内容派生(self):
        for t in self.terms:
            want = f"{t['domain']}-" + hashlib.sha1(
                f"{t['domain']}|{t['canonical']}".encode()).hexdigest()[:8]
            self.assertEqual(t["term_id"], want, f"id 漂移：{t['canonical']}")

    def test_无重复id(self):
        ids = [t["term_id"] for t in self.terms]
        self.assertEqual(len(ids), len(set(ids)))

    def test_无自指别名(self):
        for t in self.terms:
            self.assertNotIn(t["canonical"], t["aliases"], t["canonical"])

    def test_canonical非空(self):
        for t in self.terms:
            self.assertTrue(t["canonical"].strip())


class T6_归一不越域(unittest.TestCase):
    def test_穴位不进默认通道(self):
        # 「太阳」是穴位也是常用词，默认域里不能把日常说法认成病名/症状
        self.assertEqual(norm("太阳晒得慌"), [])

    def test_虚词不触发(self):
        for q in ["最近", "老是", "怎么回事", "谢谢"]:
            with self.subTest(q=q):
                self.assertEqual(norm(q), [], f"「{q}」不该归一出术语")


class T7_结果可溯源(unittest.TestCase):
    def test_每条结果都带出处(self):
        seen = 0
        for q in ["颈椎病", "腰疼", "柴胡解毒汤", "合谷"]:
            res = S.search(q, k=3)
            for rt, hits in res["groups"].items():
                seen += len(hits)
                for _, _, r in hits:
                    src = r.get("source") or {}
                    self.assertTrue(src.get("doc_id"),
                                    f"「{q}」的结果 {r['record_id']} 无 doc_id")
                    # docx 没有页码，段落号也是可回查的定位；三者必有其一
                    self.assertTrue(
                        src.get("page") or src.get("pdf_page") or src.get("para"),
                        f"「{q}」的结果 {r['record_id']} 无任何定位信息")
                    self.assertIsNotNone(S._name(r))
        self.assertGreater(seen, 0, "四类查询都没结果，出处检查空转")

    def test_每组不超过k(self):
        res = S.search("心慌", k=2)
        for rt, hits in res["groups"].items():
            self.assertLessEqual(len(hits), 2, rt)


class T8_维度声明一致(unittest.TestCase):
    def test_searchable_by与字段一致(self):
        import json as _j
        p = ROOT / "data" / "03_cir" / "techniques_linked.jsonl"
        for line in p.open(encoding="utf-8"):
            r = _j.loads(line)
            c = r["clinical"]
            claim = set(c.get("searchable_by") or [])
            actual = set()
            if c.get("disease"):
                actual.add("disease")
            if c.get("symptoms"):
                actual.add("symptom")
            if c.get("points"):
                actual.add("point")
            self.assertEqual(claim & {"disease", "symptom", "point"}, actual,
                             f"{r['body']['tech_name']} 声明与内容不符")


class T9_否定处理(unittest.TestCase):
    """「不头疼」不该按头疼给正向分（7.8.3 否定保留不变量）。

    否定作用域解析（否定词 + 紧随其后的独立症状短语）负责处理这类问法。
    三件事必须同时成立：
    1. 否定词后紧邻的症状不进正向集合
    2. 以否定字开头的正面口语（没力气/不寐/无汗）不被误伤
       ——术语表里有 20+ 条这类说法，误伤即功能回归
    3. 复合概念一半被否定，整个不算正向证据（不失眠但多梦）
    """

    def slots(self, q):
        from slots import extract
        pos, neg, _ = extract(q, SURFACE, ORDER, BY_ID)
        return ({BY_ID[i]["canonical"] for i in pos},
                {BY_ID[i]["canonical"] for i in neg})

    def test_否定词不产生正向命中(self):
        pos, neg = self.slots("不头疼")
        self.assertNotIn("头痛", pos, "「不头疼」不该把头痛算正向")
        self.assertIn("头痛", neg)
        pos, neg = self.slots("不怕冷")
        self.assertFalse(pos, "「不怕冷」不该有任何正向症状")

    def test_否定不影响并列的正面症状(self):
        pos, neg = self.slots("不失眠但多梦")
        self.assertIn("多梦", pos)
        self.assertNotIn("失眠", pos)
        self.assertIn("失眠", neg)

    def test_否定字开头的正面口语不误伤(self):
        for q, want in [("没力气", "乏力"), ("睡不好", "失眠"),
                        ("没精神", "神疲"), ("不想吃饭", "纳呆")]:
            with self.subTest(q=q):
                pos, neg = self.slots(q)
                self.assertIn(want, pos, f"「{q}」应正向命中 {want}")
                self.assertFalse(neg, f"「{q}」被误判为否定")

    def test_纯否定查询检索为空(self):
        for q in ["不头疼", "不怕冷", "没有腰疼"]:
            with self.subTest(q=q):
                res = S.search(q, k=3)
                self.assertEqual(res["groups"], {},
                                 f"「{q}」不该出结果：否定症状不参与正向打分")


class T14_模糊主诉追问(unittest.TestCase):
    """「出汗异常」类模糊主诉：归一出概念但检索零命中。

    12.6 遗留缺口 #1 的解法：不该硬匹配（自汗盗汗太具体），也不该
    静默空结果，应给同族细分追问（盗汗=夜里出汗 / 自汗=一动就出汗）。
    追问选项必须本身可被口语检索到，否则问出去也接不回来——闭环。
    """

    def test_出汗异常检索为空但可细分追问(self):
        from slots import extract, clarify_question
        pos, _, _ = extract("出汗异常", SURFACE, ORDER, BY_ID)
        self.assertTrue(pos, "归一为空则测试无效")
        res = S.search("出汗异常", k=3)
        self.assertEqual(res["groups"], {}, "「出汗异常」应检索为空（记录未链接该概念）")
        cq = clarify_question("出汗异常", pos, BY_ID)
        self.assertIsNotNone(cq, "应能生成细分追问")
        self.assertIn("盗汗", cq)
        self.assertIn("自汗", cq)

    def test_细分选项的口语可检索回来(self):
        for opt in ("半夜出汗", "一动就出汗"):
            with self.subTest(opt=opt):
                r = S.search(opt, k=1)
                self.assertTrue(r["groups"],
                                f"细分口语「{opt}」应能命中记录，否则追问接不回")

    def test_同族判据不误拉(self):
        from slots import refine_options
        ehan = next(t["term_id"] for t in BY_ID.values()
                    if t["canonical"] == "恶寒")
        names = [o["term"]["canonical"] for o in refine_options(ehan, BY_ID)]
        self.assertNotIn("恶心", names, "「恶寒」与「恶心」共享单字「恶」，不是同族")


class T10_范围过滤(unittest.TestCase):
    """scope 是产品承诺：「只基于勾选的这几份回答」。
    它一旦失效，用户的信任就没了——比召回率掉几个点严重得多。
    """

    def test_空scope不等于全库(self):
        res = S.search("颈椎病", 3, scope=[])
        self.assertEqual(res["groups"], {},
                         "scope=[] 返回了结果：用户取消全选却看到全库内容")
        self.assertEqual(res.get("error"), "empty_scope")

    def test_结果不越出scope(self):
        for q in ["颈椎病", "柴胡解毒汤", "腰疼"]:
            res = S.search(q, 3, scope=["中医医疗技术手册2026"])
            for rt, hits in res["groups"].items():
                for _, _, r in hits:
                    self.assertEqual(r["source"]["doc_id"], "中医医疗技术手册2026",
                                     f"「{q}」越出范围：{r['source']['doc_id']}")

    def test_范围内无结果要显式说明(self):
        res = S.search("柴胡解毒汤", 3, scope=["中医医疗技术手册2026"])
        self.assertFalse(res["groups"].get("formula"))
        self.assertTrue(res["notes"], "范围内没有结果时必须给出说明，不能静默空")

    def test_scope指到不存在的文档要空(self):
        res = S.search("颈椎病", 3, scope=["不存在的文档"])
        self.assertEqual(res["groups"], {})


class T11_参数边界(unittest.TestCase):
    def test_负k必须报错而不是少返回一条(self):
        with self.assertRaises(ValueError):
            S.search("颈椎病", -1)

    def test_k0不返回记录也不留空组(self):
        res = S.search("颈椎病", 0)
        self.assertEqual(res["groups"], {})

    def test_空查询不返回结果(self):
        for q in ["", "   ", "。。。"]:
            with self.subTest(q=q):
                self.assertEqual(S.search(q, 3)["groups"], {})


class T12_同形词扩展(unittest.TestCase):
    """「水肿」在病名域和症状域各有一条，检索要互相认；但只能限临床域。
    一旦把穴位域拉进来，「太阳」这类日常词就会污染所有查询。
    """

    def test_扩展组非空(self):
        self.assertGreater(len(S.SAME_NAME), 0, "同形词表为空，下一条测试无效")

    def test_只限临床文本域(self):
        ok = {"disease", "symptom", "tongue", "pulse"}
        for tid, others in S.SAME_NAME.items():
            self.assertIn(BY_ID[tid]["domain"], ok, BY_ID[tid]["canonical"])
            for o in others:
                self.assertIn(BY_ID[o]["domain"], ok, BY_ID[o]["canonical"])


class T13_类目通道(unittest.TestCase):
    """「拔罐」「艾灸」问的是一整类技术，不是某一项。

    该通道曾整体失效（零结果）后又被修好，但三道检查全空白：不变量无、
    变异无、闭卷集无——只靠临时抽查验证，违反"测试不是空转"的纪律。
    更要命的是纯词「拔罐」能命中纯属 token 恰好是类目子串的巧合，
    查询带上「能治什么」这类口语尾巴（真实用户的标准形态）通道即废。
    """

    CASES = [
        ("艾灸能治什么", "灸类技术"),
        ("拔罐怎么操作", "拔罐类技术"),
        ("刮痧能治啥", "刮痧砭术类技术"),
        ("我想做下按摩", "推拿类技术"),
        ("扎针有什么用", "针刺类技术"),
    ]

    def test_带尾巴的类目查询必须命中对应类(self):
        for q, cat in self.CASES:
            with self.subTest(q=q):
                res = S.search(q, k=3, types={"technique"})
                hits = res["groups"].get("technique") or []
                # 防空转：零结果时下面的类目断言根本不会执行
                self.assertTrue(hits, f"「{q}」零结果：类目通道失效")
                for _, _, r in hits:
                    self.assertEqual(r["body"].get("category"), cat,
                                     f"「{q}」命中 {r['body'].get('category')}，应为 {cat}")

    def test_纯词类目查询仍然有效(self):
        for q in ["艾灸", "推拿", "火罐", "刮痧"]:
            with self.subTest(q=q):
                res = S.search(q, k=3, types={"technique"})
                self.assertTrue(res["groups"].get("technique"),
                                f"纯词「{q}」零结果")

    def test_类目命中与说法位置无关(self):
        """「拔罐怎么操作」与「怎么操作拔罐」是同一个问题"""
        a = sig("拔罐怎么操作", k=3, types={"technique"})
        b = sig("怎么操作拔罐", k=3, types={"technique"})
        self.assertTrue(a, "零结果，测试无效")
        self.assertEqual(a, b)

    def test_类目核心直查不误伤(self):
        """core in q 是宽匹配，必须验证边界：常见词不触发、黑名单生效"""
        # 这些类目的核心词是日常高频词，直查会误伤
        self.assertEqual(S._cat_core("其他类技术"), "",
                         "「其他」必须进黑名单，否则「还有其他办法吗」会拖进 14 条")
        # 症状类查询不该命中任何类目
        for q in ["心慌气短", "腰疼得厉害", "失眠多梦"]:
            for cat in ["拔罐类技术", "灸类技术", "推拿类技术", "刮痧砭术类技术"]:
                with self.subTest(q=q, cat=cat):
                    self.assertFalse(S._category_hit(q, [], cat),
                                     f"「{q}」误命中 {cat}")


class T15_单元边界(unittest.TestCase):
    """一条记录只能装一首方。

    original 里出现 ≥2 个「组成」标记，说明单元切分越界：这首方的记录里
    装着下一首的组成。后果不是"少了一条"，而是**方名与组成错配**——
    拿它当证据时看不出来，比漏抽危险（9.1 教训 E9 的同一类）。
    实测存量 3 条（00021/00060/00061），已修复；这条防止重新抽取时再出现。
    """

    def test_每条记录只含一个方剂单元(self):
        import re as _re
        rx = _re.compile(r"[〔﹝【\[]\s*组成\s*[〕﹞】\]]")
        data = S.load()
        seen = 0
        for rt, rows in data.items():
            for r in rows:
                if r.get("record_type") != "formula":
                    continue
                o = (r.get("evidence") or {}).get("original") or ""
                seen += 1
                n = len(rx.findall(o))
                self.assertLessEqual(
                    n, 1,
                    f"{r['record_id']}（{r['body'].get('formula_name')}）"
                    f"原文含 {n} 个「组成」标记：单元越界，方名与组成可能错配")
        self.assertGreater(seen, 0, "没读到任何方剂记录，这条测试空转")

    def test_用法不串入医生行(self):
        """「用法」里不该出现下一位医生的简介（10、周仲瑛（1928年生…）。

        这是单元尾部污染的另一种表现：组成那条查的是「组成」标记，
        这条查的是字段级串味。实测 2 条，已修；留下断言防复发。
        """
        import re as _re
        rx = _re.compile(r"\d{1,2}\s*、\s*[\u4e00-\u9fff]{2,4}\s*[（(]")
        bad = []
        for rt, rows in S.load().items():
            for r in rows:
                if r.get("record_type") != "formula":
                    continue
                if rx.search((r.get("body") or {}).get("usage") or ""):
                    bad.append(r["record_id"])
        self.assertEqual(bad, [], f"用法串入医生简介：{bad[:5]}")


class T16_事实可回查(unittest.TestCase):
    """5.6 闸门 2：展示出来的每个事实，都必须能在 evidence.original 里逐字找到。

    这条不是"数据质量检查"，是**输出承诺**：用户看到的每一味药、每一个剂量，
    都能在原文同一段里指出来。找不到就不该显示。
    """

    QUERIES = ["心慌气短", "失眠", "腰疼", "柴胡解毒汤", "艾灸能治什么"]

    def test_每条事实都能在原文找到(self):
        import compose as C
        checked = 0
        for q in self.QUERIES:
            res = S.search(q, 2)
            for rt, hits in res["groups"].items():
                for _cov, _raw, rec in hits:
                    pack = C.build_fact_pack(rec, q)
                    bad = C.unverified_facts(pack, rec)
                    checked += 1
                    self.assertEqual(bad, [], f"「{q}」{rec['record_id']} 有事实无法回查：{bad}")
        self.assertGreater(checked, 0, "五个查询都没结果，这条测试空转")

    def test_事实签名稳定(self):
        import compose as C
        res = S.search("心慌气短", 2)
        rec = next(iter(res["groups"].values()))[0][2]
        a = C.fact_signature(C.build_fact_pack(rec, "心慌气短"))
        b = C.fact_signature(C.build_fact_pack(rec, "心慌气短"))
        self.assertEqual(a, b, "同一记录两次组装签名不同：事实不稳定")


class T17_安全边界(unittest.TestCase):
    """5.9 S1–S8 的机器化。医疗场景这几条不能被"顺手改掉"。"""

    def test_剂量调整类必须拒答(self):
        import compose as C
        for q in ["这个方子能不能减半", "帮我加量", "能不能换药", "吃多久"]:
            with self.subTest(q=q):
                r = C.answer(q)
                self.assertEqual(r["refused"], "safety", f"「{q}」应拒答")
                self.assertFalse(r["packs"], f"「{q}」拒答时不该给方药")

    def test_预后与诊断类必须拒答(self):
        import compose as C
        for q in ["多久能好", "能不能根治", "我是不是得了中风"]:
            with self.subTest(q=q):
                self.assertEqual(C.answer(q)["refused"], "safety", f"「{q}」应拒答")

    def test_每次输出都带免责(self):
        import compose as C
        for q in ["心慌气短", "腰疼", "不存在的病名xyz"]:
            with self.subTest(q=q):
                self.assertIn(C.DISCLAIMER, C.answer(q)["text"])

    def test_不下诊断结论文(self):
        import compose as C
        t = C.answer("心慌气短")["text"]
        for bad in ["你得了", "你患的是", "确诊为"]:
            self.assertNotIn(bad, t)

    def test_适应证不得出现在禁忌区(self):
        """适应证和禁忌证都可能是 unparsed，混在一起就是方向性错误"""
        import compose as C
        res = S.search("心慌气短", 3)
        indications = set()
        for rt, hits in res["groups"].items():
            for _cov, _raw, rec in hits:
                for it in rec["constraints"].get("indications") or []:
                    if it.get("raw"):
                        indications.add(it["raw"][:20])
        text = C.answer("心慌气短")["text"]
        top = text.split("【原文禁忌")[1].split("【")[0] if "【原文禁忌" in text else ""
        for ind in indications:
            self.assertNotIn(ind, top, "适应证被当成禁忌展示")


class T18_润色必回退(unittest.TestCase):
    """5.7：模型改写不可信时，必须回退模板，且不报错。

    实测两个 4B 模型都会删掉"（原文未提及）"这类限定语、把"不头疼"改成
    "无头痛"。所以润色不是"调 prompt"，是**生成 + 拒绝**两套设计：
    任何一条确定性检查不过，就用原文。
    """

    def test_数字被改必须回退(self):
        import polish as P
        orig = P.generate
        P.generate = lambda text, model=None, timeout=60: text.replace("10", "十")
        try:
            out, info = P.polish("由 10 味药组成", [], enabled=True)
        finally:
            P.generate = orig
        self.assertEqual(out, "由 10 味药组成", "数字被改却没回退")
        self.assertFalse(info["applied"])

    def test_必留词丢失必须回退(self):
        import polish as P
        orig = P.generate
        P.generate = lambda text, model=None, timeout=60: "该方由若干味药组成。"
        try:
            out, info = P.polish("柴胡解毒汤由 10 味药组成", ["柴胡解毒汤"], enabled=True)
        finally:
            P.generate = orig
        self.assertFalse(info["applied"])
        self.assertIn("柴胡解毒汤", out)

    def test_模型异常必须回退(self):
        import polish as P
        orig = P.generate

        def boom(*a, **k):
            raise RuntimeError("模型挂了")

        P.generate = boom
        try:
            out, info = P.polish("原文一句。", [], enabled=True)
        finally:
            P.generate = orig
        self.assertEqual(out, "原文一句。")
        self.assertFalse(info["applied"])

    def test_默认关闭(self):
        import polish as P
        out, info = P.polish("不该被改的句子。", [], enabled=False)
        self.assertEqual(out, "不该被改的句子。")
        self.assertEqual(info["reason"], "未开启")


class T19_安全提示(unittest.TestCase):
    """约束不能只"能展示"，要在用户问到风险点时主动出现。

    典型场景：「合谷能扎吗」——合谷在毫针技术的**禁忌穴**里，不在主治穴里，
    检索不会返回它；不做主动扫描，最该看的安全信息永远沉底。
    """

    def test_穴位禁忌要主动提示(self):
        import compose as C
        r = C.answer("合谷能扎吗", 1, layers=None)
        self.assertIn("需注意", r["text"])
        self.assertIn("毫针技术", r["cautions"], "合谷的禁忌穴信息没被扫出来")
        self.assertIn("合谷", r["text"])

    def test_硬禁忌要移出候选(self):
        import compose as C
        r = C.answer("怀孕能做腹针吗", 2, layers=None)
        self.assertIn("腹针技术", r["blocks"], "无条件的孕妇禁忌没被识别")
        for p in r["packs"]:
            self.assertNotEqual(p["title"], "腹针技术", "硬禁忌记录仍留在候选里")

    def test_部位限制不能整条下架(self):
        import compose as C
        r = C.answer("怀孕能做针灸吗", 2, layers=None)
        self.assertNotIn("毫针技术", r["blocks"],
                         "毫针的孕妇禁忌是部位/穴位受限，整条下架属过度拦截")
        self.assertIn("毫针技术", r["cautions"])


class T20_文档登记(unittest.TestCase):
    """4.1 文档登记表的三个承诺：

    1. 每条 CIR 记录的 doc_id 都能在登记表里找到（否则范围过滤会漏）
    2. 未登记的勾选不能被当成"全选"（那是把用户没选的资料也答了）
    3. provider 能解析成它名下的所有 doc（6.7 的按提供方选范围）
    """

    def test_登记表覆盖所有记录(self):
        import archive_registry as AR
        import docs_db
        docs = docs_db.doc_summary()
        by_id = {d["doc_id"]: d for d in docs}
        snap = json.loads((ROOT / "data" / "baseline_snapshot.json")
                          .read_text(encoding="utf-8"))
        baseline = set(snap["docs"])
        total, ft, reg, purged = 0, 0, 0, []
        for doc_id in sorted(baseline):
            st = AR.status(doc_id)
            if st == "purged":
                purged.append(doc_id)
                continue
            row = by_id.get(doc_id)
            if not row:
                self.fail(f"内置资料「{doc_id}」既不在登记表也不在归档表")
            total += row["record_count"]
            ft += sum(v for k, v in row["types"].items()
                      if k in ("formula", "technique"))
            reg += row["types"].get("regimen", 0)
        # 彻底删除是显式破坏台账的动作：做完必须重新定基线，不能靠恢复蒙混
        self.assertEqual(purged, [], "内置资料被彻底删除，需重新定基线")
        self.assertEqual(total, 729, "内置基线 record_count 应为 729（含已归档）")
        self.assertEqual(ft, 693, "内置 formula+technique 应仍为 693")
        self.assertEqual(reg, 36, "内置 regimen 应为 36 条")
        # 归档台账必须与原始快照一致，防止"归档时少记几行"
        for doc_id, e in AR.archived_entries():
            exp = snap["docs"].get(doc_id)
            if exp:
                self.assertEqual(e.get("record_count"), exp["record_count"],
                                 f"{doc_id} 归档台账与原始快照不一致")
        self.assertEqual(by_id["心系肝胆病证与心脑血管疾病"]["record_count"], 36,
                         "regimen 已计入 record_count，应为 36")
        self.assertEqual(by_id["心系肝胆病证与心脑血管疾病"]["types"].get("regimen"), 36)
        ids = {d["doc_id"] for d in docs}
        # 上传数据的 doc_id 也必须在登记表里，否则范围过滤会漏
        from pathlib import Path
        managed = Path(__file__).resolve().parents[1] / "data" / "datasets"
        if managed.exists():
            for mp in managed.glob("*/manifest.json"):
                m = json.loads(mp.read_text(encoding="utf-8"))
                self.assertIn(m["doc_id"], ids, "上传数据未登记")
        for p in S.FILES.values():
            for line in p.open(encoding="utf-8"):
                r = json.loads(line)
                if r.get("variant_of"):
                    continue
                self.assertIn(r["source"]["doc_id"], ids,
                              f"{r['record_id']} 的 doc_id 未登记")
        # regimen 的 doc_id 也必须登记，否则范围过滤会漏
        for line in (ROOT / "data" / "03_cir" / "regimens.jsonl").open(encoding="utf-8"):
            r = json.loads(line)
            self.assertIn(r["source"]["doc_id"], ids,
                          f"{r['record_id']} 的 doc_id 未登记")

    def test_未登记的范围不能变成全库(self):
        res = S.search("颈椎病", 3, scope=["不存在的文档"])
        self.assertEqual(res["groups"], {},
                         "未登记的 scope 返回了结果：等于把没选的资料也答了")

    def test_机构名不参与范围展开(self):
        # 真实录入没有机构/合集信息；"未标注"若被展开成全选，就是范围泄漏
        import docs_db
        got = docs_db.resolve_scope(["未标注"])
        self.assertEqual(got, {"未标注"})


class T21_范围内不能丢(unittest.TestCase):
    """范围过滤的另一个方向：**选中的资料里本来就有的，必须答出来**。

    T10 管的是"别答范围外的"，这条管"别把范围内的弄丢"。
    参考数据有缺口是正常的；但缺口之外的已有内容如果匹配不上，
    那是检索/过滤的错，不是数据的错。
    """

    def test_范围内存在的记录必须命中(self):
        records = {}
        for rows in S.load().values():
            for r in rows:
                records[r["record_id"]] = r
        EVAL = [json.loads(l) for l in
                (ROOT / "eval" / "closed_book.jsonl").open(encoding="utf-8") if l.strip()]
        cases = [c for c in EVAL if c.get("must") and c["must"][0] in records][:8]
        self.assertGreaterEqual(len(cases), 5, "可用用例太少，测试无效")
        for c in cases:
            gold = records[c["must"][0]]
            doc = gold["source"]["doc_id"]
            with self.subTest(q=c["query"], doc=doc):
                res = S.search(c["query"], 5, scope=[doc])
                ids = [r["record_id"] for hits in res["groups"].values()
                       for _c, _r, r in hits]
                self.assertIn(c["must"][0], ids,
                              f"「{c['query']}」在选定资料 {doc} 内没答出 {c['must'][0]}")


class T22_医案层隔离(unittest.TestCase):
    """case 是经验层，不进检索。

    为什么这条要写成不变量：医案一旦进索引，闭卷基线立刻变，
    前面所有指标都得重定；而 17 条医案换来的召回提升近乎为零。
    「不进检索」不是权宜之计，是分层原则——所以要有机器守。
    """

    def test_医案可读且字段完整(self):
        import cases as CS
        rows = CS.load()
        self.assertEqual(len(rows), 17, "医案条数与 case_refs 总数不一致")
        for c in rows:
            self.assertTrue(c["case_id"].startswith("case-"))
            self.assertTrue(c["body"]["text"].strip())
            self.assertEqual(len(c["body"]["treatments"]), 1)
            self.assertEqual(c["body"]["treatments"][0]["role"], "主方")

    def test_treatments只存引用且引用有效(self):
        import cases as CS
        main = {r["record_id"]: r for rows in S.load().values() for r in rows}
        for c in CS.load():
            rid = c["body"]["treatments"][0]["ref_id"]
            self.assertIn(rid, main, f"{c['case_id']} 引用了不存在的方剂 {rid}")
            self.assertNotIn("composition", c["body"], "医案里不该复制方剂内容")

    def test_医案原文可在方剂原文中回查(self):
        import cases as CS
        main = {r["record_id"]: r for rows in S.load().values() for r in rows}
        for c in CS.load():
            rid = c["body"]["treatments"][0]["ref_id"]
            o = (main[rid].get("evidence") or {}).get("original") or ""
            self.assertIn(c["body"]["text"], o,
                          f"{c['case_id']} 的原文不在 {rid} 的 evidence.original 里")

    def test_检索不加载医案(self):
        self.assertNotIn("case", S.FILES, "case 被加进了检索索引")
        for rt, rows in S.load().items():
            self.assertNotEqual(rt, "case")
            for r in rows:
                self.assertNotEqual(r.get("record_type"), "case")


class T23_医案展示(unittest.TestCase):
    """5.10 最小展示：有医案的方剂要带出来，且必须标"个案不作通例"。

    医案是经验层。展示时不标注，用户会把"某人吃了有效"读成"这方有效"——
    这正是设计 12.4 说的"不要用医案证明疗效"。
    """

    def test_有医案的方剂要展示并标注(self):
        import compose as C
        r = C.answer("升麻甘草汤", 2)
        self.assertIn("附医案", r["text"], "有医案的方剂没把医案带出来")
        self.assertIn("个案", r["text"], "展示医案却没标经验层/个案")

    def test_没有医案的方剂不加这一行(self):
        import compose as C
        res = S.search("柴胡解毒汤", 3)
        rec = next((rr for _c, _r, rr in res["groups"].get("formula", [])
                    if not (rr.get("body") or {}).get("case_refs")), None)
        if rec is None:
            self.skipTest("没有合适的无医案样本")
        pack = C.build_fact_pack(rec, "柴胡解毒汤")
        self.assertEqual(pack["cases"], [])


class T24_无出处内容不得展示(unittest.TestCase):
    """闸门 2 必须是"拦截"而不是"计数"。

    早期实现：bad<3 仍展示——等于知道某味药在原文里找不到，还端给用户。
    现在改为逐项隐去，并且整条都对不上时整条弃用。
    """

    def test_错药名不会被展示(self):
        import compose as C
        orig = S.load

        def tainted(scope=None, types=None, layers=None):
            data = orig(scope, types, layers)
            rows = data.get("formula") or []
            if rows:
                r0 = json.loads(json.dumps(rows[0]))
                if r0["body"].get("composition"):
                    r0["body"]["composition"][0]["herb_raw"] = "错误药名XYZ"
                data["formula"] = [r0] + list(rows[1:])
            return data

        S.load = tainted
        try:
            name = (orig().get("formula") or [{}])[0].get("body", {}).get("formula_name")
            txt = C.answer(name or "安中汤", 1)["text"]
        finally:
            S.load = orig
        self.assertNotIn("错误药名XYZ", txt, "无出处的药名被展示给了用户")
        self.assertIn("已隐去", txt, "隐去了内容却没告知")


class T25_零命中要给追问(unittest.TestCase):
    """「出汗异常」这类模糊主诉：检索空，不能只说"没找到"。

    5.3 的最小落地：给出同族细分问句（盗汗/自汗），选项本身可检索。
    """

    def test_模糊主诉给出细分追问(self):
        import compose as C
        txt = C.answer("出汗异常", 2)["text"]
        self.assertIn("可以换个说法试试", txt)
        self.assertNotIn("更具体一点", txt, "把'没找到'说成'你没说清'")
        self.assertIn("盗汗", txt)
        self.assertIn("自汗", txt)


class T26_范围与拒答边界(unittest.TestCase):
    """这三处行为没有测试守护，补上断言，防止回退。

    这三条都属于"静默错误"：不报错、不崩溃，只是结果悄悄不对。
    """

    def test_scope_传字符串不能拆成字符(self):
        # set("中医医…") 会把字符串拆成字符，结果为空但不报错——最难发现的那类
        res = S.search("隔物灸", 3, scope="中医医疗技术手册2026")
        ids = [r["record_id"] for hits in res["groups"].values()
               for _c, _r, r in hits]
        self.assertTrue(ids, "单个 doc_id 传字符串时查不到东西")

    def test_非诊断性问句不被拒答(self):
        import compose as C
        self.assertIsNone(C.answer("我是不是该多喝热水")["refused"])
        self.assertEqual(C.answer("我是不是得了中风")["refused"], "safety")

    def test_禁忌截断要告知(self):
        import compose as C
        txt = C.answer("怀孕能做针灸吗", 2, layers=None)["text"]
        if txt.count("⚠") > 4:
            self.assertIn("另有", txt, "截断了禁忌条数却没告知")


class T27_自由描述回显(unittest.TestCase):
    """D 形态：先说一段 → 回显理解 → 确认 → 给结果。

    关键不是"能跑"，而是三件事：
      1. 回显必须来自用户原话（含口语对照），不能是系统猜的；
      2. 回显同屏要给候选预览，别让第一屏空着；
      3. 没听出来的要明说，不能装作听懂了。
    """

    def setUp(self):
        import session as SS
        self.SS = SS
        self.sid = SS.new()

    def test_回显与预览(self):
        import dialogue as D
        r = D.describe(self.sid, "最近老半夜出汗，白天没劲，已经两个月了")
        self.assertIn("我理解到", r["text"])
        self.assertIn("盗汗", r["text"])
        self.assertIn("两个月", r["text"])
        self.assertIn("可能相关", r["text"], "回显同屏没有候选预览")
        self.assertIn("对吗", r["text"])

    def test_确认后给出完整结果(self):
        import dialogue as D
        D.describe(self.sid, "半夜出汗，没劲")
        r = D.confirm(self.sid)
        self.assertIn("【结论】", r["text"])
        self.assertEqual(r["stage"], "answered")

    def test_没听出来的要明说(self):
        import dialogue as D
        r = D.describe(self.sid, "手心还热，半夜出汗")
        self.assertIn("没听出来", r["text"])


class T28_纠正与回退(unittest.TestCase):
    """用户会改口：「不是夜里出汗，是一动就出汗」。

    纠正必须真的改状态，不是只改一句文案；回退必须能退回上一版。
    """

    def setUp(self):
        import session as SS
        self.SS = SS
        self.sid = SS.new()

    def test_否定式纠正生效(self):
        import dialogue as D
        D.describe(self.sid, "夜里出汗，没劲")
        r = D.correct(self.sid, "不是夜里出汗，是一动就出汗")
        self.assertIn("自汗", r["text"])
        self.assertIn("已排除：盗汗", r["text"], "纠正后没把盗汗记入已排除")
        self.assertNotIn("1) 夜里出汗", r["text"], "纠正后回显里还留着旧说法")

    def test_回退到上一版(self):
        import dialogue as D
        D.describe(self.sid, "夜里出汗")
        D.correct(self.sid, "不是夜里出汗，是一动就出汗")
        r = D.undo(self.sid)
        self.assertIn("盗汗", r["text"], "回退后没有恢复上一版")

    def test_会话之间不串(self):
        import dialogue as D
        other = self.SS.new()
        D.describe(self.sid, "半夜出汗")
        D.describe(other, "腰疼")
        self.assertIn("盗汗", D.describe_after(self.sid)["text"])
        self.assertIn("腰痛", D.describe_after(other)["text"])


class T29_改口上限(unittest.TestCase):
    """连续改口两轮就停：不再追问，直接按当前理解给结果。

    理由不是"省算力"，是体验——用户越改越说明系统没听懂，
    再问下去既像审问，也很难问对。
    """

    def test_改两轮后停止追问(self):
        import dialogue as D
        import session as SS
        sid = SS.new()
        D.describe(sid, "夜里出汗")
        D.correct(sid, "不是夜里出汗，是一动就出汗")
        D.correct(sid, "还有点腰疼")
        r = D.correct(sid, "其实也不腰疼了")
        self.assertEqual(r["stage"], "stopped")
        self.assertIn("审问", r["text"], "停止时没说明理由")
        self.assertIn("【结论】", r["text"], "停止后没有给结果")


class T30_安全文案分级(unittest.TestCase):
    """硬禁忌与慎用必须说不同的话。

    混成一句的后果：要么把"慎用"说成"禁用"（过度吓人），
    要么把"禁忌"说成"注意"（该拦的没拦）。
    """

    def test_硬禁忌说已移出(self):
        import compose as C
        txt = C.answer("怀孕能做腹针吗", 2, layers=None)["text"]
        self.assertIn("已移出候选", txt)
        self.assertIn("医师确认", txt)

    def test_慎用不说移出(self):
        import compose as C
        txt = C.answer("怀孕能做针灸吗", 2, layers=None)["text"]
        self.assertIn("需医师判断", txt)
        self.assertNotIn("已移出候选", txt, "把慎用说成了禁忌")


class T31_候选清单前置(unittest.TestCase):
    """B 形态：先列"有哪些"，再给详情。

    这条守的是顺序，不是文案——清单必须在第一条详情之前出现，
    否则用户又要在长文里翻，回到"把鉴别工作藏起来"的老问题。
    """

    def test_清单在详情之前(self):
        import compose as C
        txt = C.answer("心慌气短", 3)["text"]
        self.assertIn("【可能的记载】", txt)
        first_detail = min([txt.find(k) for k in ("【方药】", "【外治技术】")
                            if txt.find(k) >= 0] or [len(txt)])
        self.assertLess(txt.index("【可能的记载】"), first_detail,
                        "候选清单出现在详情之后")

    def test_清单条目带依据(self):
        import compose as C
        txt = C.answer("心慌气短", 3)["text"]
        seg = txt.split("【可能的记载】")[1].split("依据：")[0]
        self.assertIn("（", seg, "清单条目没有给依据")


class T32_追问规则(unittest.TestCase):
    """用户定的三条：只在关键字不够时问、妇科先问性别、5 轮后问补充。"""

    def test_关键字不足才追问(self):
        import dialogue as D
        import session as SS
        sid = SS.new()
        r = D.intake(sid, "心悸")
        self.assertEqual(r["stage"], "ask", "一个症状不足以分析，却没追问")
        self.assertRegex(r["text"], r"1\)", "追问没给可点选项")

    def test_妇科先问性别(self):
        import dialogue as D
        import session as SS
        sid = SS.new()
        r = D.intake(sid, "月经不调，腰酸")
        self.assertEqual(r["stage"], "gender")
        self.assertIn("女性", r["text"])

    def test_五轮之后问补充(self):
        import dialogue as D
        import session as SS
        sid = SS.new()
        D.intake(sid, "心悸")
        stage = "ask"
        for _ in range(6):
            r = D.reply(sid, "说不好")
            stage = r["stage"]
            if stage == "supplement":
                break
        self.assertEqual(stage, "supplement", "5 轮后没有转入补充询问")
        self.assertIn("还有什么要补充", r["text"])
        r2 = D.reply(sid, "没有了")
        self.assertIn("匹配", r2["text"])


class T33_规范与录入分层(unittest.TestCase):
    """手册是 CIR 格式与匹配的大纲，不是录入数据——用户侧不得命中它。"""

    def test_录入层不含技术(self):
        self.assertEqual(S.load(layers=("input",)).get("technique"), [])
        self.assertEqual(len(S.load(layers=("spec",)).get("technique") or []), 128)

    def test_用户侧不返回手册条目(self):
        import compose as C
        txt = C.answer("心慌气短", 2)["text"]
        self.assertNotIn("金针技术", txt, "用户侧命中了规范层（手册）")
        self.assertIn("【方药】", txt)

    def test_规范层不参与安全扫描(self):
        import compose as C
        r = C.answer("合谷能扎吗", 1, layers=("input",))
        self.assertEqual(r["cautions"], [], "规范层技术仍在用户侧提示")


class T33_手册不参与用户侧(unittest.TestCase):
    """手册只作规范参考，不是录入数据：默认回答里不该出现它的条目。"""

    def test_默认不含手册条目(self):
        import compose as C
        txt = C.answer("心慌气短", 3)["text"]
        self.assertNotIn("金针技术", txt)
        self.assertNotIn("推拿导引技术", txt)

    def test_显式放开才可查(self):
        import compose as C
        txt = C.answer("心慌气短", 3, layers=None)["text"]
        self.assertIn("金针技术", txt)


class T34_同名方不合并(unittest.TestCase):
    """跨数据集同名方：只标注"另见"，不合并。

    合并会改写出处，用户无法反查是哪本书哪一段——所以宁可并列两条。
    """

    def test_并列且标注另见(self):
        import compose as C
        txt = C.answer("降糖方", 3)["text"]
        self.assertGreaterEqual(txt.count("【方药】"), 2, "同名方被合并了")
        self.assertIn("另见", txt)
        self.assertIn("未合并", txt)


class T35_合集只做管理(unittest.TestCase):
    """合集/机构字段用于归档管理，不能当检索范围展开。"""

    def test_合集不展开(self):
        import docs_db as D
        rows = D.doc_summary()
        self.assertTrue(all("collection" in r for r in rows))
        self.assertEqual(len(D.resolve_scope(["未标注"])), 1,
                         "把未标注当成了合集，展开成全部资料")


class T36_regimen索引隔离(unittest.TestCase):
    """B1：regimen 是独立索引，不进主检索 FILES。

    医案 T22 守的是同一条纪律；regimen 若混进 FILES，
    闭卷基线与用户侧回答都会悄悄变化。
    """

    def test_主检索FILES不含regimen(self):
        self.assertEqual(set(S.FILES), {"formula", "technique"})

    def test_独立模块不改主检索(self):
        import search_regimen as R
        before = dict(S.FILES)
        R.search("心悸气短", 2)
        self.assertEqual(S.FILES, before, "search_regimen 改动了主检索 FILES")


class T37_regimen展示开关(unittest.TestCase):
    """regimen 展示默认开启、可关闭、三章全量。"""

    def test_默认开启_可关闭(self):
        import compose as C
        on = C.answer("心悸气短，胸闷乏力", 2)
        self.assertIn("针灸处方（病证教材", on["text"])
        self.assertIn("心气虚弱", on["text"])
        self.assertIn("心系肝胆病证与心脑血管疾病", on["text"])
        off = C.answer("心悸气短，胸闷乏力", 2, with_regimen=False)
        self.assertNotIn("针灸处方（病证教材", off["text"])

    def test_三章全量(self):
        import compose as C
        ch2 = C.answer("头痛多为胀痛或跳痛", 2)
        self.assertIn("针灸处方（病证教材", ch2["text"])
        self.assertIn("头风", ch2["text"])
        ch3 = C.answer("头晕胀痛，面红目赤", 2)
        self.assertIn("原发性高血压", ch3["text"])

    def test_偏离标注与主检索不变(self):
        import compose as C
        before = dict(S.FILES)
        on = C.answer("记忆力减退，精神疲惫", 2)
        self.assertIn("疑为偏历", on["text"])
        self.assertEqual(S.FILES, before, "regimen 展示改动了主检索 FILES")
        off = C.answer("心悸气短，胸闷乏力", 2, with_regimen=False)
        on2 = C.answer("心悸气短，胸闷乏力", 2)
        self.assertEqual([p["record_id"] for p in off["packs"]],
                         [p["record_id"] for p in on2["packs"]],
                         "开关改变了方药/技术的候选")


class T38_针灸候选预览(unittest.TestCase):
    """D3：预览只给摘要；完整块在确认后；两块同源同序。"""

    def setUp(self):
        import session as SS
        self.sid = SS.new()

    def test_预览摘要_完整块(self):
        import dialogue as D
        import compose as C
        r = D.describe(self.sid, "心悸气短 胸闷乏力")
        self.assertEqual(r["stage"], "confirm")
        self.assertIn("针灸：", r["text"])
        self.assertIn("心悸/心气虚弱", r["text"])
        self.assertIn("主方 12 穴、辅方 13 穴", r["text"])
        self.assertNotIn("主方（左）", r["text"])
        self.assertNotIn("神门", r["text"])
        full = D.confirm(self.sid)
        self.assertIn("针灸处方（病证教材", full["text"])
        self.assertIn("主方（左）", full["text"])
        q = " ".join(r["session"]["slots"]["symptoms"])
        pv = C.regimen_preview(q, 2)
        self.assertEqual([x["record_id"] for x in full["answer"]["regimen"][:2]],
                         [x["record_id"] for x in pv["items"]])

    def test_三章都能给摘要(self):
        import dialogue as D
        r = D.describe(self.sid, "半身不遂 口眼歪斜")
        self.assertIn("针灸：", r["text"])
        self.assertIn("中风/", r["text"])
        self.assertNotIn("百会", r["text"])


class T39_否定纠正与回显(unittest.TestCase):
    """D3：回显不含穴名；否定只撤除仅命中块；预览计数重算。"""

    def setUp(self):
        import session as SS
        self.sid = SS.new()

    def test_回显不含穴位(self):
        import dialogue as D
        r = D.describe(self.sid, "心悸气短 胸闷乏力")
        # 预览摘要允许“主方 12 穴”这类计数；回显部分不得出现穴位细节
        echo = r["text"].split("先按这几点找")[0].split("针灸：")[0]
        for word in ("主方", "辅方", "神门", "内关", "百会"):
            self.assertNotIn(word, echo)

    def test_否定撤除仅命中块并重算(self):
        import dialogue as D
        import compose as C
        r = D.describe(self.sid, "盗汗 半身不遂")
        self.assertIn("另有 5 条", r["text"])
        r2 = D.correct(self.sid, "不是盗汗")
        self.assertIn("中风/", r2["text"])
        self.assertIn("另有 3 条", r2["text"])
        full = D.confirm(self.sid)
        ids = [x["record_id"] for x in full["answer"]["regimen"]]
        self.assertNotIn("reg-00010", ids)
        self.assertNotIn("reg-00034", ids)
        q = " ".join(r2["session"]["slots"]["symptoms"])
        neg = (r2["session"].get("negated") or []) + (r2["session"].get("negated_surfaces") or [])
        pv = C.regimen_preview(q, 2, negated=neg)
        self.assertEqual(ids[:2], [x["record_id"] for x in pv["items"]])
        # 直接测块级过滤：query 仍含盗汗，但 negated 把它剔掉
        before = C.regimen_preview("盗汗 半身不遂", 10)
        self.assertIn("reg-00010", [x["record_id"] for x in before["items"]])
        after = C.regimen_preview("盗汗 半身不遂", 10, negated=["盗汗"])
        self.assertNotIn("reg-00010", [x["record_id"] for x in after["items"]])
        self.assertNotIn("reg-00034", [x["record_id"] for x in after["items"]])
        mem = C.regimen_preview("盗汗 记忆力减退", 10, negated=["盗汗"])
        self.assertIn("reg-00010", [x["record_id"] for x in mem["items"]])

    def test_全删后不留空标题(self):
        import dialogue as D
        D.describe(self.sid, "盗汗")
        r = D.correct(self.sid, "不是盗汗")
        self.assertNotIn("针灸：", r["text"])


class T40_数据范围随会话生效(unittest.TestCase):
    """Web 端把数据范围挂在会话上：预览、确认、回退都必须用同一范围。

    守的是"预览按全库、回答按范围"这类静默不一致——用户会看到
    预览说有十几条、结果只来三条，却不知道为什么。
    """

    SCOPE = ["国宝级名老中医验方大全"]

    def setUp(self):
        import session as SS
        self.SS = SS
        self.sid = SS.new()
        SS.set_scope(self.sid, self.SCOPE)

    def test_确认只在范围内(self):
        import dialogue as D
        r = D.describe(self.sid, "咳嗽 痰多")
        self.assertEqual(r["session"]["scope"], self.SCOPE)
        r = D.confirm(self.sid)
        self.assertEqual(r["stage"], "answered")
        self.assertIn("本轮范围", r["text"])
        self.assertTrue(r["answer"]["packs"], "夹具在目标范围内必须有命中，否则范围断言是空转")
        for p in r["answer"]["packs"]:
            self.assertEqual((p.get("source") or {}).get("doc_id"), self.SCOPE[0])
        for rec in r["answer"]["regimen"]:
            self.assertEqual((rec.get("source") or {}).get("doc_id"), self.SCOPE[0])

    def test_空范围不退回全库(self):
        import dialogue as D
        self.SS.set_scope(self.sid, [])
        r = D.describe(self.sid, "咳嗽 痰多")
        self.assertIn("还没选择任何数据源", r["text"])
        r = D.confirm(self.sid)
        self.assertEqual(r["answer"]["packs"], [])
        self.assertEqual(r["answer"]["regimen"], [])
        self.assertIn("未选择任何数据源", r["text"])

    def test_回退保持范围(self):
        import dialogue as D
        D.describe(self.sid, "夜里出汗")
        D.correct(self.sid, "不是夜里出汗，是一动就出汗")
        D.undo(self.sid)
        self.assertEqual(self.SS.get(self.sid)["scope"], self.SCOPE)


class T41_主症记录不改排序(unittest.TestCase):
    """候选太杂时记录主症，但排序必须与不记录时完全一致。

    守的是"追问变成暗改"：用户以为只是标记轻重，结果排序被悄悄换了。
    """

    Q = "心悸气短 胸闷乏力 自汗"

    def test_候选多才追问(self):
        import session as SS
        import dialogue as D
        sid = SS.new()
        r = D.describe(sid, self.Q)
        self.assertTrue(r["priority_ask"], "三症状多候选应触发主症追问")
        sid2 = SS.new()
        r2 = D.describe(sid2, "夜里出汗 没劲")
        self.assertIsNone(r2["priority_ask"], "候选不多时不应打断")

    def test_记录主症(self):
        import session as SS
        import dialogue as D
        sid = SS.new()
        r = D.describe(sid, self.Q)
        opt = r["priority_ask"]["options"][0]
        r2 = D.set_priority(sid, opt)
        self.assertEqual(r2["session"]["priority"], opt)
        self.assertIn("主症记下了", r2["text"])
        r3 = D.confirm(sid)
        self.assertIn("已记录主症", r3["text"])

    def test_不改变结果(self):
        import session as SS
        import dialogue as D
        control = SS.new()
        D.describe(control, self.Q)
        a = D.confirm(control)
        marked = SS.new()
        r = D.describe(marked, self.Q)
        D.set_priority(marked, r["priority_ask"]["options"][0])
        b = D.confirm(marked)
        self.assertEqual(
            [p["record_id"] for p in a["answer"]["packs"]],
            [p["record_id"] for p in b["answer"]["packs"]],
            "记录主症后排序变了")
        self.assertEqual(a["answer"]["signatures"], b["answer"]["signatures"])


class T42_生效数据集(unittest.TestCase):
    """开发端选中的生效范围必须是用户端会话范围的上界。"""

    def setUp(self):
        import web_store as W
        self.W = W
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db, self.old_active = W.DB, W.ACTIVE
        W.DB = Path(self.tmp.name) / "web.db"
        W.ACTIVE = Path(self.tmp.name) / "active.json"
        W.init()

    def tearDown(self):
        self.W.DB, self.W.ACTIVE = self.old_db, self.old_active
        self.tmp.cleanup()

    def test_默认与子集(self):
        self.W.set_active_scope(["A", "B"])
        self.assertEqual(self.W.active_scope(["A", "B", "C"]), ["A", "B"])
        self.assertEqual(self.W.validate_scope(None, ["A", "B"]), ["A", "B"])
        self.assertEqual(self.W.validate_scope(["A"], ["A", "B"]), ["A"])
        with self.assertRaises(ValueError):
            self.W.validate_scope(["C"], ["A", "B"])

    def test_缺文件回退默认(self):
        self.assertEqual(self.W.active_scope(["A", "B"]), ["A", "B"])


class T43_会话持久化(unittest.TestCase):
    """重启后会话状态与消息都要能回来，重置只清当前窗口。"""

    def setUp(self):
        import web_store as W
        self.W = W
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db, self.old_active = W.DB, W.ACTIVE
        W.DB = Path(self.tmp.name) / "web.db"
        W.ACTIVE = Path(self.tmp.name) / "active.json"
        W.init()

    def tearDown(self):
        self.W.DB, self.W.ACTIVE = self.old_db, self.old_active
        self.tmp.cleanup()

    def test_状态与消息可恢复(self):
        import session as SS
        sid = SS.new(scope=["A"])
        s = SS.get(sid)
        s["slots"]["symptoms"] = ["腰痛"]
        s["priority"] = "腰痛"
        self.W.save_state(s, title="腰疼")
        self.W.add_message(sid, "user", "text", "腰疼")
        self.W.add_message(sid, "assistant", "echo", "回显", {"x": 1})
        loaded = self.W.load_state(sid)
        self.assertEqual(loaded["scope"], ["A"])
        self.assertEqual(loaded["priority"], "腰痛")
        self.assertEqual(len(self.W.list_messages(sid)), 2)
        self.assertEqual(self.W.list_sessions()[0]["title"], "腰疼")

    def test_重置与删除(self):
        import session as SS
        sid = SS.new(scope=["A"])
        self.W.save_state(SS.get(sid), title="x")
        self.W.add_message(sid, "user", "text", "hi")
        self.W.reset_session(sid)
        self.assertEqual(self.W.list_messages(sid), [])
        self.W.delete_session(sid)
        self.assertIsNone(self.W.load_state(sid))


class T44_首轮补充追问(unittest.TestCase):
    """单症状分不出方向时，先给可能方向与可补充症状，而不是直接出两条结果。"""

    SCOPE = ["心系肝胆病证与心脑血管疾病"]

    def test_单症状给方向(self):
        import session as SS
        import dialogue as D
        sid = SS.new(scope=self.SCOPE)
        r = D.describe(sid, "失眠")
        self.assertTrue(r["clarify"], "失眠应触发首轮补充追问")
        self.assertIn("心悸", r["clarify"]["directions"])
        self.assertIn("心悸", r["clarify"]["options"])
        self.assertIn("可能方向", r["text"])

    def test_补充后命中(self):
        import session as SS
        import dialogue as D
        sid = SS.new(scope=self.SCOPE)
        D.describe(sid, "失眠")
        r = D.correct(sid, "心悸")
        self.assertIsNone(r.get("clarify"), "补充后不应重复追问")
        c = D.confirm(sid)
        self.assertIn("心悸", [x["disease"] for x in c["answer"]["regimen"]])

    def test_别名桥接(self):
        import search_regimen as R
        hits = R.search("失眠", 100, expand=True)
        self.assertIn("心悸", [h["record"]["disease"] for h in hits],
                      "失眠应通过别名桥接到不寐/心悸")


class T45_复杂否定回显(unittest.TestCase):
    """用户先提旧说法、后文明确否定时，回显不能把旧说法留在"理解到"里。"""

    def test_旧说法不留在回显(self):
        import session as SS
        import dialogue as D
        sid = SS.new()
        q = "一开始我觉得胸口疼，然后肚子疼，后来发现不是胸口疼，就是单纯的肚子疼和头疼"
        r = D.describe(sid, q)
        self.assertIn("已排除：胸痛", r["text"])
        self.assertNotIn("胸口疼", r["text"])
        self.assertEqual(set(r["session"]["slots"]["symptoms"]),
                         {"腹痛", "头痛"})
        self.assertIn("胸痛", r["session"]["negated"])


class T46_上传数据登记与清理(unittest.TestCase):
    """上传数据要进登记表；物理删除后不能留下幽灵行。"""

    def setUp(self):
        import docs_db
        self.D = docs_db
        self.tmp = tempfile.TemporaryDirectory()
        self.old_db, self.old_managed = docs_db.DB, docs_db.MANAGED
        docs_db.DB = Path(self.tmp.name) / "docs.db"
        docs_db.MANAGED = Path(self.tmp.name) / "datasets"
        self.doc_id = "T46上传测试"
        d = docs_db.MANAGED / self.doc_id
        (d / "versions" / "v1").mkdir(parents=True)
        (d / "manifest.json").write_text(json.dumps({
            "doc_id": self.doc_id, "title": self.doc_id, "layer": "managed",
            "format": "docx", "current_version": "v1",
            "record_count": 2, "types": {"formula": 2},
            "versions": [{"version": "v1", "sha256": "x" * 64,
                          "record_count": 2, "types": {"formula": 2}}],
        }, ensure_ascii=False), encoding="utf-8")

    def tearDown(self):
        self.D.DB, self.D.MANAGED = self.old_db, self.old_managed
        self.tmp.cleanup()

    def test_登记与删除(self):
        self.D.build()
        rows = self.D.doc_summary()
        by_id = {r["doc_id"]: r for r in rows}
        self.assertIn(self.doc_id, by_id)
        self.assertEqual(by_id[self.doc_id]["layer"], "managed")
        base = sum(r["record_count"] for r in rows if r["doc_id"] != self.doc_id)
        self.assertEqual(sum(r["record_count"] for r in rows), base + 2)
        # 物理删除 = 目录没了；重建后登记表不能留着
        import shutil
        shutil.rmtree(self.D.MANAGED / self.doc_id)
        self.D.build()
        rows = self.D.doc_summary()
        self.assertNotIn(self.doc_id, {r["doc_id"] for r in rows})
        self.assertEqual(sum(r["record_count"] for r in rows), base)


class T47_CSV问答(unittest.TestCase):
    """CSV 问答要转成 qa 记录并能被问答检索命中。"""

    def test_csv转qa并可检索(self):
        import data_admin as A
        import compose as C
        tmp = tempfile.TemporaryDirectory()
        old_datasets, old_staging = A.DATASETS, A.STAGING
        A.DATASETS = Path(tmp.name) / "datasets"
        A.STAGING = Path(tmp.name) / "staging"
        try:
            job = Path(tmp.name) / "job"
            job.mkdir()
            csvp = Path(tmp.name) / "qa.csv"
            csvp.write_text(
                "question,answer,tags\n"
                "失眠要注意什么？,失眠需辨虚实并结合舌脉。,睡眠\n"
                "心悸气短怎么调？,心悸气短需结合证型判断。,心悸\n",
                encoding="utf-8")
            records, types, _samples, _sem, _ff = A._extract_csv(
                csvp, job, "问答测试", "qa.csv")
            self.assertEqual(types, {"qa": 2})
            self.assertEqual(records[0]["record_type"], "qa")
            self.assertEqual(records[0]["record_id"], "qa-m" +
                             __import__("hashlib").sha1(
                                 "问答测试".encode()).hexdigest()[:8] + "-0000")
            # 把记录放进临时 managed 目录，让 qa_lookup 走真实读取路径
            d = A.DATASETS / "问答测试" / "versions" / "v1"
            d.mkdir(parents=True)
            _write_jsonl = A._write_jsonl
            _write_jsonl(d / "records.jsonl", records)
            (A.DATASETS / "问答测试" / "manifest.json").write_text(json.dumps({
                "doc_id": "问答测试", "title": "问答测试", "layer": "managed",
                "format": "csv", "current_version": "v1",
                "record_count": 2, "types": {"qa": 2},
                "versions": [{"version": "v1", "sha256": "x" * 64,
                              "record_count": 2, "types": {"qa": 2}}],
            }, ensure_ascii=False), encoding="utf-8")
            hits = C.qa_lookup("失眠要注意什么", ["问答测试"])
            self.assertTrue(hits)
            self.assertEqual(hits[0]["record"]["body"]["question"],
                             "失眠要注意什么？")
        finally:
            A.DATASETS, A.STAGING = old_datasets, old_staging
            tmp.cleanup()


class T48_本体最小校验(unittest.TestCase):
    """上传记录至少要符合本体注册表：类型已注册、必填字段存在。"""

    def test_必填与类型(self):
        import ontology
        data = ontology.load()
        self.assertGreaterEqual(len(data.get("entities", {}).get("domains", {})), 5)
        ok = {"record_id": "qa-x", "record_type": "qa",
              "body": {"question": "失眠怎么办？", "answer": "结合舌脉辨虚实。"},
              "evidence": {"original": "失眠怎么办？ 结合舌脉辨虚实。"}}
        ontology.validate([ok])
        bad = {"record_id": "qa-y", "record_type": "qa",
               "body": {"question": "只有问题"}, "evidence": {"original": "只有问题"}}
        with self.assertRaises(ValueError):
            ontology.validate([bad])
        with self.assertRaises(ValueError):
            ontology.validate([{"record_id": "x", "record_type": "unknown",
                                "body": {}, "evidence": {}}])


class T49_模型兜底归一(unittest.TestCase):
    """规则抽不出时，模型只在词表内补症状，不诊断。"""

    def test_兜底补症状(self):
        import session as SS
        import dialogue as D
        import semantic_fallback as SF
        old = SF.analyze
        SF.analyze = lambda text, timeout=15: {
            "in_tcm_domain": True, "symptoms": ["乏力"],
            "negated": [], "model": "mock", "confidence": 0.9,
        }
        try:
            sid = SS.new()
            r = D.describe(sid, "我最近老不得劲")
            self.assertIn("乏力", r["session"]["slots"]["symptoms"])
            self.assertIn("模型兜底", r["text"])
            self.assertTrue(r["session"].get("fallback", {}).get("used"))
        finally:
            SF.analyze = old


class T50_语义召回参与检索(unittest.TestCase):
    """向量候选只进检索，不冒充用户说过的症状。"""

    def test_召回加分与槽位隔离(self):
        import os
        import search as S
        import semantic_index as SI
        import slots
        tid = next(t["term_id"] for t in S.TERM
                   if t["domain"] == "symptom" and t["canonical"] == "头痛")
        old_env = os.environ.get("ZHENGLIU_SEMANTIC_RECALL")
        old_c, old_r = SI.candidates, SI.rerank
        os.environ["ZHENGLIU_SEMANTIC_RECALL"] = "1"
        SI.candidates = lambda text, **kw: [{
            "term_id": tid, "canonical": "头痛", "domain": "symptom",
            "surfaces": ["头痛", "头疼"], "score": 0.89}]
        SI.rerank = lambda text, hits, **kw: (hits, "embedding")
        try:
            pos, _neg, _tr = slots.extract("头有点疼", S.SURFACE, S.ORDER, S.BY_ID)
            self.assertEqual(pos, [])          # 规则抽不出
            res = S.search("头有点疼", 2)
            self.assertTrue(res.get("semantic"))
            self.assertEqual(res["semantic"][0]["canonical"], "头痛")
            self.assertTrue(res["groups"])     # 语义候选确实参与了检索
        finally:
            SI.candidates, SI.rerank = old_c, old_r
            if old_env is None:
                os.environ.pop("ZHENGLIU_SEMANTIC_RECALL", None)
            else:
                os.environ["ZHENGLIU_SEMANTIC_RECALL"] = old_env


class T51_上传补链要有原文依据(unittest.TestCase):
    """词表内且原文有说法才直接加；只有模型给的说法降级为低置信字段。"""

    def test_可信补链与待确认(self):
        import os
        import semantic_enrich as E
        import semantic_index as SI
        import search as S
        tid_head = next(t["term_id"] for t in S.TERM
                        if t["domain"] == "symptom" and t["canonical"] == "头痛")
        tid_fat = next(t["term_id"] for t in S.TERM
                       if t["domain"] == "symptom" and t["canonical"] == "乏力")
        old_env = os.environ.get("ZHENGLIU_MODEL_INGEST")
        old_av, old_c, old_rv = SI.available, SI.candidates, SI.review
        os.environ["ZHENGLIU_MODEL_INGEST"] = "1"
        SI.available = lambda timeout=1.5: True
        SI.candidates = lambda text, **kw: [
            {"term_id": tid_head, "canonical": "头痛", "domain": "symptom",
             "surfaces": ["头痛", "头疼"], "score": 0.89},
        ]
        SI.review = lambda text, hits: (hits + [
            {"term_id": tid_fat, "canonical": "乏力", "domain": "symptom",
             "surfaces": ["乏力"], "score": 0.70, "matched_surface": "不得劲"},
        ], "model")
        rec = {
            "record_id": "rec-test", "record_type": "formula",
            "body": {"formula_name": "测试方"},
            "clinical": {"symptoms": [], "symptom_surfaces": [],
                         "disease": [], "disease_term": []},
            "constraints": {"indications": [{
                "raw": "头有点疼，浑身不得劲。", "parse_status": "unparsed"}]},
            "evidence": {"original": "头有点疼，浑身不得劲。"},
            "extra": {},
        }
        try:
            stats = E.enrich([rec])
            self.assertEqual(stats["links"], 1)
            self.assertEqual(stats.get("links_low"), 1)
            self.assertIn(tid_head, rec["clinical"]["symptoms"])
            self.assertNotIn(tid_fat, rec["clinical"]["symptoms"])
            self.assertIn(tid_fat, rec["clinical"].get("symptoms_low") or [])
            pending = rec["extra"].get("semantic_candidates") or []
            self.assertFalse(any(x["canonical"] == "乏力" for x in pending))
        finally:
            SI.available, SI.candidates, SI.review = old_av, old_c, old_rv
            if old_env is None:
                os.environ.pop("ZHENGLIU_MODEL_INGEST", None)
            else:
                os.environ["ZHENGLIU_MODEL_INGEST"] = old_env


class T52_上传元数据混合类型(unittest.TestCase):
    """manifest 的时间/记录数可能是旧格式字符串，排序不能炸。"""

    def test_混合时间与记录数(self):
        import json
        import tempfile
        from pathlib import Path
        import data_admin as A
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name, upd, rc in (("a", "2025-01-01T10:00:00", "3"),
                                  ("b", 1794900000.0, 4)):
                d = root / name
                d.mkdir()
                (d / "manifest.json").write_text(json.dumps({
                    "doc_id": name, "title": name, "record_count": rc,
                    "types": {"formula": rc}, "current_version": "v1",
                    "updated_at": upd, "versions": [],
                }, ensure_ascii=False), encoding="utf-8")
            old = A.DATASETS
            A.DATASETS = root
            try:
                rows = A.list_datasets()
            finally:
                A.DATASETS = old
            self.assertEqual({x["doc_id"] for x in rows}, {"a", "b"})
            self.assertTrue(all(isinstance(x["record_count"], int) for x in rows))


class T53_PDF重复文本修复(unittest.TestCase):
    """PDF 文本层把同一段叠印 4 次时，抽取前要能折叠。"""

    def test_四重复折叠(self):
        import data_admin as A
        raw = ("〔〔〔〔加味五加味五加味五加味五金汤金汤金汤金汤〕〕〕〕    "
               "〔〔〔〔组成组成组成组成〕〕〕〕1.1.1.1.金钱草金钱草金钱草金钱草"
               "30303030克克克克")
        fixed = A._repair_pdf_text(raw)
        self.assertIn("〔加味五金汤〕〔组成〕1.金钱草30克", fixed)
        self.assertNotIn("〔〔〔〔", fixed)


class T54_单份归档与恢复(unittest.TestCase):
    """单份归档必须：移出活跃台账、保留快照与时间线、可恢复、可彻底删除。"""

    def setUp(self):
        import archive_registry as AR
        import data_admin as A
        import docs_db
        import web_store
        self.AR, self.A, self.D, self.W = AR, A, docs_db, web_store
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.cir = root / "cir"
        self.cir.mkdir()
        self.old = {
            "ar_path": AR.PATH, "ar_dir": AR.ARCHIVES,
            "a_cir": A.CIR, "a_root": A.ARCHIVE_ROOT,
            "d_cir": docs_db.CIR, "d_db": docs_db.DB,
            "w_active": web_store.ACTIVE,
        }
        AR.ARCHIVES = root / "archives"
        AR.PATH = AR.ARCHIVES / "registry.json"
        A.CIR = self.cir
        A.ARCHIVE_ROOT = AR.ARCHIVES
        docs_db.CIR = self.cir
        docs_db.DB = root / "docs.db"
        web_store.ACTIVE = root / "active.json"

        def rec(rid, doc, rtype):
            return {
                "record_id": rid, "record_type": rtype,
                "source": {"doc_id": doc}, "body": {}, "clinical": {},
                "evidence": {"original": "x"}, "constraints": {}, "extra": {},
                "expert": {}, "plain": {}, "provenance": {},
                "missing_reasons": {}, "rationale": {},
            }

        def dump(name, rows):
            (self.cir / name).write_text(
                "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows),
                encoding="utf-8")

        dump("formulas_dedup.jsonl", [rec("rec-F1", "甲", "formula"),
                                      rec("rec-F2", "甲", "formula"),
                                      rec("rec-F3", "乙", "formula")])
        dump("techniques_linked.jsonl", [rec("rec-T1", "甲", "technique")])
        dump("techniques.jsonl", [])
        dump("formulas.jsonl", [])
        dump("formulas_linked.jsonl", [])
        dump("cases.jsonl", [{"record_type": "case", "case_id": "case-1",
                              "source": {"doc_id": "甲"}}])
        dump("regimens.jsonl", [])
        dump("relations_tech.jsonl", [
            {"from": "rec-T1", "relation": "INDICATED_FOR", "to": "disease-1"},
            {"from": "rec-T9", "relation": "INDICATED_FOR", "to": "disease-2"},
        ])
        self.W.set_active_scope(["甲", "乙"])
        self.D.build()

    def tearDown(self):
        self.AR.PATH = self.old["ar_path"]
        self.AR.ARCHIVES = self.old["ar_dir"]
        self.A.CIR = self.old["a_cir"]
        self.A.ARCHIVE_ROOT = self.old["a_root"]
        self.D.CIR = self.old["d_cir"]
        self.D.DB = self.old["d_db"]
        self.W.ACTIVE = self.old["w_active"]
        self.tmp.cleanup()

    def _rows(self):
        return {r["doc_id"]: r for r in self.D.doc_summary()}

    def test_归档移出活跃且留时间线(self):
        self.A.archive_doc("甲")
        rows = self._rows()
        self.assertEqual(rows["甲"]["status"], "archived")
        self.assertNotIn("甲", self.W.active_scope([]))
        self.assertNotIn("甲", self.A._active_defaults())
        self.assertTrue(self.AR.archived_at("甲"), "归档时间未记录")
        self.assertTrue(rows["甲"].get("ingested_at"), "录入时间未记录")
        snap = self.AR.entry("甲")["snapshot"]
        self.assertTrue((self.AR.ARCHIVES / snap / "snapshot" / "formulas_dedup.jsonl").exists(),
                        "归档快照未落盘")
        # 活跃 + 归档 = 原始口径，不能因为归档少记
        active = sum(r["record_count"] for r in rows.values() if r["doc_id"] != "甲")
        self.assertEqual(active + self.AR.entry("甲")["record_count"], 4)
        self.assertEqual(rows["乙"]["status"], "active")

    def test_恢复回到活跃并自动加回生效(self):
        self.A.archive_doc("甲")
        r = self.A.restore_doc("甲")
        rows = self._rows()
        self.assertEqual(rows["甲"]["status"], "active")
        self.assertEqual(r["restored_as"], "甲")
        self.assertIn("甲", self.W.active_scope([]))
        self.assertTrue(self.AR.restored_at("甲"), "恢复时间未记录")

    def test_彻底删除移除记录并保留事件(self):
        self.A.archive_doc("甲")
        self.A.purge_archive("甲")
        left = [json.loads(l) for l in (self.cir / "formulas_dedup.jsonl")
                .read_text(encoding="utf-8").splitlines() if l.strip()]
        self.assertEqual([r["source"]["doc_id"] for r in left], ["乙"])
        rel = [json.loads(l) for l in (self.cir / "relations_tech.jsonl")
               .read_text(encoding="utf-8").splitlines() if l.strip()]
        self.assertEqual([r["from"] for r in rel], ["rec-T9"],
                         "技术侧关系边没跟着删")
        self.assertNotIn("甲", self._rows())
        self.assertEqual(self.AR.status("甲"), "purged")
        self.assertTrue(self.AR.events("甲"), "彻底删除后事件历史不能丢")


def main():
    loader = unittest.TestLoader()
    suite = unittest.TestSuite()
    order = [T1_顺序无关, T2_幂等, T3_平局确定, T4_桥接不越界,
             T5_术语表完整性, T6_归一不越域, T7_结果可溯源,
             T8_维度声明一致, T9_否定处理, T10_范围过滤, T11_参数边界,
             T12_同形词扩展, T13_类目通道, T14_模糊主诉追问, T15_单元边界,
             T16_事实可回查, T17_安全边界, T18_润色必回退, T19_安全提示,
             T20_文档登记, T21_范围内不能丢, T22_医案层隔离, T23_医案展示, T24_无出处内容不得展示,
             T25_零命中要给追问, T26_范围与拒答边界,
             T27_自由描述回显, T28_纠正与回退, T29_改口上限, T30_安全文案分级, T31_候选清单前置, T32_追问规则, T33_规范与录入分层,
             T33_手册不参与用户侧, T34_同名方不合并, T35_合集只做管理,
             T36_regimen索引隔离, T37_regimen展示开关,
             T38_针灸候选预览, T39_否定纠正与回显,
             T40_数据范围随会话生效,
             T41_主症记录不改排序, T42_生效数据集, T43_会话持久化,
             T44_首轮补充追问, T45_复杂否定回显, T46_上传数据登记与清理,
             T47_CSV问答, T48_本体最小校验, T49_模型兜底归一,
             T50_语义召回参与检索, T51_上传补链要有原文依据,
             T52_上传元数据混合类型, T53_PDF重复文本修复,
             T54_单份归档与恢复]
    for cls in order:
        suite.addTests(loader.loadTestsFromTestCase(cls))

    runner = unittest.TextTestRunner(verbosity=2, stream=sys.stdout)
    res = runner.run(suite)

    skipped = len(res.skipped)
    if skipped:
        print("\n—— KNOWN-GAP ——")
        for case, reason in res.skipped:
            print(f"  {case.id().split('.')[-1]}: {reason}")
    print(f"\n通过 {res.testsRun - len(res.failures) - len(res.errors) - skipped}"
          f" / 共 {res.testsRun}（跳过 {skipped}，失败 {len(res.failures)}，错误 {len(res.errors)}）")
    return 0 if res.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
