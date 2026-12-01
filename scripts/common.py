# -*- coding: utf-8 -*-
"""港股每日增量采集 - 公用模块

限速设计（防 IP 封禁）：
- 全局令牌桶，默认 40 次/分钟，实测东财 30~40 次/分触发限流，故留余量
- 每次请求附加 0~0.35s 随机抖动，避免固定节奏被识别
- 命中 403/429 立即停手，不做快速重试，避免加重封禁

多源容错（2026-12-02 新增，应对 502 网关故障）：
- 东财 push2 有多个并行入口，502 Bad Gateway 属于网关层故障，通常只影响部分入口，
  与"IP 被封"是两回事：真被封会返回 403/429，那条路径依然立即停手，防封策略不变。
- 命中 5xx 或连接被重置时，优先换入口重试，而不是在同一入口上反复撞。
- 启动时探测入口健康度，坏入口进冷却（默认 90s），冷却后再回到候选队列。
- 入口池可用环境变量 HK_PUSH2_HOSTS 覆盖（逗号分隔），线上可随时调整而不改代码。
"""
import gzip
import json
import os
import random
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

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


# ---------------- 多入口容错 ----------------

# 已实测可用：push2.eastmoney.com（生产主入口）、push2test.eastmoney.com（官方测试入口，
# 返回的 total/diff 与主入口一致）、push2delay.eastmoney.com（延时行情入口，仅作末位兜底）。
DEFAULT_PUSH2_HOSTS = [
    "push2.eastmoney.com",
    "push2test.eastmoney.com",
    "push2delay.eastmoney.com",
]

_env_hosts = [h.strip() for h in os.environ.get("HK_PUSH2_HOSTS", "").split(",") if h.strip()]
PUSH2_HOSTS = _env_hosts or DEFAULT_PUSH2_HOSTS

HOST_COOLDOWN_SEC = int(os.environ.get("HK_HOST_COOLDOWN", "90"))

# host -> 冷却截止时间戳
_HOST_COOLDOWN = {}


def host_of(url):
    try:
        return urlsplit(url).hostname or ""
    except Exception:
        return ""


def swap_host(url, host):
    return re.sub(r"^https?://[^/]+", f"https://{host}", url, count=1)


def hosts_order():
    """按健康度排序：未冷却的在前，冷却中的排到最后（不是剔除，冷却完还能用）"""
    now = time.time()
    healthy = [h for h in PUSH2_HOSTS if _HOST_COOLDOWN.get(h, 0) <= now]
    cooling = [h for h in PUSH2_HOSTS if _HOST_COOLDOWN.get(h, 0) > now]
    return healthy + cooling


def mark_bad(host):
    if host in PUSH2_HOSTS:
        _HOST_COOLDOWN[host] = time.time() + HOST_COOLDOWN_SEC
        log(f"  入口 {host} 已冷却 {HOST_COOLDOWN_SEC}s")


def next_host(current):
    """取 current 之后的下一个不同入口；池中只有它自己时返回 None

    只对入口池内的域名生效。港股通用的 datacenter-web、沽空用的 hkex 都不在池里，
    必须原样返回 None——否则一旦它们报错，就会被"换入口"换成东财 push2，
    请求打到完全不同的接口上，比不重试更糟。
    """
    if current not in PUSH2_HOSTS:
        return None
    order = hosts_order()
    if not order:
        return None
    if current in order:
        idx = order.index(current)
        for h in order[idx + 1:] + order[:idx]:
            if h != current:
                return h
        return None
    return order[0]


def choose_entry(probe_path, limit=3):
    """启动时逐个探测入口，返回首个确认可用的 host；全不可用时回退池首（仍有重试机会）"""
    for host in hosts_order()[:limit]:
        url = f"https://{host}{probe_path}"
        try:
            LIMITER.wait()
            r = requests.get(url, headers={"User-Agent": UA}, timeout=20)
            if r.status_code == 200 and b'"data"' in r.content:
                log(f"入口探测：{host} 可用")
                return host
            log(f"入口探测：{host} 返回 {r.status_code}")
        except Exception as e:
            log(f"入口探测：{host} 异常 {type(e).__name__}")
        mark_bad(host)
    log("入口探测：无可用入口，回退到池首重试")
    return PUSH2_HOSTS[0]


def http_get(url, headers=None, timeout=60, retries=2, tag="", multi_entry=True, max_switch=3):
    """带限速、退避与入口切换的 GET，返回 requests.Response

    切换入口只针对 5xx / 连接层异常（网关故障、连接被重置）；
    403/429 依然立即抛 Blocked，绝不换着入口继续撞——那才是真正导致长时封禁的做法。
    """
    h = {"User-Agent": UA}
    if headers:
        h.update(headers)

    fails = 0
    switches = 0
    cur_url = url

    while True:
        LIMITER.wait()
        try:
            r = requests.get(cur_url, headers=h, timeout=timeout)
        except Exception as e:
            host = host_of(cur_url)
            if multi_entry and switches < max_switch:
                nxt = next_host(host)
                if nxt:
                    mark_bad(host)
                    cur_url = swap_host(url, nxt)
                    switches += 1
                    log(f"  连接异常 ({tag}) {type(e).__name__}，换入口 {nxt}")
                    continue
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
            host = host_of(cur_url)
            if multi_entry and switches < max_switch:
                nxt = next_host(host)
                if nxt:
                    mark_bad(host)
                    cur_url = swap_host(url, nxt)
                    switches += 1
                    log(f"  HTTP {r.status_code} ({tag}) 换入口 {nxt}")
                    continue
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


def http_json(url, headers=None, timeout=60, tag="", multi_entry=True):
    r = http_get(url, headers=headers, timeout=timeout, tag=tag, multi_entry=multi_entry)
    return r.json()


# ---------------- 交易日 ----------------

def fetch_latest_trade_date(with_close=False):
    """用 00700 腾讯的日线最后一根作为权威交易日

    with_close=True 时额外返回该日收盘价，供调用方做"快照与交易日是否同一天"的指纹校验。
    clist 快照本身不带日期，只能靠这个收盘价对齐；不校验的话，一旦 kline 更新滞后，
    当天的行情就会被贴上昨天的日期写进历史，回测数据从此错位一天。
    """
    url = ("https://push2his.eastmoney.com/api/qt/stock/kline/get"
           "?secid=116.00700&fields1=f1,f2,f3,f4,f5,f6"
           "&fields2=f51,f52,f53,f54,f55,f56,f57&klt=101&fqt=0"
           "&beg=0&end=20500101&lmt=5")
    j = http_json(url, tag="trade_date", multi_entry=False)
    kl = ((j.get("data") or {}).get("klines") or [])
    if not kl:
        raise RuntimeError("无法获取参考标的日线，终止")
    parts = kl[-1].split(",")
    date = parts[0]
    if not with_close:
        return date
    try:
        close = float(parts[2])
    except (IndexError, ValueError):
        close = None
    return date, close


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
