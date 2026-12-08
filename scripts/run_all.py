# -*- coding: utf-8 -*-
"""run_all.py —— 全流水线一键复跑（顺序不能乱）

顺序为什么是这样：
  1. extract_manual / extract_formula   先有记录
  2. parse_tables                       表格挂在技术上，必须在链接前
  3. harvest_disease_terms              从适应证反推现代病名，必须先于链接
  3b. add_curated_diseases              人工确认的病名（适应证反推会漏）
  4. expand_colloquial                  口语变体，必须先于链接与检索
  4b. clean_terms                       异序复合词合并，必须先于链接
      （否则「口干口苦」「口苦口干」是两条，检索结果随词序变）
  5. link_tech / link_entities          术语表定型后才能链接
  6. dedup_cir                          去重放最后，否则变体也会被链接一遍（浪费且易错）

用法：python scripts/run_all.py [--with-formula] [--gate]
"""
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable

# 验方原文目录。仓库内示例为 docs/01_converted_docx 下的 docx，
# 其余原件用环境变量补：ZHENGLIU_FORMULA_DIR=<目录>
# 不写死绝对路径——换机器就会 FileNotFoundError，且报错位置离真因很远。
FORMULA_DIRS = [
    str(ROOT / "docs" / "01_converted_docx"),
    os.environ.get("ZHENGLIU_FORMULA_DIR", ""),
]

STEPS = [
    ("手册抽取", ["scripts/extract_manual.py"]),
    ("表格键值化", ["scripts/parse_tables.py"]),
    ("补现代病名", ["scripts/harvest_disease_terms.py"]),
    ("补人工病名", ["scripts/add_curated_diseases.py"]),
    ("口语变体", ["scripts/expand_colloquial.py"]),
    ("术语表清理", ["scripts/clean_terms.py"]),
    ("技术链接", ["scripts/link_tech.py"]),
]
FORMULA_STEPS = [
    ("验方抽取", "scripts/extract_formula.py"),
    ("方剂链接", ["scripts/link_entities.py"]),
    ("判重", ["scripts/dedup_cir.py"]),
]


def formula_dirs():
    """返回实际存在的验方目录；缺目录时说明缺哪一层，不静默跳过"""
    dirs = [d for d in FORMULA_DIRS if d and Path(d).is_dir()]
    missing = [d for d in FORMULA_DIRS if d and not Path(d).is_dir()]
    if not dirs:
        print("没有可用的验方原文目录。包内应有 docs/01_converted_docx；")
        print("其余原件可用环境变量指向：ZHENGLIU_FORMULA_DIR=<目录>")
    for d in missing:
        print(f"[跳过] 目录不存在：{d}")
    return dirs


def run(name, argv):
    t0 = time.time()
    r = subprocess.run([PY, *argv], cwd=ROOT, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    ok = r.returncode == 0
    print(f"[{'OK ' if ok else 'ERR'}] {name:10s} {time.time()-t0:5.1f}s")
    if not ok:
        print((r.stderr or r.stdout)[-800:])
    return ok


def main():
    with_formula = "--with-formula" in sys.argv
    steps = list(STEPS)
    if with_formula:
        dirs = formula_dirs()
        if dirs:
            steps.append((FORMULA_STEPS[0][0], ["scripts/extract_formula.py", *dirs]))
            steps.extend(FORMULA_STEPS[1:])
    for name, argv in steps:
        if not run(name, argv):
            print("中止：上一步失败")
            return 1
    print("\n完成。验证：")
    if "--gate" in sys.argv:
        return subprocess.run([PY, "scripts/gate.py"], cwd=ROOT).returncode
    print("（要跑回归门槛加 --gate）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
