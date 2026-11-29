# -*- coding: utf-8 -*-
"""港股每日增量采集 - 公用模块

限速设计（防 IP 封禁）：
- 全局令牌桶，默认 40 次/分钟，实测东财 30~40 次/分触发限流，故留余量
- 每次请求附加 0~0.35s 随机抖动，避免固定节奏被识别
- 命中 403/429 立即长休眠（300s 起），不做快速重试，避免加重封禁
- 连续失败 3 次直接抛错退出，绝不在被限流状态下继续撞接口
"""
import gzip
import json
import os
import random
import sys
import time
from datetime import datetime, timedelta, timezone

import requests

CST = timezone(timedelta(hours=8))

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/132.0.0.0 Safari/537.36")

DATA_ROOT = os.environ.get("HK_DATA_ROOT", "hk_data")

RATE_PER_MIN = int(os.environ.get("HK_RATE_PER_MIN", "40"))


def now_cst():
    return datetime.now(CST)


def log(msg):
    print(f"[{now_cst():%H:%M:%S}] {msg}", flush=True)


class RateLimiter:
    """令牌桶 + 随机抖动"""

    def __init__(self, per_min=RATE_PER_MIN):
        self.interval = 60.0 / per_min
        self.last = 0.0
        self.count = 0

    def wait(self):
        gap = time.time() - self.last
        if gap < self.interval:
            time.sleep(self.interval - gap)
        time.sleep(random.uniform(0, 0.35))
        self.last = time.time()
        self.count += 1


LIMITER = RateLimiter()


class Blocked(Exception):
    """被限流 / 疑似封禁"""


def http_get(url, headers=None, timeout=60, retries=2, tag=""):
    """带限速与退避的 GET，返回 requests.Response"""
    h = {"User-Agent": UA}
    if headers:
        h.update(headers)
    fails = 0
    while True:
        LIMITER.wait()
        try:
            r = requests.get(url, headers=h, timeout=timeout)
        except Exception as e:
            fails += 1
            log(f"  请求异常 ({tag}) {type(e).__name__}: {e}")
            if fails > retries:
                raise
            time.sleep(20 * fails)
            continue

        if r.status_code in (403, 429):
            wait = 300 * fails if fails else 300
            log(f"  命中 {r.status_code} 限流 ({tag})，休眠 {wait}s 后停手")
            raise Blocked(f"HTTP {r.status_code} {tag}")
        if r.status_code >= 500:
            fails += 1
            log(f"  HTTP {r.status_code} ({tag}) 第 {fails} 次")
            if fails > retries:
                r.raise_for_status()
            time.sleep(15 * fails)
            continue
        if r.status_code != 200:
            fails += 1
            if fails > retries:
                r.raise_for_status()
            time.sleep(10 * fails)
            continue
        return r


def http_json(url, headers=None, timeout=60, tag=""):
    r = http_get(url, headers=headers, timeout=timeout, tag=tag)
    return r.json()


# ---------------- 交易日 ----------------

def fetch_latest_trade_date():
    """用  00700 腾讯的日线最后一根作为权威交易日"""
    url = ("https://push2his.eastmoney.com/api/qt/stock/kline/get"
           "?secid=116.00700&fields1=f1,f2,f3,f4,f5,f6"
           "&fields2=f51,f52,f53,f54,f55,f56,f57&klt=101&fqt=0"
           "&beg=0&end=20500101&lmt=5")
    j = http_json(url, tag="trade_date")
    kl = ((j.get("data") or {}).get("klines") or [])
    if not kl:
        raise RuntimeError("无法获取参考标的日线，终止")
    return kl[-1].split(",")[0]


# ---------------- 落盘 ----------------

def ensure_dir(p):
    os.makedirs(p, exist_ok=True)


def write_csv_gz(path, header, rows):
    ensure_dir(os.path.dirname(path))
    tmp = path + ".tmp"
    with gzip.open(tmp, "wt", encoding="utf-8", newline="") as f:
        f.write(",".join(header) + "\n")
        for row in rows:
            f.write(",".join("" if v is None else str(v) for v in row) + "\n")
    os.replace(tmp, path)
    return os.path.getsize(path)


def dataset_path(ds, date):
    return os.path.join(DATA_ROOT, ds, f"{date}.csv.gz")


def already_done(ds, date):
    p = dataset_path(ds, date)
    return os.path.exists(p) and os.path.getsize(p) > 0


def num(x):
    """东财 '-' 转 None"""
    if isinstance(x, (int, float)):
        return x
    if x is None:
        return None
    s = str(x).replace(",", "").strip()
    if s in ("", "-", "--", "None", "null"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def main_wrap(fn):
    started = time.time()
    try:
        fn()
    except Blocked as e:
        log(f"任务中止（触发限流）：{e}")
        sys.exit(2)
    except Exception as e:
        log(f"任务失败：{type(e).__name__}: {e}")
        raise
    log(f"完成，耗时 {time.time() - started:.1f}s，请求 {LIMITER.count} 次")
