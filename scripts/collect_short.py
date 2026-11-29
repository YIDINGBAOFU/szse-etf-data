# -*- coding: utf-8 -*-
"""港股沽空数据增量采集 —— 港交所官方日报告

源：https://www.hkex.com.hk/eng/stat/smstat/dayquot/d{YY}{MM}{DD}e.htm
解析段落 SHORT SELLING TURNOVER - DAILY REPORT
单文件约 28MB，港交所域名，与东财限流无关，每日一次即可。
"""
import re
import sys
from datetime import datetime, timedelta

from common import (Blocked, already_done, dataset_path, fetch_latest_trade_date,
                    http_get, log, main_wrap, write_csv_gz)

HEADER = ["date", "code", "name", "ss_shares", "ss_amount",
          "total_shares", "total_amount", "ss_ratio_pct"]

URL = "https://www.hkex.com.hk/eng/stat/smstat/dayquot/d{yymmdd}e.htm"


def parse_short(content, date_str):
    txt = content.decode("latin-1", errors="ignore")
    tail_start = max(0, len(txt) - 3_000_000)
    pos = txt.find("SHORT SELLING TURNOVER - DAILY REPORT", tail_start)
    if pos < 0:
        pos = txt.find("SHORT SELLING TURNOVER - DAILY REPORT")
    if pos < 0:
        return []
    seg = txt[pos:pos + 3_000_000]
    for stop in ("PREVIOUS DAY", "DETAILS OF OPTION", "BOND/NOTES HIGHLIGHTS"):
        e = seg.find(stop)
        if e > 0:
            seg = seg[:e]
            break
    plain = (re.sub(r"<[^>]+>", " ", seg)
             .replace("&amp;", "&").replace("&nbsp;", " "))
    plain = re.sub(r"[ \t\r\n]+", " ", plain)
    pat = re.compile(r" (\d{1,5}) ([A-Z0-9][A-Z0-9 &.\-()',/]{0,60}?) "
                     r"([\d,]+) ([\d,]+) ([\d,]+) ([\d,]+)")
    out, seen = [], set()
    for m in pat.finditer(plain):
        code, name, s1, s2, s3, s4 = m.groups()
        code = code.zfill(5)
        if code in seen:
            continue
        seen.add(code)
        try:
            ss_sh, ss_amt = int(s1.replace(",", "")), int(s2.replace(",", ""))
            tot_sh, tot_amt = int(s3.replace(",", "")), int(s4.replace(",", ""))
        except ValueError:
            continue
        ratio = round(ss_amt / tot_amt * 100, 4) if tot_amt else None
        out.append([date_str, code, name.strip().replace(",", " "),
                    ss_sh, ss_amt, tot_sh, tot_amt, ratio])
    return out


def collect():
    trade_date = fetch_latest_trade_date()
    log(f"权威交易日 = {trade_date}")

    d = datetime.strptime(trade_date, "%Y-%m-%d").date()
    tried = 0
    while tried < 5:
        ds = d.strftime("%Y-%m-%d")
        if d.weekday() < 5:
            if already_done("short", ds):
                log(f"short {ds} 已存在，跳过")
                return
            url = URL.format(yymmdd=d.strftime("%y%m%d"))
            try:
                r = http_get(url, timeout=300, tag=f"short {ds}",
                             headers={"Referer": "https://www.hkex.com.hk/"})
                content = r.content
            except Blocked:
                raise
            except Exception as e:
                log(f"  {ds} 下载失败 {type(e).__name__}: {e}")
                content = b""
            if len(content) > 50_000:
                rows = parse_short(content, ds)
                if len(rows) >= 300:
                    size = write_csv_gz(dataset_path("short", ds), HEADER, rows)
                    log(f"写出 short {ds}：{len(rows)} 只，{len(content)/1048576:.0f}MB 源，"
                        f"{size/1024:.1f} KB 压缩")
                    return
                log(f"  {ds} 解析出 {len(rows)} 行，不足 300，回退")
            else:
                log(f"  {ds} 文件不存在或过小（{len(content)} 字节），回退")
            tried += 1
        d -= timedelta(days=1)

    raise RuntimeError("最近 5 个交易日均无沽空数据，未写入")


if __name__ == "__main__":
    main_wrap(collect)
    sys.exit(0)
