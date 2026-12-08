# -*- coding: utf-8 -*-
"""eval_run.py —— 闭卷评测 + 基线对比

指标（四个，缺一个都会看不清）：
  must_recall  —— 必须命中的记录，有多少真的进了 Top-K（按名字问才用）
  any_hit      —— Top-K 里有没有"任何一个正确答案"（may 也算对）
  mrr          —— 第一个正确答案的位置倒数（排序质量）
  neg_ok       —— 负例正确拒答的比例（会不会瞎答）

分 kind 报告：整体分数会被大类淹没，看不出哪一类在退步。

用法：
    python scripts/eval_run.py                # 跑并打印
    python scripts/eval_run.py --k 3
    python scripts/eval_run.py --save         # 顺便写基线
    python scripts/eval_run.py --check        # 与最近基线比，退步则退出码非 0
"""
import argparse
import hashlib
import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import search as S  # noqa: E402

SET = ROOT / "eval" / "closed_book.jsonl"
BASE_DIR = ROOT / "eval"
DATA_FILES = [
    "data/03_cir/formulas_dedup.jsonl",
    "data/03_cir/techniques_linked.jsonl",
    "data/04_terms/terms.jsonl",
    "config/concept_bridge.json",
]


def sha(path):
    h = hashlib.sha256()
    with (ROOT / path).open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]



def data_metrics():
    """抽取质量指标：只做一件事——防"静默丢数据"。

    这类退化不会报错，检索也照样能跑，只是慢慢变差。所以必须进基线。
    """
    out = {}
    f = ROOT / "data/03_cir/formulas_dedup.jsonl"
    if f.exists():
        main = [json.loads(l) for l in f.open(encoding="utf-8")]
        main = [r for r in main if not r.get("variant_of")]
        n = max(1, len(main))
        out["formula_main"] = len(main)
        out["formula_named"] = round(sum(1 for r in main
                                         if r["body"].get("formula_name")) / n, 4)
        out["formula_composed"] = round(sum(1 for r in main
                                            if r["body"].get("composition")) / n, 4)
        out["formula_disease"] = round(sum(1 for r in main
                                           if r["clinical"].get("disease")) / n, 4)
        # 方名污染：B 型多首方未拆时，方名会吞掉整段组成（E9）。
        # 填充率看不出来，只能看长度分布。
        named = [r for r in main if r["body"].get("formula_name")]
        out["formula_name_polluted"] = round(
            sum(1 for r in named if len(r["body"]["formula_name"]) > 20)
            / max(1, len(named)), 4)
    t = ROOT / "data/03_cir/techniques_linked.jsonl"
    if t.exists():
        tech = [json.loads(l) for l in t.open(encoding="utf-8")]
        n = max(1, len(tech))
        out["tech_count"] = len(tech)
        for key, getter in [
            ("tech_indications", lambda r: (r["body"].get("indications") or "").strip()),
            ("tech_contra", lambda r: r["body"].get("contraindications")),
            ("tech_steps", lambda r: r["body"].get("steps")),
            ("tech_examples", lambda r: r["body"].get("examples")),
            ("tech_disease", lambda r: r["clinical"].get("disease")),
            ("tech_points", lambda r: r["clinical"].get("points")),
        ]:
            out[key] = round(sum(1 for r in tech if getter(r)) / n, 4)
        out["tech_formulas"] = sum(len(r["body"].get("formulas") or []) for r in tech)
        out["tech_tables"] = sum(len(r["extra"].get("tables") or []) for r in tech)
    tm = ROOT / "data/04_terms/terms.jsonl"
    if tm.exists():
        terms = [json.loads(l) for l in tm.open(encoding="utf-8")]
        out["terms_total"] = len(terms)
        from collections import Counter
        for k, v in Counter(x["domain"] for x in terms).items():
            out[f"terms_{k}"] = v
    rel = ROOT / "data/03_cir/relations_tech.jsonl"
    if rel.exists():
        n = sum(1 for _ in rel.open(encoding="utf-8"))
        out["relations"] = n
    return out


def load_index():
    """record_id → {type, concepts, name}，用于**运行时**现算答案集。

    第一版把答案集固化在用例里，数据一涨（举例段也纳入链接）就过期了：
    答对了反而被判错，门槛报 9 项退步。现在现算。
    """
    idx = {}
    for rt, p in S.FILES.items():
        if not p.exists():
            continue
        for line in p.open(encoding="utf-8"):
            r = json.loads(line)
            if r.get("variant_of"):
                continue
            c = r.get("clinical", {})
            b = r.get("body", {})
            idx[r["record_id"]] = {
                "type": r["record_type"],
                "concepts": set(c.get("disease") or []) | set(c.get("symptoms") or [])
                | set(c.get("points") or []),
                "name": (b.get("formula_name") or b.get("tech_name") or ""),
                "category": (b.get("category") or ""),
            }
    return idx


def answer_ids(it, idx):
    """按当前数据现算"正确答案集合"。数据涨了答案集跟着涨，不会误判。"""
    if it.get("must"):
        return set(it["must"])
    if it.get("name"):
        return {rid for rid, v in idx.items() if v["name"] == it["name"]}
    if it.get("category"):
        # 类目用例：答案集 = 该类目下全部技术。
        # 类目通道必须有固定用例：只用临时抽查时，通道对「艾灸能治什么」
        # 这类带尾巴问句失效也不会被发现。用例进闭卷集才能防止静默退化。
        return {rid for rid, v in idx.items()
                if v.get("category") == it["category"] and v["type"] == "technique"}
    if it.get("concepts"):
        exp, _ = S.expand_ids(set(it["concepts"]))
        return {rid for rid, v in idx.items() if v["concepts"] & exp}
    return set()


def rid_types():
    """record_id → record_type。

    MRR 必须**按模态分别算**：产品是「方药 3 条 / 外治技术 3 条」并列展示，
    不是一条混排列表。跨组取位置会把「方剂占了前 5 位」算成技术排序退步——
    那不是退步，是度量方式错了（首版踩过）。
    """
    out = {}
    for rt, p in S.FILES.items():
        if not p.exists():
            continue
        for line in p.open(encoding="utf-8"):
            r = json.loads(line)
            out[r["record_id"]] = r["record_type"]
    return out


def flatten(res, k):
    out = []
    for rt, hits in res["groups"].items():
        for _, _, r in hits[:k]:
            out.append(r["record_id"])
    return out


def evaluate(k=5):
    items = [json.loads(l) for l in SET.open(encoding="utf-8")]
    IDX = load_index()
    per = defaultdict(lambda: {"n": 0, "must": 0.0, "must_n": 0, "any": 0,
                               "mrr": 0.0, "neg": 0})
    misses = []

    for it in items:
        answer = answer_ids(it, IDX)
        # 只查"能回答这条问题的模态"，与产品里分组展示一致
        types = {IDX[r]["type"] for r in answer if r in IDX} or None
        res = S.search(it["query"], k=k, types=types)
        got = flatten(res, k)
        rec = per[it["kind"]]
        rec["n"] += 1

        if it.get("expect_empty"):
            ok = not got
            rec["neg"] += int(ok)
            if not ok:
                misses.append((it["id"], it["query"], f"应拒答却返回 {got[:2]}"))
            continue

        must = set(it.get("must") or [])
        anyok = answer
        if must:
            rec["must_n"] += 1
            rec["must"] += len(must & set(got)) / len(must)
            if not (must & set(got)):
                misses.append((it["id"], it["query"], f"must {sorted(must)} 未命中"))
        if anyok & set(got):
            rec["any"] += 1
            rank = next(i for i, rid in enumerate(got) if rid in anyok)
            rec["mrr"] += 1 / (rank + 1)
        else:
            misses.append((it["id"], it["query"],
                           f"答案集 {len(answer)} 条全部落空（seed {it.get('seed')}）"))

    # 汇总（negation 与 negative 都按拒答语义统计：
    # negation 的答案集恒空，混进正向分母会拉低 any_hit 造成误报）
    _NEG_KINDS = ("negative", "negation")
    total = {"n": 0, "must_num": 0.0, "must_den": 0, "any": 0, "mrr": 0.0,
             "neg": 0, "neg_n": 0}
    for kind, r in per.items():
        total["n"] += r["n"]
        total["any"] += r["any"]
        total["mrr"] += r["mrr"]
        if kind in _NEG_KINDS:
            total["neg"] += r["neg"]
            total["neg_n"] += r["n"]
        else:
            total["must_den"] += r["n"]

    summary = {
        "k": k,
        "n": total["n"],
        "any_hit": round(total["any"] / max(1, total["n"] - total["neg_n"]), 4),
        "mrr": round(total["mrr"] / max(1, total["n"] - total["neg_n"]), 4),
        "neg_ok": round(total["neg"] / max(1, total["neg_n"]), 4),
        "by_kind": {},
    }
    for kind, r in sorted(per.items()):
        if kind in ("negative", "negation"):
            summary["by_kind"][kind] = {
                "n": r["n"], "neg_ok": round(r["neg"] / max(1, r["n"]), 4)}
        else:
            summary["by_kind"][kind] = {
                "n": r["n"],
                "any_hit": round(r["any"] / max(1, r["n"]), 4),
                "mrr": round(r["mrr"] / max(1, r["n"]), 4),
                "must_recall": round(r["must"] / max(1, r["must_n"]), 4) if r["must_n"] else None,
            }
    summary["data_sha"] = {p.split("/")[-1]: sha(p) for p in DATA_FILES}
    summary["eval_sha"] = sha("eval/closed_book.jsonl")
    summary["data"] = data_metrics()
    return summary, misses


def latest_baseline():
    files = sorted(BASE_DIR.glob("baseline_*.json"))
    return files[-1] if files else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ks", default="1,5",
                    help="多档 K。闭卷 any_hit 会饱和，MRR 才是敏感指标")
    ap.add_argument("--save", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--show-miss", type=int, default=6)
    a = ap.parse_args()
    ks = [int(x) for x in a.ks.split(",")]

    runs, misses_all = {}, {}
    for k in ks:
        summary, misses = evaluate(k)
        runs[f"k{k}"] = summary
        misses_all[k] = misses
        print(f"\n── k={k} ── {summary['n']} 条")
        print(f"  any_hit {summary['any_hit']:.3f}   mrr {summary['mrr']:.3f}"
              f"   neg_ok {summary['neg_ok']:.3f}")
        for kind, v in summary["by_kind"].items():
            extra = ""
            if v.get("must_recall") is not None:
                extra = f" must {v['must_recall']:.3f}"
            if "neg_ok" in v:
                extra = f" neg_ok {v['neg_ok']:.3f}"
            print(f"    {kind:20s} n={v['n']:<3} any {v.get('any_hit', 0):.3f}"
                  f" mrr {v.get('mrr', 0):.3f}{extra}")
        if misses and a.show_miss:
            print(f"    未命中 {len(misses)} 条，样例：")
            for mid, q, why in misses[:a.show_miss]:
                print(f"      {mid} 「{q}」 {why}")

    if a.save:
        from datetime import datetime
        payload = {"saved_at": datetime.now().isoformat(timespec="seconds"),
                   "runs": runs}
        path = BASE_DIR / f"baseline_{datetime.now():%Y%m%d_%H%M%S}.json"
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                        encoding="utf-8")
        print(f"\n基线已存：{path.relative_to(ROOT)}")

    if a.check:
        base = latest_baseline()
        if not base:
            print("\n没有基线可比，先跑一次 --save")
            return 0
        old_payload = json.loads(base.read_text(encoding="utf-8"))
        old = old_payload["runs"]
        print(f"\n对比基线 {base.name}")
        # 换了评测集就不能比：数字变化可能来自抽样，不是代码
        cur_sha = list(runs.values())[0].get("eval_sha")
        old_sha = list(old.values())[0].get("eval_sha")
        if old_sha and cur_sha and old_sha != cur_sha:
            print(f"  ⚠️ 评测集已变更（{old_sha} → {cur_sha}），指标不可比。")
            print("     如确认是重建后重跑，请执行：python scripts/eval_run.py --save")
            return 2      # 不可比 ≠ 通过。返回非 0 逼着人重新定基线
        old_n = list(old.values())[0].get("n")
        cur_n = list(runs.values())[0].get("n")
        if old_n != cur_n:
            print(f"  ⚠️ 用例数变了（{old_n} → {cur_n}），指标不可比。")
            return 2
        worse = []
        # MRR 是主门槛：any_hit 在闭卷集上会饱和，退步会先体现在排序上
        for rk, cur in runs.items():
            o = old.get(rk)
            if not o:
                print(f"  {rk}: 基线无此档，跳过")
                continue
            for key in ("mrr", "any_hit", "neg_ok"):
                d = cur[key] - o[key]
                mark = "↓" if d < -1e-9 else ("↑" if d > 1e-9 else "=")
                tag = "  ← 主指标" if key == "mrr" else ""
                print(f"  {rk}.{key:8s} {o[key]:.3f} → {cur[key]:.3f} {mark} {d:+.3f}{tag}")
                if d < -1e-9:
                    worse.append(f"{rk}.{key}")
            for kind, v in cur["by_kind"].items():
                ov = o["by_kind"].get(kind, {})
                for key in ("mrr", "must_recall", "any_hit", "neg_ok"):
                    if v.get(key) is None or ov.get(key) is None:
                        continue
                    d = v[key] - ov[key]
                    if d < -1e-9:
                        worse.append(f"{rk}.{kind}.{key}")
                        print(f"  {rk}.{kind}.{key}: {ov[key]:.3f} → {v[key]:.3f} ↓ {d:+.3f}")
        # 数据指标：任何下降都算退步（静默丢字段就藏在这里）
        cur_d = list(runs.values())[0].get("data", {})
        old_d = list(old.values())[0].get("data", {})
        if old_d:
            print("\n  数据指标：")
            shown = 0
            for key in sorted(set(old_d) | set(cur_d)):
                ov, cv = old_d.get(key), cur_d.get(key)
                if ov is None or cv is None:
                    continue
                if isinstance(ov, float):
                    d = cv - ov
                    if abs(d) > 1e-9:
                        mark = "↓" if d < 0 else "↑"
                        print(f"    {key:22s} {ov:.4f} → {cv:.4f} {mark} {d:+.4f}")
                        shown += 1
                    if d < -1e-9:
                        worse.append(f"data.{key}")
                elif isinstance(ov, int) and cv < ov:
                    print(f"    {key:22s} {ov} → {cv} ↓")
                    worse.append(f"data.{key}")
                    shown += 1
            if not shown:
                print("    无变化")

        if worse:
            print(f"\n❌ 退步 {len(worse)} 项：{', '.join(worse)}")
            return 1
        print("\n✅ 无退步")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
