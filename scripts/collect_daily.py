# -*- coding: utf-8 -*-
"""港股全市场日线增量采集

原理：东财 clist 快照的 f17开 / f2收 / f15高 / f16低 / f5量 / f6额
在收盘后等价于当日 K 线，实测与逐只 kline 完全一致（3431 只抽样零误差）。
因此每日全市场日线只需 35 次分页请求，而不是 3431 次。
"""
import os
import sys

from common import (Blocked, LIMITER, already_done, dataset_path, fetch_latest_trade_date,
                    log, main_wrap, now_cst, num, http_json, write_csv_gz)

FS = "m:116+t:3,m:116+t:1,m:116+t:4"   # 主板股票 + ETF/信托 + GEM，合计 3431 只
PAGE = 100
FIELDS = "f12,f14,f17,f2,f15,f16,f5,f6,f18"
HEADER = ["code", "date", "open", "high", "low", "close", "volume", "amount"]


def build_url(pn):
    return ("https://push2.eastmoney.com/api/qt/clist/get"
            f"?pn={pn}&pz={PAGE}&po=1&np=1&fltt=2&invt=2&fid=f12"
            f"&fs={FS}&fields={FIELDS}")


def collect():
    # 盘中禁止运行，防止把实时价当作收盘价（HK_ALLOW_INTRADAY=1 仅供离线测试）
    n = now_cst()
    if n.hour < 16 and os.environ.get("HK_ALLOW_INTRADAY") != "1":
        log(f"当前 {n:%H:%M} 未收盘（港股 16:10 收市），跳过")
        return

    trade_date = fetch_latest_trade_date()
    log(f"权威交易日 = {trade_date}")

    if already_done("daily", trade_date):
        log(f"daily {trade_date} 已存在，跳过")
        return

    rows, total, pages, skipped = [], None, 0, 0
    for pn in range(1, 45):
        j = http_json(build_url(pn), tag=f"daily p{pn}")
        d = j.get("data") or {}
        if not d:
            log(f"pn={pn} 无数据，结束分页")
            break
        total = d.get("total")
        diff = d.get("diff") or []
        if not diff:
            break
        pages += 1
        for it in diff:
            code = str(it.get("f12") or "").zfill(5)
            o, c = num(it.get("f17")), num(it.get("f2"))
            h, l = num(it.get("f15")), num(it.get("f16"))
            vol, amt = num(it.get("f5")), num(it.get("f6"))
            # 停牌股 clist 返回 '-'，绝不能把空值写进去覆盖历史有效收盘价
            if c is None:
                skipped += 1
                continue
            rows.append([code, trade_date, o, h, l, c, vol, amt])
        log(f"  pn={pn:>2} +{len(diff):>3} 累计 {len(rows)}/{total}")
        if total and pages * PAGE >= total:
            break

    if not rows:
        raise RuntimeError("日线数据为空，未写入")
    if len(rows) < 2000:
        raise RuntimeError(f"日线只拿到 {len(rows)} 只，明显少于正常 3431，疑似接口异常，未写入")

    size = write_csv_gz(dataset_path("daily", trade_date), HEADER, rows)
    log(f"写出 daily {trade_date}：{len(rows)} 只有效行情"
        f"（跳过停牌/无价 {skipped} 只），{size/1024:.1f} KB，{pages} 页")


if __name__ == "__main__":
    main_wrap(collect)
    sys.exit(0)
