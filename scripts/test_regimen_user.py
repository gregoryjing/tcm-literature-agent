# -*- coding: utf-8 -*-
"""test_regimen_user.py —— 第五道 gate：regimen 用户侧不变量

守三件事：
  1. 默认开关 ON：普通症状问句有针灸块；
  2. 负例仍不命中：spec 层、医案层、近邻病问句都不出块；
  3. 独立价值：中风问句方药/技术零命中时，针灸块仍能给出结果。
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import compose as C  # noqa: E402

CASES = [
    ("默认 ON", "心悸气短，胸闷乏力", True, False),
    ("三章正例", "半身不遂，口眼歪斜", True, True),
    ("spec 层负例", "三棱针操作步骤", False, False),
    ("医案层负例", "郭某，女，30岁，1969年5月初诊", False, False),
    ("近邻负例", "泄泻能做什么技术", False, False),
]


def main():
    bad = []
    for name, q, want_block, want_no_packs in CASES:
        r = C.answer(q, 3)
        has_block = "针灸处方（病证教材" in r["text"]
        no_packs = not r["packs"]
        ok = has_block == want_block and (not want_no_packs or no_packs)
        print(f"  {'OK ' if ok else 'BAD'} {name}: "
              f"针灸块={'有' if has_block else '无'} "
              f"方药/技术={'零命中' if no_packs else str(len(r['packs'])) + ' 条'} "
              f"q={q!r}")
        if not ok:
            bad.append(name)
    print(f"\n用户侧 regimen 不变量：{'通过' if not bad else '失败 ' + str(bad)}")
    return 0 if not bad else 1


if __name__ == "__main__":
    raise SystemExit(main())
