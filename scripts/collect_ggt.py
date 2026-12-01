# -*- coding: utf-8 -*-
"""港股通（南向）持股明细增量采集

数据源：东财 datacenter RPT_MUTUAL_STOCK_HOLDRANKS
MUTUAL_TYPE=002 与 004 对港股通返回完全相同（实测 668 条零差异），故只取 002。
数据发布时间通常滞后 1 个交易日，故按 T -> T-1 顺序探测。

口径（2026-12-01 收窄）：与日线、沽空统一为「港股通可买」清单。
持股表本身即港股通口径，但它按持仓账户统计，标的被调出港股通后仍会残留
（实测 668 条中 02384、02963 已不在板块仍有持仓），故按板块名单再过滤一次，
保证三类数据标的口径完全一致。
"""
import sys
from datetime import datetime, timedelta

from common import (already_done, dataset_path, fetch_latest_trade_date,
                    hk_connect_codes, log, main_wrap, num, http_json, write_csv_gz)

HEADER = ["date", "code", "name", "hold_shares", "hold_mcap",
          "ratio_free", "ratio_total", "hold_change", "close_price", "hold_ratio"]

API = ("https://datacenter-web.eastmoney.com/api/data/v1/get"
       "?sortColumns=SECURITY_CODE&sortTypes=1&pageSize=500&pageNumber={pn}"
       "&reportName=RPT_MUTUAL_STOCK_HOLDRANKS&columns=ALL"
       "&filter=(HOLD_DATE='{date}')(MUTUAL_TYPE=%22002%22)")


def fetch_day(date):
    out, pn = [], 1
    while pn <= 6:
        j = http_json(API.format(pn=pn, date=date), tag=f"ggt {date} p{pn}",
                      headers={"Referer": "https://data.eastmoney.com/"})
        if not j.get("success"):
            return []
        res = j.get("result") or {}
        data = res.get("data") or []
        if not data:
            break
        out.extend(data)
        if pn >= (res.get("pages") or 1):
            break
        pn += 1
    return out


def candidates(trade_date):
    d = datetime.strptime(trade_date, "%Y-%m-%d").date()
    res = []
    while len(res) < 4:
        if d.weekday() < 5:
            res.append(d.strftime("%Y-%m-%d"))
        d -= timedelta(days=1)
    return res


def collect():
    trade_date = fetch_latest_trade_date()
    log(f"权威交易日 = {trade_date}")

    allow = None
    for date in candidates(trade_date):
        if already_done("ggt", date):
            log(f"ggt {date} 已存在，跳过")
            return
        rows = fetch_day(date)
        if not rows:
            log(f"  {date} 暂无港股通数据，回退")
            continue
        if allow is None:
            allow = hk_connect_codes()
            log(f"本次只保留港股通标的 {len(allow)} 只")
        pack, dropped = [], 0
        for r in rows:
            code = str(r.get("SECURITY_CODE") or "").zfill(5)
            if code not in allow:
                dropped += 1
                continue
            pack.append([date, code, (r.get("SECURITY_NAME") or "").replace(",", " "),
                         num(r.get("HOLD_SHARES")), num(r.get("HOLD_MARKET_CAP")),
                         num(r.get("FREE_SHARES_RATIO")), num(r.get("TOTAL_SHARES_RATIO")),
                         num(r.get("HOLD_SHARES_CHANGE")), num(r.get("CLOSE_PRICE")),
                         num(r.get("HOLD_SHARES_RATIO"))])
        if len(pack) < 300:
            log(f"  {date} 只拿到 {len(pack)} 只，疑似不完整，回退")
            continue
        size = write_csv_gz(dataset_path("ggt", date), HEADER, pack)
        log(f"写出 ggt {date}：{len(pack)} 只（剔除调出残留 {dropped} 只），{size/1024:.1f} KB")
        return

    raise RuntimeError("港股通持股连续 4 个交易日无数据，未写入")


if __name__ == "__main__":
    main_wrap(collect)
    sys.exit(0)
