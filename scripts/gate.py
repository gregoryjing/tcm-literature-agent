# -*- coding: utf-8 -*-
"""gate.py —— 回归门槛入口（改完代码就跑这个）

当前入口执行闭卷评测：对比最近基线，MRR 为主指标，退步返回非 0。
其余检查依赖完整语料，在演示包内单独运行：

    python scripts/test_invariants.py     # 不变量（顺序无关 / 幂等 / 桥接不越域 / 可溯源）
    python scripts/test_mutation.py       # 变异（注入错误，验证测试仍能抓到）
    python scripts/test_regimen.py        # 结构化录入（夹具 + 真文档）
    python scripts/test_regimen_user.py   # 用户侧 regimen 边界

为什么变异测试必须存在：不变量测试的"全过"可能是测试写松了。
不定时验证测试能失败，就会在某个时刻变成一堆永远通过的摆设。

录入解析单独成 gate 的原因：ingest_structured.py 曾把 `3.治则` 当证型名
凭空造出 11 条记录，而不变量与闭卷全绿——没有测试看着它。

用法：
    python scripts/gate.py            # 闭卷评测
    python scripts/gate.py --fast     # 兼容参数（当前无额外耗时项）
"""
import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable


def run(name, args):
    try:
        r = subprocess.run([PY, *args], cwd=ROOT, capture_output=True, text=True,
                           encoding="utf-8", errors="replace", timeout=600)
    except subprocess.TimeoutExpired:
        print(f"\n[{name}] 超时（>600s）")
        return False
    tail = [l for l in (r.stdout or "").strip().splitlines() if l.strip()][-3:]
    state = "通过" if r.returncode == 0 else ("需重新定基线" if r.returncode == 2 else "未通过")
    print(f"\n[{name}] {state}")
    for l in tail:
        print("   " + l)
    if r.returncode != 0 and r.stderr:
        print("   stderr:", r.stderr.strip().splitlines()[-1][:200])
    return r.returncode == 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fast", action="store_true")
    a = ap.parse_args()

    results = []
    results.append(("闭卷", run("闭卷评测", ["scripts/eval_run.py", "--check",
                                          "--show-miss", "3"])))

    print("\n" + "=" * 46)
    for name, ok in results:
        print(f"  {'✅' if ok else '❌'} {name}")
    bad = [n for n, ok in results if not ok]
    if bad:
        print(f"\n门槛未过：{', '.join(bad)}。不要继续往下改。")
        return 1
    print("\n门槛通过。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
