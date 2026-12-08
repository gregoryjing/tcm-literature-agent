# -*- coding: utf-8 -*-
"""数据库与关键元数据备份：按日期快照，保留最近 N 份。

备份内容：store.db、queries.db、record_sets.json、catalog_v1.json、term_sources.json
不备份 datasets 原始数据（已有版本目录与归档快照）。

CLI:
    python scripts/backup_store.py [--keep 7]
"""
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKUPS = ROOT / "data" / "backups"
FILES = [
    ROOT / "data" / "03_cir" / "store.db",
    ROOT / "data" / "05_external" / "queries.db",
    ROOT / "data" / "05_external" / "record_sets.json",
    ROOT / "data" / "04_terms" / "catalog_v1.json",
    ROOT / "data" / "04_terms" / "term_sources.json",
]


def run(keep=7):
    day = time.strftime("%Y%m%d")
    dest = BACKUPS / day
    dest.mkdir(parents=True, exist_ok=True)
    done = []
    for f in FILES:
        if f.exists():
            shutil.copy2(f, dest / f.name)
            done.append(f.name)
    old = sorted([d for d in BACKUPS.iterdir() if d.is_dir() and d.name.isdigit()])
    for d in old[:-keep] if len(old) > keep else []:
        shutil.rmtree(d, ignore_errors=True)
    print(f"备份 {len(done)} 个文件 -> {dest}")
    print("  " + "、".join(done))
    print(f"保留最近 {keep} 份，当前 {len(old)} 份")


if __name__ == "__main__":
    k = 7
    if "--keep" in sys.argv:
        try:
            k = int(sys.argv[sys.argv.index("--keep") + 1])
        except Exception:
            pass
    run(k)
