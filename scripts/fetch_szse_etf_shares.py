# -*- coding: utf-8 -*-
"""
深交所 ETF 基金份额抓取（GitHub Actions 版）——【2026-12-01 起已停用】
================================================
【停用说明】
按用户要求，本条「深市全市场 ETF 份额」采集链路已下线。
仓库内 ETF 数据统一收口到手机 App「ETF看板」更新后上传的
data/etf_dash/latest.json（当日快照 data/etf_dash/YYYY-MM-DD.json.gz），
口径只保留 4 只：510300 / 159915 / 510050 / 588000。
历史文件 data/etf_shares.csv 保留不再更新。
临时恢复：运行前设置环境变量 ETF_SZSE_COLLECT_ENABLE=1。
以下为原始说明，保留备查。

数据源：深圳证券交易所 基金产品 - 基金规模 - 日频数据
接口：https://www.szse.cn/api/report/ShowReport
      参数 CATALOGID=scsj_fund_jjgm / TABKEY=tab1 / jjlb=ETF
      单次查询区间上限 6 个月，返回全市场所有 ETF 在该区间的份额

设计要点（针对上次被封 IP 的教训）
1) 按"半年一个区间"批量查询，一次请求拿全市场，不再按"交易日 × 代码"逐条打
2) 请求间隔随机 3~6 秒，全局串行，绝不并发
3) 连续失败 3 次即停止本轮，冷却后下次定时任务再补
4) 结果追加进 data/etf_shares.csv，按 (日期, 基金代码) 去重
5) 全程可重复执行，幂等，中断后下次继续补齐缺口

用法：
    python fetch_szse_etf_shares.py --mode incr          # 增量：补最近 N 天（默认 15 天）
    python fetch_szse_etf_shares.py --mode full          # 全量：从 START_YEAR 补到今天
    python fetch_szse_etf_shares.py --mode incr --days 30
"""

import argparse
import io
import os
import random
import sys
import time
from datetime import date, datetime, timedelta

import pandas as pd
import requests

# ----------------------------------------------------------------------------
# 配置
# ----------------------------------------------------------------------------
URL = "https://www.szse.cn/api/report/ShowReport"

HEADERS = {
    "Host": "www.szse.cn",
    "Referer": "https://www.szse.cn/market/fund/volume/etf/index.html",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/132.0.0.0 Safari/537.36"
    ),
    "Accept": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet,*/*",
    "Accept-Language": "zh-CN,zh;q=0.9",
}

DATA_FILE = os.path.join("data", "etf_shares.csv")
COLS = ["日期", "基金代码", "基金简称", "基金份额"]

START_YEAR = 2015            # 全量模式的起始年份
MAX_SPAN_DAYS = 180          # 接口单次上限 6 个月，取 180 天
PACE_MIN, PACE_MAX = 3.0, 6.0  # 每请求间隔（秒）
MAX_CONSEC_FAIL = 3          # 连续失败上限，达到即中止本轮


# ----------------------------------------------------------------------------
# 工具函数
# ----------------------------------------------------------------------------
def log(msg: str) -> None:
    print(f"[{datetime.now():%H:%M:%S}] {msg}", flush=True)


def sleep_politely() -> None:
    t = random.uniform(PACE_MIN, PACE_MAX)
    time.sleep(t)


def split_ranges(start: date, end: date):
    """把 [start, end] 切成不超过 MAX_SPAN_DAYS 的若干区间"""
    out = []
    cur = start
    while cur <= end:
        seg_end = min(cur + timedelta(days=MAX_SPAN_DAYS - 1), end)
        out.append((cur, seg_end))
        cur = seg_end + timedelta(days=1)
    return out


def fetch_range(start: date, end: date, retry: int = 3) -> pd.DataFrame:
    """抓取单个区间（≤6个月）的全市场 ETF 份额"""
    params = {
        "SHOWTYPE": "xlsx",
        "CATALOGID": "scsj_fund_jjgm",
        "TABKEY": "tab1",
        "txtStart": start.strftime("%Y-%m-%d"),
        "txtEnd": end.strftime("%Y-%m-%d"),
        "jjlb": "ETF",
        "random": str(random.random()),
    }
    last_err = None
    for attempt in range(1, retry + 1):
        try:
            r = requests.get(URL, params=params, headers=HEADERS, timeout=40)
            r.raise_for_status()
            df = pd.read_excel(io.BytesIO(r.content), engine="openpyxl")
            df = df.dropna(how="all")
            if df.empty:
                log(f"  区间 {start}~{end} 返回空表（非交易日或接口无数据）")
                return pd.DataFrame(columns=COLS)
            df = df.rename(columns={"基金规模(份)": "基金份额"})
            if "基金代码" in df.columns:
                cs = pd.to_numeric(df["基金代码"], errors="coerce")
                df = df[cs.notna()].copy()
                df["基金代码"] = cs[cs.notna()].astype(int).astype(str).str.zfill(6)
            if "日期" in df.columns:
                df["日期"] = pd.to_datetime(df["日期"], errors="coerce")
                df = df[df["日期"].notna()]
                df["日期"] = df["日期"].dt.strftime("%Y-%m-%d")
            if "基金份额" in df.columns:
                df["基金份额"] = (
                    df["基金份额"].astype(str).str.replace(",", "", regex=False)
                )
                df["基金份额"] = pd.to_numeric(df["基金份额"], errors="coerce")
            for c in COLS:
                if c not in df.columns:
                    df[c] = pd.NA
            return df[COLS].reset_index(drop=True)
        except Exception as e:  # noqa: BLE001
            last_err = e
            log(f"  第 {attempt} 次失败：{type(e).__name__}: {str(e)[:120]}")
            if attempt < retry:
                time.sleep(8 * attempt)
    raise RuntimeError(f"区间 {start}~{end} 抓取失败：{last_err}")


def load_existing() -> pd.DataFrame:
    if os.path.exists(DATA_FILE):
        try:
            df = pd.read_csv(DATA_FILE, dtype={"基金代码": str})
            log(f"已存在数据 {len(df)} 行，日期 {df['日期'].min()} ~ {df['日期'].max()}")
            return df
        except Exception as e:  # noqa: BLE001
            log(f"读取旧数据失败，将重建：{e}")
    return pd.DataFrame(columns=COLS)


def save(df: pd.DataFrame) -> None:
    os.makedirs(os.path.dirname(DATA_FILE), exist_ok=True)
    df = df.drop_duplicates(subset=["日期", "基金代码"], keep="last")
    df = df.sort_values(["日期", "基金代码"]).reset_index(drop=True)
    df.to_csv(DATA_FILE, index=False, encoding="utf-8-sig")
    log(f"已写入 {DATA_FILE}，共 {len(df)} 行，日期 {df['日期'].min()} ~ {df['日期'].max()}")


# ----------------------------------------------------------------------------
# 主流程
# ----------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["incr", "full"], default="incr")
    ap.add_argument("--days", type=int, default=15, help="增量模式回看天数")
    args = ap.parse_args()

    today = date.today()
    if args.mode == "full":
        start = date(START_YEAR, 1, 1)
        log(f"全量模式：{start} ~ {today}")
    else:
        start = today - timedelta(days=args.days)
        log(f"增量模式：{start} ~ {today}")

    existing = load_existing()

    # 增量模式下，已有数据可跳过已覆盖区间（保留最近 7 天做重叠校验）
    if args.mode == "incr" and not existing.empty:
        try:
            last = datetime.strptime(existing["日期"].max(), "%Y-%m-%d").date()
            candidate = last - timedelta(days=7)
            if candidate > start:
                start = candidate
                log(f"已有数据到 {last}，起始日调整为 {start}")
        except Exception:  # noqa: BLE001
            pass

    ranges = split_ranges(start, today)
    log(f"共 {len(ranges)} 个区间待抓取")

    frames = [existing] if not existing.empty else []
    consec_fail = 0

    for i, (s, e) in enumerate(ranges, 1):
        log(f"[{i}/{len(ranges)}] 抓取 {s} ~ {e}")
        try:
            df = fetch_range(s, e)
            if not df.empty:
                frames.append(df)
                log(f"  取得 {len(df)} 行")
            consec_fail = 0
        except Exception as e:  # noqa: BLE001
            consec_fail += 1
            log(f"  区间失败（连续 {consec_fail} 次）：{e}")
            if consec_fail >= MAX_CONSEC_FAIL:
                log("连续失败达到上限，中止本轮，已抓部分先落盘")
                break
        if i < len(ranges):
            sleep_politely()

    if frames:
        save(pd.concat(frames, ignore_index=True))
    else:
        log("没有任何数据，退出")
        return 1
    return 0


if __name__ == "__main__":
    # 【停用开关】默认停用，直接以 0 退出，不发出任何请求。
    # 临时恢复：ETF_SZSE_COLLECT_ENABLE=1 python fetch_szse_etf_shares.py ...
    if os.environ.get("ETF_SZSE_COLLECT_ENABLE", "0") != "1":
        print("[SKIP] 深交所 ETF 份额抓取已停用。")
        print("       ETF 数据改由手机 App「ETF看板」更新后上传 "
              "data/etf_dash/latest.json（4 只：510300/159915/510050/588000）。")
        print("       临时恢复：设置环境变量 ETF_SZSE_COLLECT_ENABLE=1 后再运行。")
        sys.exit(0)
    sys.exit(main())
