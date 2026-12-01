# -*- coding: utf-8 -*-
"""宽基 ETF 份额增量采集 ——【2026-12-01 起已停用】

【停用说明】
按用户要求，本条「19 只宽基 ETF 份额」采集链路已下线。
ETF 数据统一改由手机 App「ETF看板」更新后直接上传到仓库的
data/etf_dash/latest.json（当日快照 data/etf_dash/YYYY-MM-DD.json.gz），
口径只保留 4 只：
    510300 沪深300ETF（华泰柏瑞，上交所）
    159915 创业板ETF（易方达，深交所）
    510050 上证50ETF（华夏，上交所）
    588000 科创50ETF（华夏，上交所）

如需临时恢复本脚本，运行前设置环境变量 ETF_COLLECT_ENABLE=1。
以下为原始说明，保留备查。

数据源：东财 push2 stock/get 的 f84（最新基金份额）
日期判定（关键）：f84 份额与 f60 前收价属于同一交易日，
  故用 f60 在日线中反查收盘价，命中的那天即为份额日期。
  实测 510300 f60=3959 -> 3.959 -> 命中 2026-11-26 收盘，f84 也与本地库 11-26 完全一致。
"""
import os
import sys

from common import (already_done, dataset_path, fetch_latest_trade_date, log,
                    main_wrap, num, http_json, write_csv_gz)

# 【停用开关】默认停用，直接以 0 退出，不发出任何网络请求。
# 临时恢复：ETF_COLLECT_ENABLE=1 python collect_etf.py
if os.environ.get("ETF_COLLECT_ENABLE", "0") != "1":
    print("[SKIP] 19 只宽基 ETF 份额采集已停用。")
    print("       ETF 数据改由手机 App「ETF看板」更新后上传 data/etf_dash/latest.json（4 只口径："
          "510300/159915/510050/588000）。")
    print("       临时恢复：设置环境变量 ETF_COLLECT_ENABLE=1 后再运行。")
    sys.exit(0)

HEADER = ["date", "code", "name", "shares", "source"]

ETFS = [
    "510050", "510180", "510230", "510300", "510310", "510330", "510500",
    "512100", "512500", "515800", "560010",
    "588050", "588080", "588000",
    "159629", "159845", "159901", "159915", "159919", "159952",
]

KLINE = ("https://push2his.eastmoney.com/api/qt/stock/kline/get"
         "?secid={sid}&fields1=f1,f2,f3,f4,f5,f6"
         "&fields2=f51,f52,f53&klt=101&fqt=0&beg=0&end=20500101&lmt=8")
QUOTE = ("https://push2.eastmoney.com/api/qt/stock/get"
         "?secid={sid}&fields=f43,f57,f58,f60,f84,f85")


def secid(code):
    return ("1." if code[0] in "56" else "0.") + code


def resolve_date(prev_close_raw, klines):
    """用 f60(前收,千分之一元) 反查收盘价对应的交易日"""
    if not prev_close_raw or prev_close_raw in ("-", None):
        return (klines[-1].split(",")[0], klines[-1].split(",")[2]) if klines else (None, None)
    try:
        target = float(prev_close_raw) / 1000.0
    except (TypeError, ValueError):
        return (klines[-1].split(",")[0], klines[-1].split(",")[2]) if klines else (None, None)

    hit = None
    for line in klines:
        p = line.split(",")
        if len(p) < 3:
            continue
        try:
            close = float(p[2])
        except ValueError:
            continue
        if abs(close - target) <= max(abs(target) * 1e-3, 0.0005):
            hit = p[0]
    if hit:
        return hit, target
    return (klines[-1].split(",")[0], klines[-1].split(",")[2]) if klines else (None, None)


def collect():
    trade_date = fetch_latest_trade_date()
    log(f"权威交易日 = {trade_date}")

    results = {}
    for code in ETFS:
        sid = secid(code)
        try:
            d = http_json(QUOTE.format(sid=sid), tag=f"etf quote {code}").get("data") or {}
            kl = http_json(KLINE.format(sid=sid), tag=f"etf kline {code}").get("data") or {}
            klines = kl.get("klines") or []
            if not klines:
                log(f"  {code} 无日线，跳过")
                continue
            shares = num(d.get("f84"))
            name = (d.get("f58") or "").replace(",", " ")
            date, close = resolve_date(d.get("f60"), klines)
            if shares is None or shares <= 0:
                log(f"  {code} 份额无效({d.get('f84')})，跳过")
                continue
            results.setdefault(date, []).append([date, code, name, shares, "em_f84"])
            log(f"  {code} {name} 份额={shares:.0f} 日期={date} (前收{close})")
        except Exception as e:
            log(f"  {code} 失败：{type(e).__name__}: {e}")

    if not results:
        raise RuntimeError("ETF 份额全部失败，未写入")

    for date, pack in results.items():
        if already_done("etf", date):
            log(f"etf {date} 已存在，跳过写入")
            continue
        size = write_csv_gz(dataset_path("etf", date), HEADER, pack)
        log(f"写出 etf {date}：{len(pack)} 只，{size/1024:.1f} KB")


if __name__ == "__main__":
    main_wrap(collect)
    sys.exit(0)
