# -*- coding: utf-8 -*-
"""生成 manifest.json —— APP 启动时读取，比对本地已有日期后只拉缺失增量"""
import json
import os
import sys

from common import DATA_ROOT, dataset_path, log, main_wrap, now_cst, ensure_dir

DATASETS = ["daily", "ggt", "etf", "short"]
KEEP_DAYS = 500


def scan(ds):
    d = os.path.join(DATA_ROOT, ds)
    if not os.path.isdir(d):
        return []
    dates = [f[:-7] for f in os.listdir(d) if f.endswith(".csv.gz")]
    dates.sort()
    return dates[-KEEP_DAYS:]


def build():
    manifest = {
        "updated_at": now_cst().strftime("%Y-%m-%dT%H:%M:%S+08:00"),
        "latest": {},
        "datasets": {},
        "schema": {
            "daily": ["code", "date", "open", "high", "low", "close", "volume", "amount"],
            "ggt": ["date", "code", "name", "hold_shares", "hold_mcap",
                    "ratio_free", "ratio_total", "hold_change", "close_price", "hold_ratio"],
            "etf": ["date", "code", "name", "shares", "source"],
            "short": ["date", "code", "name", "ss_shares", "ss_amount",
                      "total_shares", "total_amount", "ss_ratio_pct"],
        },
    }
    for ds in DATASETS:
        dates = scan(ds)
        manifest["datasets"][ds] = dates
        manifest["latest"][ds] = dates[-1] if dates else None

    path = os.path.join(DATA_ROOT, "manifest.json")
    ensure_dir(DATA_ROOT)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, ensure_ascii=False, indent=1)

    for ds in DATASETS:
        n = len(manifest["datasets"][ds])
        log(f"  {ds:<6} {n:>4} 个交易日，最新 {manifest['latest'][ds]}")
    log(f"写出 {path}")


if __name__ == "__main__":
    main_wrap(build)
    sys.exit(0)
